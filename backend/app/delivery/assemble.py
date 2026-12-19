"""Assemble planning for a frozen cut (ffmpeg concat + audio mix plan)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..audio.mix import MixError, build_mix_plan
from ..audio.timeline import (
    PathPolicyError,
    TimelineError,
    build_concat_filter,
    build_ffmpeg_concat_command,
)
from ..core.errors import Error
from .assemble_tracks import required_tracks_for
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
from .storage import now_iso, output_root, safe_segment, sha256_file
from .timeline_build import build_cut_timeline, resolve_track_path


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


def _ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _run_commands(commands: list[list[str]], timeout: int = 900) -> tuple[bool, str | None]:
    for command in commands:
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-2000:]
            return False, f"ffmpeg exited {proc.returncode}: {tail}"
    return True, None


def create_assemble_plan(
    db,
    settings,
    ep_row,
    user,
    body,
    *,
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
        output_root(data_root, series_id, episode_id)
        / "assemble"
        / f"{safe_segment(episode_id)}_cut_{safe_segment(cut_id)}_v{cut_version}"
        / safe_segment(job_id)
    ).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    final_output = (workspace / "assembled.mp4").resolve()
    concat_output = (workspace / "video_cut.mp4").resolve() if tracks else final_output

    try:
        concat_filter = build_concat_filter(timeline)
        concat_argv = build_ffmpeg_concat_command(
            timeline,
            str(concat_output),
            allowed_roots=[str(data_root)],
        )
    except (TimelineError, PathPolicyError) as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc

    resolved_tracks: list[dict[str, Any]] = []
    mix_plan = None
    mix_command = None
    stem_commands: list[list[str]] = []
    mix_dict = None
    mux_command = None
    warnings: list[str] = []
    commands: list[list[str]] = [concat_argv]
    if tracks:
        resolved_tracks = [
            resolve_track_path(db, settings, ep_row, ref) for ref in tracks
        ]
        lanes = [_resolved_lane_payload(item) for item in resolved_tracks]
        mix_output = (workspace / "audio" / "final_mix.m4a").resolve()
        stems_dir = (workspace / "audio" / "stems").resolve()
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
            )
            mix_command = mix_plan.mix_command()
            stem_commands = mix_plan.stem_commands()
            mix_dict = mix_plan.to_dict()
        except (MixError, TimelineError) as exc:
            raise Error("invalid_track_plan", 422, detail=str(exc)) from exc
        warnings.extend(mix_plan.warnings)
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
            "-movflags",
            "+faststart",
            str(final_output),
        ]
        commands.extend(stem_commands)
        commands.append(mix_command)
        commands.append(mux_command)

    executed = False
    job_status = "planned"
    job_error = None
    if getattr(body, "execute", False):
        media_paths = [info["path"] for info in clip_infos]
        missing_files = [path for path in media_paths if not Path(path).is_file()]
        if tracks:
            missing_files.extend(
                item["path"]
                for item in resolved_tracks
                if not Path(item["path"]).is_file()
            )
        if missing_files or not _ffmpeg_available():
            warnings.append("execute_requested_but_media_or_ffmpeg_unavailable")
        else:
            ok, error = _run_commands(commands)
            if ok:
                executed = True
                job_status = "succeeded"
            else:
                job_status = "failed"
                job_error = error

    stamp = now_iso()
    if retry_row is not None:
        db.execute(
            """UPDATE job SET status=?,error=?,retry_count=?,started_at=COALESCE(started_at,?),
                   finished_at=? WHERE id=?""",
            (
                job_status,
                job_error,
                retry_count,
                stamp if body.execute else None,
                stamp if job_status in ("succeeded", "failed") else None,
                job_id,
            ),
        )
        job_row = fetch_job_row(db, job_id)
        job_doc = {
            "id": job_row["id"],
            "series_id": job_row["series_id"],
            "type": job_row["type"],
            "target": job_row["target"],
            "priority": job_row["priority"],
            "status": job_row["status"],
            "retry_count": int(job_row["retry_count"] or 0),
            "error": job_row["error"],
            "created_at": job_row["created_at"],
            "started_at": job_row["started_at"],
            "finished_at": job_row["finished_at"],
        }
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
    final_sha = sha256_file(final_output) if executed else None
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
        size_bytes=final_output.stat().st_size if executed and final_output.is_file() else None,
        metadata={
            "job_id": job_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "executed": executed,
            "placeholder": not executed,
            "job_status": job_status,
            "ffmpeg": commands,
            "timeline": timeline.to_dict(),
            "tracks": resolved_tracks,
            "warnings": warnings,
        },
        created_by=getattr(user, "agent", None),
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
        "placements": [placement.to_dict() for placement in timeline.placements()],
        "clips": clip_infos,
        "output": {
            "path": str(final_output),
            "video_cut_path": str(concat_output),
            "mix_path": str(workspace / "audio" / "final_mix.m4a") if tracks else None,
            "stems_dir": str(workspace / "audio" / "stems") if tracks else None,
            "workspace": str(workspace),
            "placeholder": not executed,
        },
        "plan": {
            "ffmpeg": concat_argv,
            "filter_complex": concat_filter,
            "mix": mix_dict,
            "mix_command": mix_command,
            "stem_commands": stem_commands,
            "mux_command": mux_command,
            "commands": commands,
            "warnings": warnings,
            "execute_requested": bool(getattr(body, "execute", False)),
        },
        "artifact": {
            "artifact_id": artifact["id"],
            "url": artifact_url(episode_id, artifact["id"]),
            "path": str(final_output),
            "kind": artifact_kind,
            "version": artifact_version,
            "sha256": final_sha,
            "placeholder": not executed,
        },
        "executed": executed,
        "retry_count": retry_count,
        "warnings": warnings,
        "events": events,
        "created_at": stamp,
    }
