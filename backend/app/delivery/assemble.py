"""Assemble for a frozen cut: ffmpeg concat + audio mix plan *and* real render.

``execute=false`` (default) only returns the deterministic ffmpeg plan.  With
``execute=true`` the plan is actually run through
:mod:`app.delivery.ffmpeg_runner` (list argv, sandboxed paths, guarded env):
render clips are probed, concatenated with frame-accurate trims/fades, the
audio lanes (native/dialogue/music/sfx) are loudnormed + ducked + mixed to
-16 LUFS with stems kept, muxed into ``assembled.mp4`` and verified with
ffprobe (duration / frame count / checksum / size) before an
``assembled_video`` artifact is registered.

When media or ffmpeg is unavailable the call never pretends to have rendered:
the response carries ``executed: false`` plus a structured ``execution`` block
(``status: "unavailable"``, ``reasons: [...]``).  ``strict=true`` turns that
into a 422 ``assemble_preflight_failed`` instead.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..audio.mix import MixError, build_mix_plan
from ..audio.timeline import (
    PathPolicyError,
    TimelineError,
    build_concat_filter,
    build_ffmpeg_concat_command,
    build_stabilize_analysis_commands,
)
from ..core.errors import Error
from .assemble_tracks import required_tracks_for
from .ffmpeg_runner import (
    FfmpegUnavailable,
    runner_or_error,
)
from .ffmpeg_runner import PathPolicyError as RunnerPathError
from .media_ops import media_summary, verify_audio, verify_clip
from .metadata_flow import embed_artifact_metadata, metadata_payload
from .repo import (
    append_event,
    append_stage_event,
    artifact_url,
    col,
    cut_stale_state,
    fetch_cut_row,
    fetch_job_row,
    insert_artifact,
    insert_job,
    latest_cut_row,
    new_id,
    next_artifact_version,
    series_row,
    tracks_from_row,
)
from .storage import (
    atomic_write_text,
    episode_dir,
    now_iso,
    safe_segment,
    sha256_file,
)
from .timeline_build import build_cut_timeline, resolve_track_path

FRAME_TOLERANCE = 2
DURATION_TOLERANCE_SEC = 0.35


def _effects_summary(timeline) -> dict[str, Any]:
    return {
        "transitions": [
            {**transition.to_dict(), "duration_sec": round(transition.duration_sec(timeline.fps), 6)}
            for transition in timeline.transitions
        ],
        "overlays": [overlay.to_dict() for overlay in timeline.overlays],
        "video_effects": (
            timeline.video_effects.to_dict() if timeline.video_effects else None
        ),
        "clip_speeds": {
            clip.render_id: {
                "speed": clip.speed,
                "preserve_pitch": clip.preserve_pitch,
            }
            for clip in timeline.clips
            if clip.speed != 1.0 or not clip.preserve_pitch
        },
        "clip_video_effects": {
            clip.render_id: clip.video_effects.to_dict()
            for clip in timeline.clips
            if clip.video_effects is not None and not clip.video_effects.is_noop
        },
        "clip_overlays": {
            clip.render_id: [overlay.to_dict() for overlay in clip.overlays]
            for clip in timeline.clips
            if clip.overlays
        },
        "effective_overlays": [
            overlay.to_dict() for overlay in timeline.effective_overlays()
        ],
    }


def resolve_episode_cut(
    db, ep_row, cut_id: str | None, *, require_frozen: bool = False, user=None
):
    episode_id = ep_row["id"]
    if cut_id:
        row = fetch_cut_row(db, cut_id, user=user)
        if row["episode_id"] != episode_id:
            raise Error("not_found", 404, cut_id=cut_id, episode_id=episode_id)
    else:
        row = latest_cut_row(db, episode_id, frozen_only=True)
        if row is None:
            row = latest_cut_row(db, episode_id)
        if row is None:
            raise Error(
                "cut_not_frozen",
                409,
                episode_id=episode_id,
                reason="no cut exists for this episode",
            )
    if require_frozen and (col(row, "status", "draft") or "draft") != "frozen":
        raise Error(
            "cut_not_frozen",
            409,
            cut_id=row["id"],
            cut_status=col(row, "status", "draft"),
            required_status="frozen",
        )
    return row


def _resolved_lane_payload(resolved: dict[str, Any]) -> dict[str, Any]:
    ref_meta = (resolved.get("track") or {}).get("meta") or {}
    return {
        "track_type": resolved["track_type"],
        "path": resolved["path"],
        "asset_id": resolved["asset_id"],
        "version": resolved["version"],
        "gain_db": float(ref_meta.get("gain_db", 0.0) or 0.0),
        "start_sec": float(ref_meta.get("start_sec", 0.0) or 0.0),
    }


def _job_doc(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "series_id": row["series_id"],
        "type": row["type"],
        "target": row["target"],
        "priority": row["priority"],
        "status": row["status"],
        "retry_count": int(row["retry_count"] or 0),
        "error": row["error"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def check_track_integrity(db, resolved_tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Freshness/version checks for every referenced audio asset."""

    issues: list[dict[str, Any]] = []
    for resolved in resolved_tracks:
        asset = resolved.get("asset")
        track_version = resolved.get("version")
        if asset is not None and col(asset, "version") is not None:
            try:
                asset_version = int(asset["version"])
                wanted = int(track_version)
            except (TypeError, ValueError):
                asset_version = wanted = None
            if asset_version is not None and wanted is not None and asset_version != wanted:
                issues.append(
                    {
                        "code": "track_version_mismatch",
                        "track_type": resolved["track_type"],
                        "asset_id": resolved["asset_id"],
                        "track_version": track_version,
                        "asset_version": asset_version,
                        "message": (
                            f"track {resolved['track_type']} references asset "
                            f"{resolved['asset_id']!r} v{track_version} but the "
                            f"audio_asset row is v{asset_version}"
                        ),
                    }
                )
        status = str((asset or {}).get("status") or "").lower()
        if status in ("stale", "revoked", "failed", "deleted"):
            issues.append(
                {
                    "code": "track_asset_stale",
                    "track_type": resolved["track_type"],
                    "asset_id": resolved["asset_id"],
                    "asset_status": status,
                    "message": (
                        f"audio asset {resolved['asset_id']!r} status is {status!r}"
                    ),
                }
            )
    return issues


