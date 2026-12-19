"""Dialogue check: compare ASR transcript against the English script lines.

Policy (plan v4.7): dialogue check only *flags* suspicions (missing line,
extra line, repeat-count mismatch) with suggested clip times for human
listen-back.  It never auto-rejects and never judges pronunciation.
"""

from __future__ import annotations

import difflib
import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..core.errors import Error
from .models import DialogueCheckRequest
from .repo import (
    append_stage_event,
    artifact_row_to_dict,
    artifact_url,
    insert_artifact,
    list_artifact_rows,
    next_artifact_version,
)
from .sources import build_script_cues, normalize_text
from .storage import atomic_write_text, output_root, safe_segment, sha256_text
from .subtitles import parse_srt, resolve_transcript


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def run_dialogue_check(
    db,
    settings,
    ep_row,
    cut_row,
    user,
    body: DialogueCheckRequest | None = None,
    *,
    request=None,
) -> dict[str, Any]:
    body = body or DialogueCheckRequest()
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    data = build_script_cues(
        db,
        settings,
        ep_row,
        cut_row,
        beats=body.beats,
        lines=body.lines,
        script=body.script,
        retime=body.retime,
    )
    script_items = []
    for cue in data["cues"]:
        norm = normalize_text(cue.text)
        if not norm:
            continue
        script_items.append(
            {
                "cue": cue,
                "text": cue.text,
                "norm": norm,
                "start_sec": cue.start_sec,
                "end_sec": cue.end_sec,
                "segment_id": cue.segment_id,
                "index": cue.index,
            }
        )
    if not script_items:
        raise Error("no_script_lines", 422, episode_id=episode_id)

    segments, whisper_info, _ = resolve_transcript(
        request, db, settings, ep_row, cut_row, body
    )
    if not segments and body.transcript is None:
        raise Error(
            "transcriber_unavailable",
            422,
            detail="inject app.state.whisper / app.state.transcriber or pass transcript",
        )
    transcript_items = [
        {
            "index": index,
            "text": seg["text"],
            "norm": normalize_text(seg["text"]),
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
        }
        for index, seg in enumerate(segments)
    ]

    threshold = float(body.match_threshold)
    lookahead = int(body.lookahead)
    pointer = 0
    matched_pair: dict[int, int] = {}
    used_transcript: set[int] = set()
    for script_pos, item in enumerate(script_items):
        best_index = None
        best_score = 0.0
        upper = min(len(transcript_items), pointer + max(1, lookahead))
        for t_index in range(pointer, upper):
            if t_index in used_transcript:
                continue
            t_item = transcript_items[t_index]
            score = _similarity(item["norm"], t_item["norm"])
            # Prefer time overlap if scores tie.
            if (
                score > best_score + 1e-9
                or (
                    abs(score - best_score) <= 1e-9
                    and best_index is not None
                    and _overlap(item, t_item) > _overlap(item, transcript_items[best_index])
                )
            ):
                best_score = score
                best_index = t_index
        if best_index is not None and best_score >= threshold:
            matched_pair[script_pos] = best_index
            used_transcript.add(best_index)
            pointer = best_index + 1

    flags: list[dict[str, Any]] = []
    missing_flags: list[dict[str, Any]] = []
    extra_flags: list[dict[str, Any]] = []
    for script_pos, item in enumerate(script_items):
        if script_pos in matched_pair:
            continue
        cue = item["cue"]
        flag = {
            "type": "missing_line",
            "severity": "flag",
            "auto_reject": False,
            "script_index": item["index"],
            "text": item["text"],
            "transcript_text": None,
            "message": "script line is missing from the recognized speech",
            "suggested_clip": {
                "start_sec": item["start_sec"],
                "end_sec": item["end_sec"],
                "segment_id": item["segment_id"],
                "source": "script",
            },
        }
        missing_flags.append(flag)

    for t_index, t_item in enumerate(transcript_items):
        if t_index in used_transcript:
            continue
        flag = {
            "type": "extra_line",
            "severity": "flag",
            "auto_reject": False,
            "script_index": None,
            "text": None,
            "transcript_text": t_item["text"],
            "message": "recognized speech segment is not in the script",
            "suggested_clip": {
                "start_sec": t_item["start_sec"],
                "end_sec": t_item["end_sec"],
                "segment_id": None,
                "source": "transcript",
            },
        }
        extra_flags.append(flag)

    missing_flags.sort(key=lambda f: f["suggested_clip"]["start_sec"])
    extra_flags.sort(key=lambda f: f["suggested_clip"]["start_sec"])
    flags.extend(missing_flags)
    flags.extend(extra_flags)

    # Repeat count comparison per normalized line (scripts often repeat a target sentence).
    expected = Counter(item["norm"] for item in script_items)
    actual: Counter = Counter()
    transcript_occurrences: dict[str, list[dict[str, Any]]] = {}
    for script_pos, t_index in matched_pair.items():
        norm = script_items[script_pos]["norm"]
        actual[norm] += 1
        transcript_occurrences.setdefault(norm, []).append(
            {
                "start_sec": transcript_items[t_index]["start_sec"],
                "end_sec": transcript_items[t_index]["end_sec"],
                "text": transcript_items[t_index]["text"],
            }
        )
    for t_index, t_item in enumerate(transcript_items):
        if t_index in used_transcript:
            continue
        if t_item["norm"] in expected:
            actual[t_item["norm"]] += 1
            transcript_occurrences.setdefault(t_item["norm"], []).append(
                {
                    "start_sec": t_item["start_sec"],
                    "end_sec": t_item["end_sec"],
                    "text": t_item["text"],
                }
            )
    seen_norms: list[str] = []
    for item in script_items:
        if item["norm"] not in seen_norms:
            seen_norms.append(item["norm"])
    repeat_flags: list[dict[str, Any]] = []
    for norm in seen_norms:
        expected_count = int(expected[norm])
        actual_count = int(actual.get(norm, 0))
        if expected_count == actual_count:
            continue
        script_occurrences = [
            {
                "start_sec": item["start_sec"],
                "end_sec": item["end_sec"],
                "segment_id": item["segment_id"],
                "text": item["text"],
            }
            for item in script_items
            if item["norm"] == norm
        ]
        first = next(item for item in script_items if item["norm"] == norm)
        repeat_flags.append(
            {
                "type": "repeat_count_mismatch",
                "severity": "flag",
                "auto_reject": False,
                "script_index": first["index"],
                "text": first["text"],
                "transcript_text": None,
                "expected_count": expected_count,
                "actual_count": actual_count,
                "message": (
                    f"expected {expected_count} occurrence(s) from the script, "
                    f"recognized {actual_count}"
                ),
                "suggested_clip": {
                    "start_sec": first["start_sec"],
                    "end_sec": first["end_sec"],
                    "segment_id": first["segment_id"],
                    "source": "script",
                },
                "script_occurrences": script_occurrences,
                "transcript_occurrences": transcript_occurrences.get(norm, []),
            }
        )
    flags.extend(repeat_flags)

    # Timing drift: matched lines whose recognized start is far from the script
    # window.  Only a flag for human listen-back; never a rejection.
    drift_limit = float(body.max_drift_sec)
    drift_flags: list[dict[str, Any]] = []
    drifts: list[float] = []
    for script_pos, t_index in sorted(matched_pair.items(), key=lambda kv: kv[1]):
        item = script_items[script_pos]
        t_item = transcript_items[t_index]
        drift = round(float(t_item["start_sec"]) - float(item["start_sec"]), 3)
        drifts.append(abs(drift))
        if abs(drift) <= drift_limit:
            continue
        drift_flags.append(
            {
                "type": "timing_drift",
                "severity": "flag",
                "auto_reject": False,
                "script_index": item["index"],
                "text": item["text"],
                "transcript_text": t_item["text"],
                "drift_sec": drift,
                "max_drift_sec": drift_limit,
                "script_start_sec": round(float(item["start_sec"]), 3),
                "script_end_sec": round(float(item["end_sec"]), 3),
                "transcript_start_sec": round(float(t_item["start_sec"]), 3),
                "transcript_end_sec": round(float(t_item["end_sec"]), 3),
                "message": (
                    f"recognized speech starts {drift:+.2f}s away from the script "
                    f"window (limit {drift_limit:.2f}s); listen back to this clip"
                ),
                "suggested_clip": {
                    "start_sec": max(0.0, round(float(t_item["start_sec"]) - 0.5, 3)),
                    "end_sec": round(float(t_item["end_sec"]) + 0.5, 3),
                    "segment_id": item["segment_id"],
                    "source": "transcript",
                },
            }
        )
    drift_flags.sort(key=lambda f: f["suggested_clip"]["start_sec"])
    flags.extend(drift_flags)

    subtitle_alignment = _subtitle_alignment(
        db, cut_row, script_items, tolerance=max(0.05, drift_limit)
    )

    suggested_clips: list[dict[str, Any]] = []
    seen_clips: set[tuple] = set()
    for flag in flags:
        clip = flag.get("suggested_clip")
        if not clip:
            continue
        key = (
            round(float(clip["start_sec"]), 3),
            round(float(clip["end_sec"]), 3),
            clip.get("segment_id"),
            flag["type"],
        )
        if key in seen_clips:
            continue
        seen_clips.add(key)
        suggested_clips.append({**clip, "reason": flag["type"]})

    summary = {
        "script_lines": len(script_items),
        "transcript_segments": len(transcript_items),
        "matched": len(matched_pair),
        "missing": len(missing_flags),
        "extra": len(extra_flags),
        "repeat_mismatch": len(repeat_flags),
        "flags": len(flags),
    }
    timing = {
        "max_drift_sec": drift_limit,
        "drift_flags": len(drift_flags),
        "max_observed_drift_sec": round(max(drifts), 3) if drifts else 0.0,
        "compared": len(matched_pair),
    }
    whisper_info = dict(whisper_info)
    whisper_info["matched"] = len(matched_pair)
    whisper_info["used"] = bool(segments)
    whisper_info["segments"] = len(segments)
    if segments:
        whisper_info["source"] = whisper_info.get("source") or "injected"
    document: dict[str, Any] = {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_row["id"] if cut_row is not None else None,
        "cut_version": int(cut_row["version"] or 1) if cut_row is not None else None,
        "passed": len(flags) == 0,
        "verdict": "clean" if not flags else "flagged",
        "auto_reject": False,
        "rejection_reason": None,
        "flags": flags,
        "suggested_clips": suggested_clips,
        "summary": summary,
        "timing": timing,
        "subtitle_alignment": subtitle_alignment,
        "match_threshold": threshold,
        "script_lines": [
            {
                "index": item["index"],
                "text": item["text"],
                "start_sec": item["start_sec"],
                "end_sec": item["end_sec"],
                "segment_id": item["segment_id"],
            }
            for item in script_items
        ],
        "transcript": transcript_items,
        "whisper": whisper_info,
        "note": (
            "Dialogue check only flags suspicions with suggested clip times; "
            "it never auto-rejects and does not judge pronunciation."
        ),
    }
    if body.record:
        version = next_artifact_version(db, episode_id, ("dialogue_check",))
        record = dict(document)
        record.pop("artifact", None)
        record["version"] = version
        text = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
        path = (
            output_root(settings.data_root, series_id, episode_id)
            / "dialogue"
            / f"{safe_segment(episode_id)}_dialogue_check_v{version}.json"
        ).resolve()
        atomic_write_text(path, text)
        artifact = insert_artifact(
            db,
            episode_id=episode_id,
            series_id=series_id,
            kind="dialogue_check",
            version=version,
            cut_id=document["cut_id"],
            cut_version=document["cut_version"],
            path=str(path),
            sha256=sha256_text(text),
            size_bytes=len(text.encode("utf8")),
            metadata={
                "flags": flags,
                "summary": summary,
                "timing": timing,
                "subtitle_alignment": subtitle_alignment,
                "passed": document["passed"],
                "verdict": document["verdict"],
                "auto_reject": False,
                "match_threshold": threshold,
                "cut_id": document["cut_id"],
                "cut_version": document["cut_version"],
                "whisper": whisper_info,
            },
            created_by=getattr(user, "agent", None),
        )
        append_stage_event(
            db,
            episode_id,
            series_id,
            "dialogue_checked",
            {
                "cut_id": document["cut_id"],
                "cut_version": document["cut_version"],
                "dialogue_check_version": version,
                "flags": len(flags),
                "verdict": document["verdict"],
                "by": getattr(user, "agent", None),
            },
        )
        document["version"] = version
        document["artifact"] = {
            "artifact_id": artifact["id"],
            "url": artifact_url(episode_id, artifact["id"]),
            "path": str(path),
            "sha256": artifact["sha256"],
            "size_bytes": artifact["size_bytes"],
            "version": version,
        }
    else:
        document["version"] = None
        document["artifact"] = None
    return document


