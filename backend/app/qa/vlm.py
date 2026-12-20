"""Optional VLM shadow review hook (rubric scoring; never a hard gate).

Without an API key (``TELA_QA_VLM_API_KEY`` or ``OPENAI_API_KEY``) the review
is skipped with an explicit note.  All network access is standard-library
``urllib`` against an OpenAI-compatible chat-completions endpoint and only
happens when ``--vlm-review`` is requested and a key is present.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from . import config, ffmpeg
from .models import CheckResult, ExpectedSpec, QAStatus, Thresholds, make_check

_RUBRIC_IDS = tuple(item[0] for item in config.VLM_RUBRIC)


@dataclass
class VlmOutcome:
    requested: bool = False
    status: str = "not_requested"  # not_requested | skipped | ok | partial | error
    reason: str | None = None
    model: str | None = None
    base_url: str | None = None
    rubric: list[dict[str, str]] = field(
        default_factory=lambda: [{"id": item_id, "description": text} for item_id, text in config.VLM_RUBRIC]
    )
    segments: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "status": self.status,
            "reason": self.reason,
            "model": self.model,
            "base_url": self.base_url,
            "rubric": list(self.rubric),
            "segments": list(self.segments),
            "summary": dict(self.summary),
        }


def normalize_outcome(raw: Any) -> VlmOutcome:
    if isinstance(raw, VlmOutcome):
        return raw
    if isinstance(raw, dict):
        outcome = VlmOutcome(
            requested=bool(raw.get("requested", True)),
            status=str(raw.get("status") or ("ok" if raw.get("segments") else "error")),
            reason=raw.get("reason"),
            model=raw.get("model"),
            base_url=raw.get("base_url"),
            segments=list(raw.get("segments") or []),
            summary=dict(raw.get("summary") or {}),
        )
        if raw.get("rubric"):
            outcome.rubric = list(raw["rubric"])
        return outcome
    to_dict = getattr(raw, "to_dict", None)
    if callable(to_dict):
        return normalize_outcome(to_dict())
    raise ValueError(f"unsupported VLM outcome type: {type(raw).__name__}")


def _summarize_segments(segments: list[dict[str, Any]]) -> dict[str, Any]:
    all_scores: list[float] = []
    per_item: dict[str, list[float]] = {item_id: [] for item_id in _RUBRIC_IDS}
    segment_means: list[float] = []
    for segment in segments:
        scores = segment.get("scores") or {}
        values: list[float] = []
        for item_id in _RUBRIC_IDS:
            value = scores.get(item_id)
            if isinstance(value, (int, float)):
                values.append(float(value))
                per_item[item_id].append(float(value))
        if values:
            segment["score"] = round(sum(values) / len(values), 4)
            segment_means.append(segment["score"])
            all_scores.extend(values)
    return {
        "scored_segments": len(segment_means),
        "mean_score": round(sum(segment_means) / len(segment_means), 4) if segment_means else None,
        "min_score": round(min(all_scores), 4) if all_scores else None,
        "per_item_means": {
            item_id: (round(sum(values) / len(values), 4) if values else None)
            for item_id, values in per_item.items()
        },
    }


def _sanitize_error(text: str) -> str:
    cleaned = str(text)[:500]
    for marker in ("Bearer ", "sk-"):
        if marker in cleaned:
            cleaned = cleaned.replace(marker + cleaned.split(marker, 1)[1], marker + "[redacted]")
    return cleaned


def build_review_segments(
    spec: ExpectedSpec,
    detected_cuts: list[dict[str, Any]],
    duration: float | None,
    *,
    count: int = config.VLM_SEGMENT_COUNT,
) -> list[dict[str, Any]]:
    shots = spec.sorted_shots()
    if shots:
        chosen = shots
        if len(chosen) > count:
            step = len(chosen) / count
            chosen = [chosen[int(index * step)] for index in range(count)]
        return [
            {
                "index": index,
                "start_sec": round(float(shot.start_sec), 4),
                "end_sec": round(float(shot.end_sec), 4),
            }
            for index, shot in enumerate(chosen)
        ]
    if not duration or duration <= 0 or count <= 0:
        return []
    step = duration / count
    return [
        {"index": index, "start_sec": round(index * step, 4), "end_sec": round((index + 1) * step, 4)}
        for index in range(count)
    ]


class OpenAICompatibleVlmReviewer:
    """Minimal OpenAI-compatible vision reviewer (stdlib urllib only)."""

    def __init__(self, *, api_key: str | None = None, model: str | None = None, base_url: str | None = None):
        resolved_key = api_key
        if resolved_key is None:
            for env_name in config.VLM_ENV_API_KEYS:
                value = os.environ.get(env_name)
                if value:
                    resolved_key = value
                    break
        self.api_key = resolved_key
        self.model = model or os.environ.get(config.VLM_ENV_MODEL) or config.VLM_DEFAULT_MODEL
        self.base_url = (base_url or os.environ.get(config.VLM_ENV_BASE_URL) or config.VLM_DEFAULT_BASE_URL).rstrip("/")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _request_json(self, frames: list[bytes], segment: dict[str, Any], rubric_text: str) -> tuple[dict[str, Any] | None, str | None]:
        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"Segment {segment.get('index', 0)}: "
                    f"{float(segment.get('start_sec', 0.0)):.3f}s - {float(segment.get('end_sec', 0.0)):.3f}s.\n"
                    f"Rubric:\n{rubric_text}\nReturn the JSON object now."
                ),
            }
        ]
        for frame in frames:
            encoded = base64.b64encode(frame).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}})
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 500,
            "messages": [
                {"role": "system", "content": config.VLM_SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
        }
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=config.VLM_TIMEOUT_SEC) as response:
                body = response.read().decode("utf8", "replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf8", "replace")[:300]
            except Exception:
                detail = ""
            return None, _sanitize_error(f"HTTP {exc.code}: {detail or exc.reason}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, _sanitize_error(f"request failed: {exc}")
        try:
            parsed = json.loads(body)
            content_text = parsed["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            return None, _sanitize_error(f"malformed provider response: {exc}")
        if isinstance(content_text, list):
            content_text = "".join(
                str(part.get("text", "")) for part in content_text if isinstance(part, dict)
            )
        text = str(content_text or "").strip()
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None, "model response did not contain a JSON object"
        try:
            result = json.loads(text[start : end + 1])
        except ValueError as exc:
            return None, f"invalid JSON from model: {exc}"
        if not isinstance(result, dict):
            return None, "model JSON was not an object"
        return result, None

    def review(
        self, video_path: str, segments: list[dict[str, Any]], tooling: ffmpeg.Tooling
    ) -> VlmOutcome:
        outcome = VlmOutcome(requested=True, model=self.model, base_url=self.base_url)
        if not self.available:
            outcome.status = "skipped"
            outcome.reason = "no API key found (set TELA_QA_VLM_API_KEY or OPENAI_API_KEY)"
            return outcome
        if not tooling.ffmpeg_available:
            outcome.status = "skipped"
            outcome.reason = "ffmpeg unavailable for frame extraction"
            return outcome
        if not segments:
            outcome.status = "error"
            outcome.reason = "no segments to review"
            return outcome
        rubric_text = "\n".join(f"- {item_id}: {text}" for item_id, text in config.VLM_RUBRIC)
        segment_results: list[dict[str, Any]] = []
        for segment in segments:
            start = float(segment.get("start_sec", 0.0))
            end = float(segment.get("end_sec", 0.0))
            entry: dict[str, Any] = {
                "index": int(segment.get("index", len(segment_results))),
                "start_sec": start,
                "end_sec": end,
                "scores": {},
                "score": None,
                "notes": None,
                "error": None,
            }
            if end <= start:
                entry["error"] = "empty segment"
                segment_results.append(entry)
                continue
            frames: list[bytes] = []
            for frame_index in range(config.VLM_FRAMES_PER_SEGMENT):
                ratio = (frame_index + 0.5) / config.VLM_FRAMES_PER_SEGMENT
                timestamp = start + (end - start) * ratio
                jpeg = ffmpeg.extract_jpeg(tooling, video_path, timestamp, width=config.THUMBNAIL_WIDTH)
                if jpeg:
                    frames.append(jpeg)
            if not frames:
                entry["error"] = "could not extract frames"
                segment_results.append(entry)
                continue
            result, error = self._request_json(frames, segment, rubric_text)
            if error or result is None:
                entry["error"] = error or "no response"
                segment_results.append(entry)
                continue
            raw_scores = result.get("scores") if isinstance(result.get("scores"), dict) else {}
            scores: dict[str, float] = {}
            for item_id in _RUBRIC_IDS:
                raw_value = raw_scores.get(item_id)
                if isinstance(raw_value, bool):
                    continue
                if isinstance(raw_value, (int, float)):
                    scores[item_id] = float(max(1.0, min(5.0, float(raw_value))))
            if not scores:
                entry["error"] = "response contained no valid rubric scores"
                segment_results.append(entry)
                continue
            entry["scores"] = scores
            entry["notes"] = str(result.get("notes") or "")[:500]
            segment_results.append(entry)
        outcome.segments = segment_results
        outcome.summary = _summarize_segments(segment_results)
        failed = [entry for entry in segment_results if entry.get("error")]
        scored = [entry for entry in segment_results if entry.get("score") is not None]
        if not scored:
            outcome.status = "error"
            outcome.reason = failed[0]["error"] if failed else "no segment could be scored"
        elif failed:
            outcome.status = "partial"
            outcome.reason = f"{len(failed)} of {len(segment_results)} segment(s) failed"
        else:
            outcome.status = "ok"
        return outcome


def reconcile_vlm(
    video_path: str,
    segments: list[dict[str, Any]],
    tooling: ffmpeg.Tooling,
    thresholds: Thresholds,
    *,
    requested: bool = False,
    reviewer: Any = None,
) -> tuple[CheckResult | None, dict[str, Any]]:
    if not requested:
        outcome = VlmOutcome(requested=False, status="not_requested", reason="--vlm-review not requested")
        return None, outcome.to_dict()
    reviewer = reviewer if reviewer is not None else OpenAICompatibleVlmReviewer()
    try:
        method = getattr(reviewer, "review", None)
        if callable(method):
            raw = method(video_path, segments, tooling)
        elif callable(reviewer):
            raw = reviewer(video_path, segments, tooling)
        else:
            raise TypeError("VLM reviewer has no review() method")
        outcome = normalize_outcome(raw)
        outcome.requested = True
    except Exception as exc:  # optional hook must never crash QA
        outcome = VlmOutcome(
            requested=True,
            status="error",
            reason=f"VLM review failed: {type(exc).__name__}: {_sanitize_error(str(exc))}",
        )
    if outcome.status in ("ok", "partial") and not outcome.summary:
        outcome.summary = _summarize_segments(outcome.segments)

    if outcome.status == "skipped":
        check = make_check(
            "vlm_review",
            config.LAYER_REVIEW,
            "VLM shadow review",
            QAStatus.SKIP,
            expected={"rubric": list(_RUBRIC_IDS)},
            actual={"status": outcome.status},
            message=outcome.reason or "VLM review skipped",
            details={"optional": True, "model": outcome.model},
        )
    elif outcome.status == "error":
        check = make_check(
            "vlm_review",
            config.LAYER_REVIEW,
            "VLM shadow review",
            QAStatus.WARN,
            expected={"rubric": list(_RUBRIC_IDS)},
            actual={"status": outcome.status},
            message=outcome.reason or "VLM review failed",
            details={"optional": True, "model": outcome.model},
        )
    else:
        mean_score = outcome.summary.get("mean_score")
        threshold = thresholds.vlm_min_score
        if outcome.status == "partial":
            status = QAStatus.WARN
            message = outcome.reason or "VLM review partially completed"
        elif mean_score is None:
            status = QAStatus.WARN
            message = "VLM review returned no scores"
        elif float(mean_score) < threshold:
            status = QAStatus.WARN
            message = f"VLM shadow mean rubric score {float(mean_score):.2f} below {threshold:.2f}"
        else:
            status = QAStatus.PASS
            message = f"VLM shadow mean rubric score {float(mean_score):.2f} (threshold {threshold:.2f})"
        check = make_check(
            "vlm_review",
            config.LAYER_REVIEW,
            "VLM shadow review",
            status,
            expected={"min_mean_score": threshold, "rubric": list(_RUBRIC_IDS)},
            actual={"mean_score": mean_score, "min_score": outcome.summary.get("min_score")},
            tolerance={"min_mean_score": threshold},
            message=message,
            details={
                "optional": True,
                "shadow_only": True,
                "model": outcome.model,
                "summary": outcome.summary,
            },
        )
    return check, outcome.to_dict()