def _existence_only_probe(path: Any, *, reason: str) -> dict[str, Any]:
    """Minimal probe used when ffmpeg/ffprobe is unavailable.

    File existence is checked first and does not depend on the ffmpeg binary,
    so a missing render clip is always reported as ``clip_missing`` even on a
    machine without ffmpeg.
    """

    target = Path(str(path or ""))
    exists = target.is_file()
    return {
        "ok": False,
        "exists": exists,
        "path": str(target),
        "error": None if exists else "file_missing",
        "has_video": False,
        "has_audio": False,
        "duration_sec": None,
        "frame_count": None,
        "decodable": False,
        "reasons": [] if exists else ["file_missing"],
        "probe_skipped": reason,
    }


def _preflight_media(
    runner,
    clip_infos: list[dict[str, Any]],
    resolved_tracks: list[dict[str, Any]],
    overlays: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Check every input file; returns (issues, probe map).

    Order is fixed and independent of the environment: missing paths are
    reported first (``clip_missing`` / ``track_file_missing`` /
    ``bookend_unavailable``) purely from the filesystem, then — only when a
    runner exists — decodability is probed.  ``ffmpeg_unavailable`` is appended
    by the caller *after* these media issues.
    """

    issues: list[dict[str, Any]] = []
    probes: dict[str, Any] = {"clips": [], "tracks": [], "overlays": []}
    for info in clip_infos:
        path = info.get("path", "")
        if runner is None:
            probe = _existence_only_probe(path, reason="ffmpeg_unavailable")
        elif "render_id" not in info:
            # Bookend (intro/outro): needs to be a decodable video too.
            probe = verify_clip(runner, path, require_video=False)
        else:
            probe = verify_clip(runner, path)
        if "render_id" not in info:
            probes["clips"].append({"kind": info.get("kind"), **probe})
            if not probe["decodable"] and not probe.get("exists", False):
                issues.append(
                    {
                        "code": "bookend_unavailable",
                        "kind": info.get("kind"),
                        "path": info.get("path"),
                        "reasons": probe.get("reasons") or ["file_missing"],
                    }
                )
            elif not probe["decodable"] and runner is not None:
                issues.append(
                    {
                        "code": "bookend_unavailable",
                        "kind": info.get("kind"),
                        "path": info.get("path"),
                        "reasons": probe.get("reasons") or ["not_decodable"],
                    }
                )
            continue
        probes["clips"].append({"render_id": info["render_id"], **probe})
        if not probe["decodable"]:
            missing = not probe.get("exists", False)
            if missing or runner is not None:
                issues.append(
                    {
                        "code": "clip_missing" if missing else "clip_not_decodable",
                        "render_id": info["render_id"],
                        "path": info.get("path"),
                        "reasons": probe.get("reasons")
                        or (["file_missing"] if missing else ["not_decodable"]),
                        "placeholder_path": info.get("placeholder"),
                        "probe_skipped": probe.get("probe_skipped"),
                    }
                )
    for resolved in resolved_tracks:
        path = resolved["path"]
        if runner is None:
            probe = _existence_only_probe(path, reason="ffmpeg_unavailable")
        else:
            probe = verify_audio(runner, path)
        probes["tracks"].append(
            {
                "track_type": resolved["track_type"],
                "asset_id": resolved["asset_id"],
                "version": resolved["version"],
                **probe,
            }
        )
        if not probe["decodable"]:
            missing = not probe.get("exists", False)
            if missing or runner is not None:
                issues.append(
                    {
                        "code": "track_file_missing" if missing else "track_not_decodable",
                        "track_type": resolved["track_type"],
                        "asset_id": resolved["asset_id"],
                        "version": resolved["version"],
                        "path": path,
                        "path_source": resolved.get("path_source"),
                        "placeholder": bool(resolved.get("placeholder")),
                        "reasons": probe.get("reasons")
                        or (["file_missing"] if missing else ["not_decodable"]),
                        "probe_skipped": probe.get("probe_skipped"),
                    }
                )
    for index, overlay in enumerate(overlays or []):
        path = overlay.path
        if runner is None:
            probe = _existence_only_probe(path, reason="ffmpeg_unavailable")
        else:
            probe = verify_clip(runner, path, require_video=True)
        probes["overlays"].append(
            {
                "index": index,
                "kind": overlay.kind,
                "path": path,
                **probe,
            }
        )
        if not probe["decodable"] and (not probe.get("exists", False) or runner is not None):
            missing = not probe.get("exists", False)
            issues.append(
                {
                    "code": "overlay_missing" if missing else "overlay_not_decodable",
                    "index": index,
                    "kind": overlay.kind,
                    "path": path,
                    "reasons": probe.get("reasons")
                    or (["file_missing"] if missing else ["not_decodable"]),
                    "probe_skipped": probe.get("probe_skipped"),
                }
            )
    return issues, probes


def _runner_supports_filter(runner, name: str) -> bool:
    if runner is None:
        return False
    if hasattr(runner, "supports_filter"):
        try:
            return bool(runner.supports_filter(name))
        except Exception:  # pragma: no cover - injected fake
            pass
    if hasattr(runner, "capabilities"):
        try:
            caps = runner.capabilities() or {}
        except Exception:  # pragma: no cover - injected fake
            caps = {}
        filters = set(caps.get("filters") or ())
        if caps.get("filters_known") and name in filters:
            return True
    return False


def _preflight_lut(
    runner,
    lut,
    *,
    render_id: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    extra: dict[str, Any] = {}
    if render_id is not None:
        extra = {"render_id": render_id, "scope": "clip"}
    exists = Path(lut.path).is_file()
    lut_probe: dict[str, Any] = {
        "path": lut.path,
        "exists": exists,
        "interp": lut.interp,
        "intensity": lut.intensity,
        "filter_available": None,
        **extra,
    }
    if runner is not None and exists:
        lut_probe["filter_available"] = _runner_supports_filter(runner, "lut3d")
        if not lut_probe["filter_available"]:
            issues.append(
                {
                    "code": "lut_filter_unavailable",
                    "path": lut.path,
                    "missing_filters": ["lut3d"],
                    "message": (
                        "ffmpeg build lacks the lut3d filter required by "
                        "video_effects.lut"
                    ),
                    "hint": (
                        "install an ffmpeg built with lut3d support or remove "
                        "video_effects.lut"
                    ),
                    **extra,
                }
            )
    if not exists:
        issues.append(
            {
                "code": "lut_missing",
                "path": lut.path,
                "message": "LUT file not found (must be a .cube file inside data_root)",
                **extra,
            }
        )
    return lut_probe, issues


def _preflight_video_effects(runner, timeline) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Check LUT file / ffmpeg filter availability for stabilisation and LUTs."""

    issues: list[dict[str, Any]] = []
    info: dict[str, Any] = {"stabilize": None, "lut": None, "clip_luts": {}}
    effects = timeline.video_effects
    if effects is not None and effects.lut is not None:
        lut_probe, lut_issues = _preflight_lut(runner, effects.lut)
        issues.extend(lut_issues)
        info["lut"] = lut_probe
    for clip in timeline.clips:
        clip_effects = clip.video_effects
        if clip_effects is not None and clip_effects.lut is not None:
            clip_probe, clip_issues = _preflight_lut(
                runner, clip_effects.lut, render_id=clip.render_id
            )
            issues.extend(clip_issues)
            info["clip_luts"][clip.render_id] = clip_probe
    if effects is None:
        return issues, info
    if effects.stabilize is not None:
        stabilize = effects.stabilize
        stab_probe: dict[str, Any] = {
            "config": stabilize.to_dict(),
            "filters": {},
        }
        if runner is not None:
            missing: list[str] = []
            for name in ("vidstabdetect", "vidstabtransform"):
                ok = _runner_supports_filter(runner, name)
                stab_probe["filters"][name] = ok
                if not ok:
                    missing.append(name)
            if missing:
                issues.append(
                    {
                        "code": "stabilize_filter_unavailable",
                        "missing_filters": missing,
                        "message": (
                            "ffmpeg build lacks vid.stab filters required by "
                            "video_effects.stabilize"
                        ),
                        "hint": (
                            "install an ffmpeg built with --enable-libvidstab "
                            "(provides vidstabdetect/vidstabtransform) or remove "
                            "video_effects.stabilize"
                        ),
                    }
                )
        info["stabilize"] = stab_probe
    return issues, info


def _verify_render_outputs(
    runner,
    final_output: Path,
    concat_output: Path,
    timeline_frames: int,
    timeline_duration: float,
    has_tracks: bool,
) -> dict[str, Any]:
    final_probe = verify_clip(runner, final_output, require_video=True, require_audio=True)
    issues: list[dict[str, Any]] = []
    if not final_probe["decodable"]:
        issues.append(
            {
                "code": "output_invalid",
                "path": str(final_output),
                "reasons": final_probe["reasons"],
            }
        )
    videos = {
        "assembled": final_probe,
    }
    if has_tracks and concat_output != final_output:
        videos["video_cut"] = verify_clip(runner, concat_output, require_video=True)
    frame_count = final_probe.get("frame_count")
    if frame_count is not None and timeline_frames:
        if abs(int(frame_count) - int(timeline_frames)) > FRAME_TOLERANCE:
            issues.append(
                {
                    "code": "frame_count_mismatch",
                    "expected": int(timeline_frames),
                    "actual": int(frame_count),
                    "tolerance": FRAME_TOLERANCE,
                }
            )
    duration = final_probe.get("duration_sec")
    if duration is not None and timeline_duration:
        if abs(float(duration) - float(timeline_duration)) > max(
            DURATION_TOLERANCE_SEC, float(timeline_duration) * 0.1
        ):
            issues.append(
                {
                    "code": "duration_mismatch",
                    "expected": round(float(timeline_duration), 3),
                    "actual": duration,
                    "tolerance_sec": DURATION_TOLERANCE_SEC,
                }
            )
    return {"issues": issues, "videos": videos, "final": final_probe}


def create_assemble_plan(
    db,
    settings,
    ep_row,
    user,
    body,
    *,
    request=None,
    request_id: str | None = None,
    idem_key: str | None = None,
) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    series = series_row(db, series_id)
    policy = col(series, "audio_policy", "native") or "native"
    cut_row = resolve_episode_cut(
        db, ep_row, getattr(body, "cut_id", None), require_frozen=True
    )
    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    stale, stale_reason = cut_stale_state(db, cut_row)
    if stale:
        raise Error(
            "stale_tracks",
            409,
            cut_id=cut_id,
            cut_version=cut_version,
            stale_reason=stale_reason,
            hint="re-approve a new cut version after changing tracks",
        )
    tracks = tracks_from_row(cut_row["tracks_json"])
    required = required_tracks_for(policy, getattr(body, "required_tracks", None))
    missing = [track for track in required if not tracks.has(track)]
    if missing:
        raise Error(
            "missing_track",
            422,
            cut_id=cut_id,
            audio_policy=policy,
            missing=missing,
            message="required audio lane(s) missing for this audio_policy",
        )
    timeline, clip_infos, _timeline_data = build_cut_timeline(
        db, settings, ep_row, cut_row
    )

    retry_row = None
    if getattr(body, "retry_job_id", None):
        retry_row = fetch_job_row(db, body.retry_job_id)
        if retry_row["type"] != "assemble" or retry_row["target"] != cut_id:
            raise Error("job_target_mismatch", 409, job_id=retry_row["id"])
        if retry_row["status"] not in ("failed", "planned"):
            raise Error(
                "job_not_retryable", 409, job_id=retry_row["id"], job_status=retry_row["status"]
            )
        job_id = retry_row["id"]
        retry_count = int(retry_row["retry_count"] or 0) + 1
    else:
        job_id = new_id("job")
        retry_count = 0

    data_root = Path(settings.data_root).resolve()
    workspace = (
        episode_dir(data_root, series_id, episode_id)
        / "cuts"
        / safe_segment(cut_id, "cut")
        / f"v{cut_version}"
        / (safe_segment(job_id, "job") + (f"_r{retry_count}" if retry_count else ""))
    ).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    final_output = (workspace / "assembled.mp4").resolve()
    concat_output = (workspace / "video_cut.mp4").resolve() if tracks else final_output
    expected_duration = float(timeline.total_duration_sec)
    expected_frames = round(expected_duration * float(timeline.fps or 24.0))

    stabilize_commands: list[list[str]] = []
    stabilize_transforms: dict[str, str] | None = None
    stabilize_plan: dict[str, Any] | None = None
    stabilize_effect = (
        timeline.video_effects.stabilize if timeline.video_effects else None
    )
    if stabilize_effect is not None:
        stabilize_transforms = {
            clip.render_id: str(
                (workspace / f"stabilize_{safe_segment(clip.render_id)}.trf").resolve()
            )
            for clip in timeline.clips
        }
        stabilize_plan = {
            "enabled": True,
            "config": stabilize_effect.to_dict(),
            "transforms": stabilize_transforms,
            "analysis_commands": [],
        }
    try:
        if stabilize_effect is not None:
            stabilize_commands = build_stabilize_analysis_commands(
                timeline,
                stabilize_transforms or {},
                allowed_roots=[str(data_root)],
            )
            assert stabilize_plan is not None
            stabilize_plan["analysis_commands"] = stabilize_commands
        concat_filter = build_concat_filter(
            timeline, stabilize_transforms=stabilize_transforms
        )
        concat_argv = build_ffmpeg_concat_command(
            timeline,
            str(concat_output),
            allowed_roots=[str(data_root)],
            stabilize_transforms=stabilize_transforms,
        )
    except (TimelineError, PathPolicyError) as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc

    resolved_tracks: list[dict[str, Any]] = []
    integrity_issues: list[dict[str, Any]] = []
    mix_plan = None
    mix_command = None
    stem_commands: list[list[str]] = []
    mix_dict = None
    mux_command = None
    warnings: list[str] = []
    commands: list[list[str]] = [*stabilize_commands, concat_argv]
    mix_output = (workspace / "audio" / "final_mix.m4a").resolve()
    stems_dir = (workspace / "audio" / "stems").resolve()
    if tracks:
        resolved_tracks = [
            resolve_track_path(db, settings, ep_row, ref) for ref in tracks
        ]
        integrity_issues = check_track_integrity(db, resolved_tracks)
        lanes = [_resolved_lane_payload(item) for item in resolved_tracks]
        try:
            mix_plan = build_mix_plan(
                lanes,
                str(mix_output),
                stems_dir=str(stems_dir),
                audio_policy=policy,
                allowed_roots=[str(data_root)],
                preserve_stems=True,
                audio_codec="aac",
                audio_bitrate="192k",
                max_duration_sec=expected_duration if expected_duration > 0 else None,
            )
            mix_command = mix_plan.mix_command()
            stem_commands = mix_plan.stem_commands()
            mix_dict = mix_plan.to_dict()
        except (MixError, TimelineError) as exc:
            raise Error("invalid_track_plan", 422, detail=str(exc)) from exc
        warnings.extend(mix_plan.warnings)
        # ffmpeg does not create output directories itself.
        mix_output.parent.mkdir(parents=True, exist_ok=True)
        stems_dir.mkdir(parents=True, exist_ok=True)
        mux_command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(concat_output),
            "-i",
            str(mix_output),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            # pad short mixes with silence and cut long ones to the cut length
            "-af",
            "apad",
        ]
        if expected_duration > 0:
            mux_command.extend(["-t", f"{expected_duration:.3f}"])
        mux_command.extend(["-movflags", "+faststart", str(final_output)])
        commands.extend(stem_commands)
        commands.append(mix_command)
        commands.append(mux_command)

    version_issues = [i for i in integrity_issues if i["code"] == "track_version_mismatch"]
    if version_issues:
        raise Error(
            "track_version_mismatch",
            409,
            cut_id=cut_id,
            cut_version=cut_version,
            reasons=integrity_issues,
        )
    if integrity_issues:
        warnings.extend(issue["code"] for issue in integrity_issues)

    execute_requested = bool(getattr(body, "execute", False))
    strict = bool(getattr(body, "strict", False))
    runner, runner_error = runner_or_error(settings, request)
    execution: dict[str, Any] = {
        "status": "planned",
        "requested": execute_requested,
        "executed": False,
        "reasons": [],
        "runner": {},
        "probes": {},
        "verification": {},
        "commands": [],
        "failed_command_index": None,
    }
    if runner is not None and hasattr(runner, "diagnostics"):
        try:
            execution["runner"] = runner.diagnostics()
        except Exception:  # pragma: no cover - injected fake
            execution["runner"] = {}
    elif runner_error and runner_error.get("diagnostics"):
        # Unavailable runner: keep the discovery diagnostics for debugging.
        execution["runner"] = dict(runner_error["diagnostics"])

    executed = False
    job_status = "planned"
    job_error = None
    media: dict[str, Any] = {}
    manifest_path: Path | None = None

    if execute_requested:
        issues: list[dict[str, Any]] = []
        # 1) media existence + decodability (existence never depends on ffmpeg)
        media_issues, probes = _preflight_media(
            runner,
            clip_infos,
            resolved_tracks,
            list(timeline.effective_overlays()),
        )
        execution["probes"] = probes
        issues.extend(media_issues)
        effect_issues, effect_probe = _preflight_video_effects(runner, timeline)
        probes["video_effects"] = effect_probe
        issues.extend(effect_issues)
        # 2) ffmpeg/ffprobe availability comes after media problems so the first
        #    reason is stable across environments (clip_missing before
        #    ffmpeg_unavailable).
        if runner is None:
            issues.append(runner_error or {"code": "ffmpeg_unavailable"})
        # 3) stale/unregistered track assets
        issues.extend(
            issue for issue in integrity_issues if issue["code"] != "track_version_mismatch"
        )
        if issues:
            execution["status"] = "unavailable"
            execution["reasons"] = issues
            warnings.append("execute_requested_but_media_or_ffmpeg_unavailable")
            if strict:
                raise Error(
                    "assemble_preflight_failed",
                    422,
                    cut_id=cut_id,
                    cut_version=cut_version,
                    reasons=issues,
                    message="cannot execute assemble: media or ffmpeg unavailable",
                )
        else:
            assert runner is not None
            try:
                batch = runner.run_all(commands)
            except FfmpegUnavailable as exc:  # pragma: no cover - defensive
                batch = {"ok": False, "error": str(exc), "results": []}
            except RunnerPathError as exc:
                raise Error("invalid_path", 422, path=exc.path, reason=exc.reason) from exc
            except TimelineError as exc:  # pragma: no cover - defensive
                batch = {"ok": False, "error": str(exc), "results": []}
            execution["commands"] = batch.get("results", [])
            if not batch.get("ok"):
                execution["status"] = "failed"
                execution["reasons"] = [
                    {
                        "code": "ffmpeg_failed",
                        "error": batch.get("error"),
                        "failed_command_index": max(
                            0, int(batch.get("executed", 0)) - 1
                        )
                        if batch.get("executed")
                        else 0,
                    }
                ]
                job_status = "failed"
                job_error = str(batch.get("error"))
                removed = []
                for partial in (final_output, concat_output, mix_output):
                    if partial.is_file():
                        partial.unlink()
                        removed.append(str(partial))
                if removed:
                    execution["removed_partial_outputs"] = removed
            else:
                verification = _verify_render_outputs(
                    runner,
                    final_output,
                    concat_output,
                    expected_frames,
                    expected_duration,
                    bool(tracks),
                )
                execution["verification"] = {
                    "ok": not verification["issues"],
                    "issues": verification["issues"],
                    "expected_frames": expected_frames,
                    "expected_duration_sec": round(expected_duration, 3),
                    "videos": verification["videos"],
                }
                if verification["issues"]:
                    execution["status"] = "failed"
                    execution["reasons"] = verification["issues"]
                    job_status = "failed"
                    job_error = "output verification failed: " + ", ".join(
                        issue["code"] for issue in verification["issues"]
                    )
                else:
                    executed = True
                    execution["status"] = "executed"
                    execution["executed"] = True
                    job_status = "succeeded"

    if executed and runner is not None:
        embedding_payload = metadata_payload(
            schema_version=1,
            artifact_kind="assembled_video",
            job_id=job_id,
            cut_id=cut_id,
            cut_version=cut_version,
            episode_id=episode_id,
            series_id=series_id,
            audio_policy=policy,
            expected_frames=expected_frames,
            expected_duration_sec=round(expected_duration, 3),
            fps=float(timeline.fps or 24.0),
            embedded_at=now_iso(),
        )
        embedding = embed_artifact_metadata(
            final_output, embedding_payload, runner=runner
        )
        execution["embedded_metadata"] = embedding
        if embedding.get("status") == "failed":
            warnings.append(
                "embedded_metadata_failed:" + str(embedding.get("reason") or "unknown")
            )

    media = {}
    stems_media: list[dict[str, Any]] = []
    if executed and runner is not None:
        media["assembled"] = media_summary(runner, final_output)
        if concat_output != final_output:
            media["video_cut"] = media_summary(runner, concat_output)
        if tracks:
            media["mix"] = media_summary(runner, mix_output, probe=True)
            for resolved in resolved_tracks:
                stem_path = stems_dir / f"{resolved['track_type']}_stem.wav"
                stems_media.append(
                    {
                        "track_type": resolved["track_type"],
                        "asset_id": resolved["asset_id"],
                        "version": resolved["version"],
                        **media_summary(runner, stem_path),
                    }
                )

    stamp = now_iso()
    if retry_row is not None:
        db.execute(
            """UPDATE job SET status=?,error=?,retry_count=?,started_at=COALESCE(started_at,?),
                   finished_at=? WHERE id=?""",
            (
                job_status,
                job_error,
                retry_count,
                stamp if execute_requested else None,
                stamp if job_status in ("succeeded", "failed") else None,
                job_id,
            ),
        )
        job_row = fetch_job_row(db, job_id)
        job_doc = _job_doc(job_row)
    else:
        job_doc = insert_job(
            db,
            job_id=job_id,
            series_id=series_id,
            job_type="assemble",
            target=cut_id,
            priority=int(getattr(body, "priority", 0) or 0),
            status=job_status,
            idempotency_key=f"assemble:{idem_key}" if idem_key else None,
            error=job_error,
        )

    artifact_version = next_artifact_version(
        db, episode_id, ("assembled_video", "assemble_plan")
    )
    artifact_kind = "assembled_video" if executed else "assemble_plan"
    final_sha = media.get("assembled", {}).get("sha256") if executed else None
    final_size = media.get("assembled", {}).get("size_bytes") if executed else None
    assemble_metadata = {
        "job_id": job_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "executed": executed,
        "placeholder": not executed,
        "job_status": job_status,
        "ffmpeg": commands,
        "timeline": timeline.to_dict(),
        "effects": _effects_summary(timeline),
        "stabilize": stabilize_plan,
        "tracks": resolved_tracks,
        "warnings": warnings,
        "execution": execution,
        "embedded_metadata": execution.get("embedded_metadata"),
        "media": media,
        "stems": stems_media,
        "expected_frames": expected_frames,
        "expected_duration_sec": round(expected_duration, 3),
    }
    artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind=artifact_kind,
        version=artifact_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(final_output),
        sha256=final_sha,
        size_bytes=final_size,
        metadata=assemble_metadata,
        created_by=getattr(user, "agent", None),
    )

    extra_artifacts: list[dict[str, Any]] = []
    if executed and runner is not None:
        manifest_doc = {
            "kind": "assemble_manifest",
            "generated_at": stamp,
            "episode_id": episode_id,
            "series_id": series_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "job_id": job_id,
            "audio_policy": policy,
            "timeline": timeline.to_dict(),
            "effects": _effects_summary(timeline),
            "stabilize": stabilize_plan,
            "placements": [placement.to_dict() for placement in timeline.placements()],
            "clips": clip_infos,
            "tracks": resolved_tracks,
            "mix": mix_dict,
            "commands": execution["commands"],
            "probes": execution["probes"],
            "verification": execution["verification"],
            "embedded_metadata": execution.get("embedded_metadata"),
            "media": media,
            "stems": stems_media,
            "warnings": warnings,
            "runner": execution["runner"],
            "expected_frames": expected_frames,
            "expected_duration_sec": round(expected_duration, 3),
        }
        manifest_text = json.dumps(
            manifest_doc, ensure_ascii=False, indent=2, sort_keys=True
        )
        manifest_path = (workspace / "assemble_manifest.json").resolve()
        atomic_write_text(manifest_path, manifest_text)
        manifest_version = next_artifact_version(
            db, episode_id, ("assemble_manifest",)
        )
        extra_artifacts.append(
            insert_artifact(
                db,
                episode_id=episode_id,
                series_id=series_id,
                kind="assemble_manifest",
                version=manifest_version,
                cut_id=cut_id,
                cut_version=cut_version,
                path=str(manifest_path),
                sha256=sha256_file(manifest_path),
                size_bytes=len(manifest_text.encode("utf8")),
                metadata={
                    "job_id": job_id,
                    "cut_id": cut_id,
                    "cut_version": cut_version,
                    "media": media,
                    "stems": stems_media,
                },
                created_by=getattr(user, "agent", None),
            )
        )
        if media.get("mix", {}).get("exists"):
            extra_artifacts.append(
                insert_artifact(
                    db,
                    episode_id=episode_id,
                    series_id=series_id,
                    kind="audio_mix",
                    version=next_artifact_version(db, episode_id, ("audio_mix",)),
                    cut_id=cut_id,
                    cut_version=cut_version,
                    path=str(mix_output),
                    sha256=media["mix"].get("sha256"),
                    size_bytes=media["mix"].get("size_bytes"),
                    metadata={
                        "job_id": job_id,
                        "cut_id": cut_id,
                        "cut_version": cut_version,
                        **media["mix"],
                    },
                    created_by=getattr(user, "agent", None),
                )
            )
        for stem in stems_media:
            if not stem.get("exists"):
                continue
            extra_artifacts.append(
                insert_artifact(
                    db,
                    episode_id=episode_id,
                    series_id=series_id,
                    kind="audio_stem",
                    version=next_artifact_version(db, episode_id, ("audio_stem",)),
                    cut_id=cut_id,
                    cut_version=cut_version,
                    path=stem["path"],
                    sha256=stem.get("sha256"),
                    size_bytes=stem.get("size_bytes"),
                    metadata={
                        "job_id": job_id,
                        "track_type": stem["track_type"],
                        "asset_id": stem["asset_id"],
                        "version": stem["version"],
                        "cut_id": cut_id,
                        "cut_version": cut_version,
                        **stem,
                    },
                    created_by=getattr(user, "agent", None),
                )
            )

    events: list[dict[str, Any]] = []
    queued_cursor = append_event(
        db,
        "job.queued",
        job_id,
        {
            "type": "assemble",
            "episode_id": episode_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "planned": not executed,
            "status": job_status,
            "retry": retry_row is not None,
            "retry_count": retry_count,
            "execution_status": execution["status"],
            "by": getattr(user, "agent", None),
            "request_id": request_id,
        },
        series_id,
    )
    events.append({"type": "job.queued", "cursor": queued_cursor})
    if job_status in ("succeeded", "failed"):
        kind = "job.done" if job_status == "succeeded" else "job.failed"
        cursor = append_event(
            db,
            kind,
            job_id,
            {
                "type": "assemble",
                "episode_id": episode_id,
                "cut_id": cut_id,
                "cut_version": cut_version,
                "status": job_status,
                "error": job_error,
                "execution_status": execution["status"],
            },
            series_id,
        )
        events.append({"type": kind, "cursor": cursor})
    if executed:
        stage_cursor = append_stage_event(
            db,
            episode_id,
            series_id,
            "assembled",
            {
                "cut_id": cut_id,
                "cut_version": cut_version,
                "job_id": job_id,
                "artifact_id": artifact["id"],
                "sha256": final_sha,
                "duration_sec": media.get("assembled", {}).get("duration_sec"),
                "frame_count": media.get("assembled", {}).get("frame_count"),
            },
        )
        events.append({"type": "episode.stage_changed", "cursor": stage_cursor})

    return {
        "job_id": job_id,
        "job": job_doc,
        "status": job_status,
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "audio_policy": policy,
        "required_tracks": required,
        "tracks": resolved_tracks,
        "tracks_fingerprint": tracks.fingerprint(),
        "empty_tracks": len(tracks) == 0,
        "timeline": timeline.to_dict(),
        "effects": _effects_summary(timeline),
        "stabilize": stabilize_plan,
        "placements": [placement.to_dict() for placement in timeline.placements()],
        "clips": clip_infos,
        "output": {
            "path": str(final_output),
            "video_cut_path": str(concat_output),
            "mix_path": str(mix_output) if tracks else None,
            "stems_dir": str(stems_dir) if tracks else None,
            "workspace": str(workspace),
            "manifest_path": str(manifest_path) if manifest_path else None,
            "placeholder": not executed,
            "real": executed,
        },
        "plan": {
            "ffmpeg": concat_argv,
            "filter_complex": concat_filter,
            "mix": mix_dict,
            "mix_command": mix_command,
            "stem_commands": stem_commands,
            "mux_command": mux_command,
            "commands": commands,
            "stabilize_commands": stabilize_commands,
            "stabilize": stabilize_plan,
            "warnings": warnings,
            "execute_requested": execute_requested,
            "expected_frames": expected_frames,
            "expected_duration_sec": round(expected_duration, 3),
        },
        "artifact": {
            "artifact_id": artifact["id"],
            "url": artifact_url(episode_id, artifact["id"]),
            "path": str(final_output),
            "kind": artifact_kind,
            "version": artifact_version,
            "sha256": final_sha,
            "size_bytes": final_size,
            "placeholder": not executed,
        },
        "media": media,
        "stems": stems_media,
        "artifacts": [
            {
                "artifact_id": item["id"],
                "kind": item["kind"],
                "version": item["version"],
                "path": item["path"],
                "sha256": item["sha256"],
                "url": artifact_url(episode_id, item["id"]),
            }
            for item in extra_artifacts
        ],
        "executed": executed,
        "execution": execution,
        "embedded_metadata": execution.get("embedded_metadata"),
        "issues": execution.get("reasons") or [],
        "retry_count": retry_count,
        "warnings": warnings,
        "events": events,
        "created_at": stamp,
    }