def _subtitle_alignment(
    db, cut_row, script_items: list[dict[str, Any]], *, tolerance: float = 0.75
) -> dict[str, Any]:
    """Compare the latest SRT cues for this cut with the script timings."""

    if cut_row is None:
        return {"available": False, "reason": "no_cut"}
    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    episode_id = cut_row["episode_id"]
    rows = list_artifact_rows(db, episode_id, kinds=("srt",))
    selected = None
    for row in rows:
        item = artifact_row_to_dict(row)
        meta = item.get("metadata") or {}
        if meta.get("cut_id") != cut_id or int(meta.get("cut_version") or 0) != cut_version:
            continue
        if item.get("path") and Path(item["path"]).is_file():
            selected = item
            break
    if selected is None:
        return {"available": False, "reason": "no_subtitles_for_cut"}
    try:
        cues = parse_srt(Path(selected["path"]).read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        return {"available": False, "reason": f"unreadable_subtitles: {exc}"}
    cue_norms = [normalize_text(cue["text"]) for cue in cues]
    max_delta = 0.0
    compared = 0
    text_matched = 0
    for script_item, cue, cue_norm in zip(script_items, cues, cue_norms, strict=False):
        delta = abs(float(cue["start_sec"]) - float(script_item["start_sec"]))
        max_delta = max(max_delta, delta)
        compared += 1
        if cue_norm == script_item["norm"]:
            text_matched += 1
    return {
        "available": True,
        "artifact_id": selected["id"],
        "version": selected["version"],
        "sha256": selected.get("sha256"),
        "path": selected["path"],
        "cues": len(cues),
        "script_lines": len(script_items),
        "compared": compared,
        "text_matched": text_matched,
        "tolerance_sec": tolerance,
        "max_start_delta_sec": round(max_delta, 3),
        "consistent": (
            compared == len(cues) == len(script_items)
            and text_matched == compared
            and max_delta <= tolerance
        ),
    }


def _overlap(script_item: Mapping[str, Any], transcript_item: Mapping[str, Any]) -> float:
    start = max(float(script_item["start_sec"]), float(transcript_item["start_sec"]))
    end = min(float(script_item["end_sec"]), float(transcript_item["end_sec"]))
    return max(0.0, end - start)
