"""Structural QA for lip-synced videos (no SyncNet weights required).

We do not claim a learned lip-sync score: this report verifies that the output
is a readable video with the expected resolution, frame count/duration and an
audio track whose duration matches the timeline, and (when the adapter script
reports them) that a face was detected in most frames and that the mouth
region actually changed versus the source frames.  Learned SyncNet LSE-C/LSE-D
scoring is explicitly reported as unavailable.
"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

from .audio_probe import find_ffprobe

LIPSYNC_QA_SCHEMA = "tela.audio.lipsync_qa.v1"


def _run_ffprobe(ffprobe: str | None, path: str, timeout: float = 30.0) -> dict[str, Any]:
    binary = find_ffprobe(ffprobe)
    if not binary:
        return {"ok": False, "error": "ffprobe_not_found"}
    try:
        proc = subprocess.run(
            [
                binary,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                path,
            ],
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "ffprobe_timeout"}
    except OSError as exc:
        return {"ok": False, "error": f"ffprobe_error:{type(exc).__name__}"}
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": "ffprobe_failed",
            "stderr": (proc.stderr or "")[-300:],
        }
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError:
        return {"ok": False, "error": "ffprobe_bad_json"}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "ffprobe_bad_payload"}
    streams = payload.get("streams") if isinstance(payload.get("streams"), list) else []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"), None
    )
    audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"), None
    )
    fmt = payload.get("format") if isinstance(payload.get("format"), Mapping) else {}

    def _number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    duration = _number(fmt.get("duration"))
    if duration is None and video is not None:
        duration = _number(video.get("duration"))
    fps = None
    if video is not None:
        for key in ("avg_frame_rate", "r_frame_rate"):
            raw = str(video.get(key) or "")
            if "/" in raw:
                num, _, den = raw.partition("/")
                try:
                    num_f, den_f = float(num), float(den)
                    if den_f:
                        fps = round(num_f / den_f, 4)
                        break
                except ValueError:
                    continue
            else:
                fps = _number(raw)
                if fps:
                    break
    nb_frames = _number(video.get("nb_frames")) if video is not None else None
    if nb_frames is None and duration is not None and fps:
        nb_frames = round(duration * fps, 3)
    return {
        "ok": True,
        "format": {
            "format_name": fmt.get("format_name"),
            "duration_sec": duration,
            "size_bytes": int(fmt.get("size") or 0),
            "bit_rate": _number(fmt.get("bit_rate")),
        },
        "video": None
        if video is None
        else {
            "codec_name": video.get("codec_name"),
            "width": video.get("width"),
            "height": video.get("height"),
            "fps": fps,
            "nb_frames": nb_frames,
            "duration_sec": _number(video.get("duration")) or duration,
            "pix_fmt": video.get("pix_fmt"),
        },
        "audio": None
        if audio is None
        else {
            "codec_name": audio.get("codec_name"),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
            "duration_sec": _number(audio.get("duration")) or duration,
        },
        "has_video": video is not None,
        "has_audio": audio is not None,
    }


def run_lipsync_qa(
    video_path: str,
    *,
    source_video_path: str | None = None,
    audio_path: str | None = None,
    result_metadata: Mapping[str, Any] | None = None,
    ffprobe: str | None = None,
    probe: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    metadata = dict(result_metadata or {})
    if metadata.get("placeholder"):
        return {
            "schema": LIPSYNC_QA_SCHEMA,
            "method": "structural",
            "status": "unknown",
            "passed": None,
            "verified": False,
            "needs_human_review": True,
            "placeholder": True,
            "simulated": True,
            "checks": [
                {
                    "name": "real_output",
                    "status": "unknown",
                    "message": "placeholder lip-sync output; no real media to verify",
                }
            ],
            "metrics": {},
            "issues": [
                {
                    "code": "placeholder_output",
                    "severity": "warn",
                    "message": "lip-sync adapter is a deterministic fake; QA is simulated",
                }
            ],
            "syncnet": {
                "available": False,
                "reason": "no SyncNet weights installed; structural lip-motion metrics only",
            },
        }
    probe_fn = probe or (lambda path: _run_ffprobe(ffprobe, path))
    output = probe_fn(video_path)
    source = probe_fn(source_video_path) if source_video_path else None
    audio_probe = probe_fn(audio_path) if audio_path else None
    checks: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    def add_check(name: str, status: str, message: str, measured: Any = None, threshold: Any = None) -> None:
        checks.append(
            {
                "name": name,
                "status": status,
                "message": message,
                "measured": measured,
                "threshold": threshold,
            }
        )

    readable = bool(output.get("ok")) and bool(output.get("has_video"))
    add_check(
        "output_readable",
        "pass" if readable else "fail",
        "output video is readable"
        if readable
        else f"output video is not readable ({output.get('error') or 'no video stream'})",
        measured={"ok": bool(output.get("ok")), "has_video": bool(output.get("has_video"))},
    )
    if not readable:
        issues.append(
            {
                "code": "output_unreadable",
                "severity": "fail",
                "message": "output video failed ffprobe inspection",
            }
        )
        return {
            "schema": LIPSYNC_QA_SCHEMA,
            "method": "structural",
            "status": "fail",
            "passed": False,
            "verified": False,
            "needs_human_review": True,
            "placeholder": False,
            "simulated": False,
            "checks": checks,
            "metrics": {"output": output},
            "issues": issues,
            "syncnet": {
                "available": False,
                "reason": "no SyncNet weights installed; structural lip-motion metrics only",
            },
        }

    out_video = output.get("video") or {}
    out_format = output.get("format") or {}
    out_audio = output.get("audio")
    src_video = (source or {}).get("video") if source and source.get("ok") else None
    src_format = (source or {}).get("format") if source and source.get("ok") else None

    out_duration = out_format.get("duration_sec")
    src_duration = src_format.get("duration_sec") if src_format else None
    if src_duration and out_duration:
        tolerance = max(0.15, float(src_duration) * 0.02)
        delta = abs(float(out_duration) - float(src_duration))
        duration_ok = delta <= tolerance
        add_check(
            "duration_matches_source",
            "pass" if duration_ok else "fail",
            f"output duration {out_duration:.3f}s vs source {src_duration:.3f}s",
            measured={"output_sec": out_duration, "source_sec": src_duration, "delta_sec": round(delta, 4)},
            threshold={"tolerance_sec": round(tolerance, 4)},
        )
        if not duration_ok:
            issues.append(
                {
                    "code": "duration_mismatch",
                    "severity": "fail",
                    "message": "output duration differs from the source video",
                    "delta_sec": round(delta, 4),
                }
            )
    else:
        add_check(
            "duration_matches_source",
            "warn",
            "source/output duration unavailable for comparison",
            measured={"output_sec": out_duration, "source_sec": src_duration},
        )

    if src_video:
        same_resolution = (
            out_video.get("width") == src_video.get("width")
            and out_video.get("height") == src_video.get("height")
        )
        add_check(
            "resolution_matches_source",
            "pass" if same_resolution else "fail",
            f"{out_video.get('width')}x{out_video.get('height')} vs "
            f"{src_video.get('width')}x{src_video.get('height')}",
            measured={
                "output": [out_video.get("width"), out_video.get("height")],
                "source": [src_video.get("width"), src_video.get("height")],
            },
        )
        if not same_resolution:
            issues.append(
                {
                    "code": "resolution_mismatch",
                    "severity": "fail",
                    "message": "output resolution differs from source",
                }
            )
        src_frames = src_video.get("nb_frames")
        out_frames = out_video.get("nb_frames")
        if src_frames and out_frames:
            frame_tolerance = max(2.0, float(src_frames) * 0.02)
            delta_frames = abs(float(out_frames) - float(src_frames))
            frames_ok = delta_frames <= frame_tolerance
            add_check(
                "frames_match_source",
                "pass" if frames_ok else "fail",
                f"output {out_frames} frames vs source {src_frames}",
                measured={"output": out_frames, "source": src_frames, "delta": delta_frames},
                threshold={"tolerance_frames": round(frame_tolerance, 2)},
            )
            if not frames_ok:
                issues.append(
                    {
                        "code": "frame_count_mismatch",
                        "severity": "fail",
                        "message": "output frame count differs from source",
                    }
                )
    else:
        add_check(
            "resolution_matches_source",
            "warn",
            "source video probe unavailable; cannot compare resolution",
        )

    if out_audio:
        add_check(
            "audio_stream",
            "pass",
            f"audio stream present ({out_audio.get('codec_name')})",
            measured=out_audio,
        )
        if out_duration and out_audio.get("duration_sec"):
            delta = abs(float(out_audio["duration_sec"]) - float(out_duration))
            audio_sync_ok = delta <= 0.25
            add_check(
                "audio_duration_matches_video",
                "pass" if audio_sync_ok else "fail",
                f"audio {out_audio['duration_sec']:.3f}s vs video {out_duration:.3f}s",
                measured={"audio_sec": out_audio["duration_sec"], "video_sec": out_duration},
                threshold={"tolerance_sec": 0.25},
            )
            if not audio_sync_ok:
                issues.append(
                    {
                        "code": "audio_video_duration_mismatch",
                        "severity": "fail",
                        "message": "muxed audio duration does not match video duration",
                    }
                )
    else:
        add_check("audio_stream", "fail", "output has no audio stream")
        issues.append(
            {
                "code": "audio_stream_missing",
                "severity": "fail",
                "message": "lipsync output has no audio stream",
            }
        )

    if audio_probe and audio_probe.get("format", {}).get("duration_sec"):
        requested_duration = audio_probe["format"]["duration_sec"]
        if out_audio and out_audio.get("duration_sec"):
            delta = abs(float(out_audio["duration_sec"]) - float(requested_duration))
            # Input audio may be padded/trimmed to the video length.
            allowed = 0.25 if not src_duration else max(0.25, abs(float(src_duration) - float(requested_duration)) + 0.25)
            matches_input = delta <= allowed
            add_check(
                "audio_matches_input",
                "pass" if matches_input else "warn",
                f"output audio {out_audio['duration_sec']:.3f}s vs input {requested_duration:.3f}s",
                measured={"output_sec": out_audio["duration_sec"], "input_sec": requested_duration},
                threshold={"tolerance_sec": round(allowed, 3)},
            )

    sidecar = metadata.get("sidecar") if isinstance(metadata.get("sidecar"), Mapping) else {}
    lipsync_metrics = metadata.get("lip_sync_metrics")
    if lipsync_metrics is None and isinstance(sidecar, Mapping):
        lipsync_metrics = sidecar.get("lip_sync_metrics")
    if isinstance(lipsync_metrics, Mapping):
        face_ratio = lipsync_metrics.get("face_detected_ratio")
        mouth_changed = lipsync_metrics.get("mouth_changed_frames")
        good = True
        if isinstance(face_ratio, (int, float)) and face_ratio < 0.8:
            good = False
        if isinstance(mouth_changed, (int, float)) and mouth_changed <= 0:
            good = False
        add_check(
            "lip_sync_structural",
            "pass" if good else "warn",
            "face detected and mouth region changed in generated frames"
            if good
            else "face/mouth structural metrics are weak; inspect manually",
            measured=dict(lipsync_metrics),
        )
        if not good:
            issues.append(
                {
                    "code": "weak_lip_motion",
                    "severity": "warn",
                    "message": "structural face/mouth metrics are weak; manual QC recommended",
                }
            )
    else:
        add_check(
            "lip_sync_structural",
            "unknown",
            "no structural face/mouth metrics were reported by the adapter",
        )

    statuses = [check["status"] for check in checks]
    if "fail" in statuses:
        status = "fail"
    elif "warn" in statuses or "unknown" in statuses:
        status = "warn"
    else:
        status = "pass"
    return {
        "schema": LIPSYNC_QA_SCHEMA,
        "method": "structural",
        "status": status,
        "passed": status == "pass",
        "verified": status == "pass",
        "needs_human_review": status != "pass",
        "placeholder": False,
        "simulated": False,
        "checks": checks,
        "metrics": {
            "output": output,
            "source": source,
            "input_audio": audio_probe,
            "lip_sync_metrics": dict(lipsync_metrics)
            if isinstance(lipsync_metrics, Mapping)
            else None,
        },
        "issues": issues,
        "syncnet": {
            "available": False,
            "reason": "no SyncNet weights installed; structural lip-motion metrics only",
        },
    }


__all__ = ["LIPSYNC_QA_SCHEMA", "run_lipsync_qa"]
