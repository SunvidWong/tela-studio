"""Configuration-level diagnosis for repeated render/QA failures.

Master rule (2026-12-24): when the same shot/segment fails two consecutive
attempts (even after changing the seed), stop blind retrying and point at the
*configuration* instead: LoRA, acceleration/sampling preset, frame count,
resolution, first frame, audio and prompt lint.

This module is pure and side-effect free.  It accepts whatever the caller has
available -- a QA report, the render sidecar, preset text/values, the render
request and prompt metadata -- and returns a structured, JSON-safe diagnosis::

    {
      "schema": "tela.qa.config_diagnosis/1",
      "config_suspicion": [
        {"code": "...", "severity": "error|warning|info", "area": "...",
         "message": "...", "evidence": {...}, "suggested_fix": "..."}
      ],
      "stop_retrying": true,
      "next_step": "check_lora",
      ...
    }

The retry policy deliberately does not treat *ratio* style soft metrics (a
check id containing ``ratio`` or ``details.metric_kind == "ratio"``) as hard
failures -- per the earlier agreement they must not by themselves trigger the
"two failures -> stop retrying" gate.
"""

from __future__ import annotations

import base64
import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .retry import outcome_signature

__all__ = [
    "ACCELERATION_LORA_PATTERNS",
    "DEFAULT_BANNED_TERMS",
    "DEFAULT_REQUIRED_PROMPT_FIELDS",
    "DEFAULT_STOP_AFTER_FAILURES",
    "DEFAULT_TRIGGER_TOKEN",
    "DIAGNOSIS_SCHEMA",
    "PROMPT_REQUIRED_FIELDS",
    "diagnose_attempts",
    "diagnose_attempts_only",
    "diagnose_config",
    "is_legal_frame_count",
    "load_preset",
    "normalize_lora_entries",
    "parse_preset_text",
    "snap_frame_count",
]

DIAGNOSIS_SCHEMA = "tela.qa.config_diagnosis/1"

#: Stop retrying after this many consecutive non-green attempts.
DEFAULT_STOP_AFTER_FAILURES = 2

DEFAULT_TRIGGER_TOKEN = "3dsrx"

FRAME_STEP = 17
FRAME_OFFSET = 5
MIN_FRAMES = FRAME_OFFSET
DIMENSION_MULTIPLE = 32
TARGET_FPS = 24.0

#: The three H3 prompt fields that must be present (mirrors Q0's defaults).
DEFAULT_REQUIRED_PROMPT_FIELDS: tuple[str, ...] = (
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
)
PROMPT_REQUIRED_FIELDS = DEFAULT_REQUIRED_PROMPT_FIELDS

#: Ollie / daily-english prompt lint keep-out words (also used as a sane
#: default for the prompt lint check when no per-series list is supplied).
DEFAULT_BANNED_TERMS: tuple[str, ...] = (
    "duck",
    "ducks",
    "duckling",
    "ducklings",
    "bird",
    "birds",
    "eyelashes",
    "eyelash",
    "felt",
    "stitch",
    "stitches",
    "seam",
    "seams",
    "wool",
)

#: Sampler whitelists from docs/TELA_RULES_CAPS_PARAMS.md (spectral / LiteCa).
SPECTRAL_SAMPLERS = frozenset({"lcm", "euler", "piflow", "res_multistep", "dpmpp_2m"})
LITECA_SAMPLERS = frozenset({"euler", "dpmpp_2m", "res_multistep", "piflow"})
SPEED_MIN_STEPS = 10
SUPPORTED_SCHEDULERS = frozenset({"", "native", "default", "tela", "auto"})

ACCELERATION_LORA_PATTERNS = (
    "dmad",
    "accel",
    "speed",
    "lcm",
    "lightning",
    "turbo",
    "distill",
    "faststep",
    "4step",
    "4-step",
)

KNOWN_CHARACTERS = ("ollie", "pinch", "stella")

AUDIBLE_CUE_RE = re.compile(
    r"(ambien\w*|sound|music|room tone|wave|wind|bird|footstep|breath|rustl\w*|click|clink|hum|tick"
    r"|voice|dialog\w*|foley|giggle|thud|creak|hiss|patter|splash|sizzl\w*|sing|chime|bell|ring)",
    re.IGNORECASE,
)

_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
_AREA_ORDER = {
    "lora": 0,
    "checkpoint": 1,
    "sampling": 2,
    "acceleration": 3,
    "geometry": 4,
    "audio": 5,
    "first_frame": 6,
    "reference": 7,
    "prompt": 8,
    "config": 9,
}
_AREA_NEXT_STEP = {
    "lora": "check_lora",
    "checkpoint": "check_lora",
    "sampling": "fix_sampling_or_change_preset",
    "acceleration": "fix_sampling_or_change_preset",
    "geometry": "fix_frames_resolution_fps",
    "first_frame": "check_first_frame",
    "reference": "check_first_frame",
    "audio": "fix_audio_or_prompt",
    "prompt": "fix_prompt",
    "config": "review_config",
}
_NEXT_STEP_LABELS = {
    "none": "配置未见明显问题，无需处理。",
    "retry_once_then_diagnose": "已失败 1 次：可换 seed 再试 1 次；若第 2 次仍不过，按下面的配置疑点先改配置而不是继续盲试。",
    "ignore_ratio_soft_metric": "最新一次只有 ratio 类非硬指标未过（按约定不算硬失败），先不要停止重试或改配置。",
    "ignore_warn_only_soft_metric": "最新一次只有 WARN（没有 FAIL）：按约定 WARN 不算硬失败、不触发停止重试；继续换 seed/后续尝试或按提示修软指标。",
    "check_lora": "检查 LoRA：文件是否存在并被加载、preset 与请求是否一致、触发词/权重/与 checkpoint 家族是否匹配。",
    "fix_sampling_or_change_preset": "检查加速/采样配置：preset 的 steps/sampler/shift/cfg/spark/spectral 是否真正生效，必要时换 preset（如正确的 8-step/DMAD LoRA+renoise 配方）。",
    "fix_frames_resolution_fps": "修正帧数/分辨率/fps 到 tela 合法值：17k+5 帧（如 294）、宽高 32 倍数、24 fps。",
    "check_first_frame": "检查首帧/参考图：是否缺图、是否 data URI、是否旧图（sha 不一致）、人设/角色是否与提示词一致。",
    "fix_audio_or_prompt": "检查音频与提示词：audio 是否启用、LUFS 是否近静音、overall_soundscape/non_diegetic_music/<d>/可闻声源是否写清，并核对采样步数与 preset。",
    "fix_prompt": "按提示词 lint 修正：字段齐全、触发词/稳定句/禁词/镜头数与 <d> 台词格式。",
    "review_config": "按 config_suspicion 逐项核对 render 配置后再重试。",
}


# ---------------------------------------------------------------------------
# small coercions
# ---------------------------------------------------------------------------


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _parse_switch(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("on", "true", "1", "yes", "enabled", "enable"):
            return True
        if text in ("off", "false", "0", "no", "disabled", "disable", "none"):
            return False
    return None


def _first_present(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _looks_like_windows_path(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", value)) or value.startswith("\\\\")


def _parse_size(value: Any) -> tuple[int, int] | None:
    if isinstance(value, Mapping):
        width = _as_int(value.get("width"))
        height = _as_int(value.get("height"))
        if width and height:
            return width, height
        return _parse_size(value.get("size"))
    if isinstance(value, str):
        match = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", value)
        if match:
            return int(match.group(1)), int(match.group(2))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        width = _as_int(value[0])
        height = _as_int(value[1])
        if width and height:
            return width, height
    return None


# ---------------------------------------------------------------------------
# frame legality
# ---------------------------------------------------------------------------


def is_legal_frame_count(frames: Any) -> bool:
    """True when ``frames`` is a legal tela/external-H3 ``17k + 5`` count."""

    number = _as_int(frames)
    if number is None or number < MIN_FRAMES:
        return False
    return (number - FRAME_OFFSET) % FRAME_STEP == 0


def snap_frame_count(frames: Any) -> int | None:
    """Nearest legal count (ceil, matching tela's observed snapping up)."""

    number = _as_int(frames)
    if number is None:
        return None
    if number <= MIN_FRAMES:
        return MIN_FRAMES if number > 0 else None
    steps = math.ceil((number - FRAME_OFFSET) / FRAME_STEP)
    return FRAME_OFFSET + steps * FRAME_STEP


def _nearest_legal_frames(frames: int) -> tuple[int, int]:
    lower_steps = math.floor((frames - FRAME_OFFSET) / FRAME_STEP)
    upper_steps = math.ceil((frames - FRAME_OFFSET) / FRAME_STEP)
    lower = max(MIN_FRAMES, FRAME_OFFSET + lower_steps * FRAME_STEP)
    upper = FRAME_OFFSET + upper_steps * FRAME_STEP
    return lower, max(lower, upper)


# ---------------------------------------------------------------------------
# preset / LoRA parsing
# ---------------------------------------------------------------------------

_LORA_MODE_VALUES = frozenset({"fold", "branch", "ref"})


def normalize_lora_entries(value: Any) -> list[dict[str, Any]] | None:
    """Normalise LoRA specs to ``[{name, weight, mode}]``.

    ``None`` means "unknown" (no attribution available); an empty list means
    "explicitly no LoRA" (``lora=none``).  Accepts preset strings
    (``name.safetensors:1`` / comma separated), tela rule strings, dicts and
    ``{name, weight}`` lists.
    """

    if value is None:
        return None
    if isinstance(value, Mapping):
        items: list[Any] = [value]
    elif isinstance(value, str):
        text = value.strip()
        if text.lower() in ("", "none", "off", "false", "no"):
            return []
        items = [part.strip() for part in text.split(",") if part.strip()]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        items = list(value)
    else:
        return []

    entries: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            raw_name = _first_present(item.get("name"), item.get("file"), item.get("path"))
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            weight = _as_float(_first_present(item.get("weight"), item.get("strength"), 1.0))
            entries.append(
                {
                    "name": raw_name.strip(),
                    "weight": 1.0 if weight is None else weight,
                    "mode": item.get("mode"),
                }
            )
            continue
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        name = text
        weight = 1.0
        mode: str | None = None
        parts = text.rsplit(":", 2)
        if (
            len(parts) == 3
            and parts[2].strip().lower() in _LORA_MODE_VALUES
            and _as_float(parts[1]) is not None
        ):
            name, weight, mode = parts[0], float(_as_float(parts[1]) or 1.0), parts[2].strip().lower()
        else:
            left, sep, right = text.rpartition(":")
            if sep and _as_float(right) is not None and not (len(left) == 1 and left.isalpha()):
                name, weight = left, float(_as_float(right) or 0.0)
        entries.append({"name": name.strip(), "weight": weight, "mode": mode})
    return entries


def _normalize_preset_values(raw: Mapping[str, Any], *, name: str | None = None) -> dict[str, Any]:
    values: dict[str, Any] = {str(key).strip().lower(): value for key, value in raw.items()}
    out: dict[str, Any] = {"name": name, "raw": values}
    if values.get("checkpoint"):
        out["checkpoint"] = str(values["checkpoint"]).strip()
    if "lora" in values:
        out["lora"] = normalize_lora_entries(values["lora"])
    if "knots" in values:
        knots_raw = values["knots"]
        if isinstance(knots_raw, str):
            knots = [_as_float(part) for part in knots_raw.split(",") if part.strip()]
        elif isinstance(knots_raw, Sequence) and not isinstance(knots_raw, (str, bytes)):
            knots = [_as_float(part) for part in knots_raw]
        else:
            knots = []
        parsed_knots = [float(item) for item in knots if item is not None]
        if parsed_knots:
            out["knots"] = parsed_knots
            if "steps" not in values and len(parsed_knots) >= 2:
                out["steps"] = len(parsed_knots) - 1
    if "steps" in values:
        steps = _as_int(values["steps"])
        if steps is not None:
            out["steps"] = steps
    if values.get("sampler"):
        out["sampler"] = str(values["sampler"]).strip()
    if values.get("scheduler"):
        out["scheduler"] = str(values["scheduler"]).strip()
    if values.get("shift") is not None or values.get("sigma_shift") is not None:
        out["shift"] = str(_first_present(values.get("shift"), values.get("sigma_shift"))).strip()
    for key in ("cfg", "renoise", "denoise"):
        if key in values:
            number = _as_float(values[key])
            if number is not None:
                out[key] = number
    if "renoise" not in out and "denoise" in out:
        out["renoise"] = out["denoise"]
    for key in ("spark", "spectral", "step_cache", "liteca"):
        if key in values:
            switch = _parse_switch(values[key])
            out[key] = switch if switch is not None else str(values[key]).strip()
    if values.get("acceleration") or values.get("accel"):
        out["acceleration"] = str(_first_present(values.get("acceleration"), values.get("accel"))).strip()
    return out


def parse_preset_text(text: str, *, name: str | None = None) -> dict[str, Any]:
    """Parse a tela ``key=value`` preset file."""

    raw: dict[str, Any] = {}
    for line in str(text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if "#" in stripped:
            stripped = stripped.split("#", 1)[0].strip()
        if not stripped or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if key:
            raw[key] = value
    return _normalize_preset_values(raw, name=name)


def load_preset(value: Any) -> dict[str, Any]:
    """Accept a preset path, preset text, name or already-parsed mapping."""

    if value is None:
        return {}
    if isinstance(value, Mapping):
        nested = value.get("values")
        if isinstance(nested, Mapping):
            return _normalize_preset_values(nested, name=value.get("name"))
        normalized = _normalize_preset_values(value, name=value.get("name"))
        return normalized
    if not isinstance(value, str):
        return {}
    text = value
    name: str | None = None
    path_like = False
    try:
        path = Path(value).expanduser()
        path_like = path.is_file()
        if path_like:
            text = path.read_text(encoding="utf8")
            name = path.name
    except OSError:
        path_like = False
    if not path_like:
        stripped = value.strip()
        if "=" in stripped or "\n" in stripped:
            return parse_preset_text(stripped)
        name = Path(stripped.replace("\\", "/")).name or stripped
        return {"name": name, "raw": {}, "source": "name_only"}
    return parse_preset_text(text, name=name)


# ---------------------------------------------------------------------------
# QA helpers
# ---------------------------------------------------------------------------


def _normalize_check(item: Mapping[str, Any]) -> dict[str, Any]:
    status = str(item.get("status") or "").strip().lower()
    details = item.get("details")
    if isinstance(details, str):
        try:
            parsed = json.loads(details)
        except (TypeError, ValueError):
            parsed = {}
        details = parsed if isinstance(parsed, Mapping) else {}
    hard_fail = item.get("hard_fail", True)
    if isinstance(hard_fail, str):
        hard_fail = hard_fail.strip().lower() in ("1", "true", "yes")
    return {
        "id": str(_first_present(item.get("id"), item.get("check_id"), "unknown")),
        "layer": str(item.get("layer") or ""),
        "status": status,
        "hard_fail": bool(hard_fail) if status == "fail" else False,
        "message": str(item.get("message") or ""),
        "details": dict(details or {}) if isinstance(details, Mapping) else {},
        "expected": item.get("expected"),
        "actual": item.get("actual"),
    }


def _extract_checks(obj: Any) -> list[dict[str, Any]]:
    if obj is None:
        return []
    if isinstance(obj, Mapping):
        if isinstance(obj.get("checks"), (list, tuple)):
            return [
                _normalize_check(item)
                for item in obj["checks"]
                if isinstance(item, Mapping)
            ]
        layers = obj.get("layers")
        if isinstance(layers, Mapping):
            checks: list[dict[str, Any]] = []
            for layer in layers.values():
                if isinstance(layer, Mapping) and isinstance(layer.get("checks"), (list, tuple)):
                    checks.extend(
                        _normalize_check(item)
                        for item in layer["checks"]
                        if isinstance(item, Mapping)
                    )
            if checks:
                return checks
        nonpass = obj.get("nonpass")
        if isinstance(nonpass, (list, tuple)):
            return [
                _normalize_check(item)
                for item in nonpass
                if isinstance(item, Mapping)
            ]
        return []
    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes, bytearray)):
        return [_normalize_check(item) for item in obj if isinstance(item, Mapping)]
    return []


def _is_ratio_metric(check: Mapping[str, Any]) -> bool:
    """Ratio-style soft metrics never count as hard failures by agreement."""

    check_id = str(check.get("id") or "").lower()
    if "ratio" in check_id:
        return True
    details = check.get("details")
    if isinstance(details, Mapping) and str(details.get("metric_kind") or "").lower() == "ratio":
        return True
    return False


def _is_hard_failure(check: Mapping[str, Any]) -> bool:
    if str(check.get("status")) != "fail":
        return False
    if _is_ratio_metric(check):
        return False
    return bool(check.get("hard_fail", True))


def _qa_summary(checks: list[dict[str, Any]]) -> dict[str, Any]:
    nonpass = [check for check in checks if check.get("status") in ("fail", "warn")]
    hard = [check for check in checks if _is_hard_failure(check)]
    ratio_soft = [check for check in nonpass if _is_ratio_metric(check)]
    # Only FAIL (excluding ratio-style soft metrics) counts as a failed attempt.
    # WARN-only results stay "not green" for reporting, but they never trigger
    # the two-failures stop gate (the runner may still find a 0 FAIL 0 WARN seed).
    fail_non_ratio = [
        check
        for check in nonpass
        if check.get("status") == "fail" and not _is_ratio_metric(check)
    ]
    warn_non_ratio = [
        check
        for check in nonpass
        if check.get("status") == "warn" and not _is_ratio_metric(check)
    ]
    failure = bool(fail_non_ratio)
    ratio_only = bool(nonpass) and not failure and not warn_non_ratio
    warn_only = bool(nonpass) and not failure and bool(warn_non_ratio)
    return {
        "green": not nonpass,
        "nonpass": nonpass,
        "hard_failures": [f"{c.get('layer')}/{c.get('id')}" for c in hard],
        "ratio_soft": [f"{c.get('layer')}/{c.get('id')}" for c in ratio_soft],
        "warn_nonpass": [f"{c.get('layer')}/{c.get('id')}" for c in warn_non_ratio],
        "failure": failure,
        "ratio_only": ratio_only,
        "warn_only": warn_only,
        "fail_ids": sorted({str(check.get("id")) for check in fail_non_ratio}),
        "trigger_ids": sorted(
            {
                str(check.get("id"))
                for check in nonpass
                if not _is_ratio_metric(check)
            }
        ),
        "soft_trigger_ids": sorted({str(check.get("id")) for check in ratio_soft}),
    }


def _extract_measurements(qa_report: Any, checks: list[dict[str, Any]]) -> dict[str, Any]:
    report = _mapping(qa_report)
    measurements = _mapping(report.get("measurements"))
    loudness = _mapping(measurements.get("loudness")) or _mapping(report.get("loudness"))
    silence_segments = measurements.get("silence_segments")
    if not isinstance(silence_segments, (list, tuple)):
        silence_segments = report.get("silence")
    if not isinstance(silence_segments, (list, tuple)):
        silence_segments = []
    integrated = _as_float(loudness.get("integrated_lufs"))
    true_peak = _as_float(loudness.get("true_peak_db"))
    silence_total = _as_float(report.get("silence_total_s"))
    threshold = _mapping(report.get("thresholds"))
    target_lufs = _as_float(threshold.get("loudness_target_lufs"))
    for check in checks:
        expected = _mapping(check.get("expected"))
        actual = _mapping(check.get("actual"))
        if check.get("id") == "loudness_lufs":
            if integrated is None:
                integrated = _as_float(actual.get("integrated_lufs"))
            if target_lufs is None:
                target_lufs = _as_float(expected.get("target_lufs"))
        elif check.get("id") == "true_peak":
            if true_peak is None:
                true_peak = _as_float(actual.get("true_peak_db"))
        elif check.get("id") == "silence":
            segments = actual.get("segments")
            if not silence_segments and isinstance(segments, (list, tuple)):
                silence_segments = segments
            if silence_total is None:
                silence_total = _as_float(actual.get("total_duration_sec"))
    if silence_total is None and silence_segments:
        total = 0.0
        for segment in silence_segments:
            if isinstance(segment, Mapping):
                total += _as_float(segment.get("duration_sec")) or 0.0
        silence_total = round(total, 3)
    media = _mapping(_mapping(report.get("video")).get("media"))
    video_media = _mapping(media.get("video"))
    audio_media = _mapping(media.get("audio"))
    return {
        "integrated_lufs": integrated,
        "true_peak_db": true_peak,
        "target_lufs": target_lufs,
        "silence_segments": list(silence_segments) if isinstance(silence_segments, (list, tuple)) else [],
        "silence_total_s": silence_total,
        "duration_sec": _as_float(measurements.get("duration_sec"))
        or _as_float(report.get("duration_sec")),
        "frame_count": _as_int(measurements.get("frame_count"))
        or _as_int(report.get("frame_count")),
        "width": _as_int(video_media.get("width")),
        "height": _as_int(video_media.get("height")),
        "fps": _as_float(video_media.get("fps")),
        "has_audio_stream": bool(audio_media) if audio_media else None,
    }


def _status_dict(
    *,
    green: bool,
    failure: bool,
    source: str,
    ratio_only: bool = False,
    warn_only: bool = False,
    hard_failure: bool = False,
    unknown: bool = False,
    nonpass_count: int = 0,
) -> dict[str, Any]:
    return {
        "green": green,
        "failure": failure,
        "ratio_only": ratio_only,
        "warn_only": warn_only,
        "hard_failure": hard_failure,
        "unknown": unknown,
        "nonpass_count": nonpass_count,
        "source": source,
    }


def _attempt_status(entry: Any) -> dict[str, Any]:
    """Classify one attempt as green / FAIL / warn-only / ratio-only / unknown.

    Only a real FAIL (excluding ratio soft metrics) sets ``failure=True``.
    WARN-only attempts remain ``green=False`` but do not count toward the
    stop-after-N-failures gate.  Empty/unrecognised structures are ``unknown``
    and likewise never count as a failure.
    """

    if entry is None:
        return _status_dict(green=False, failure=False, unknown=True, source="missing")
    if isinstance(entry, str):
        text = entry.strip().lower()
        if text == "green":
            return _status_dict(green=True, failure=False, source="green")
        return _status_dict(green=False, failure=True, hard_failure=True, source="digest")
    if not isinstance(entry, Mapping):
        return _status_dict(green=False, failure=False, unknown=True, source="unknown")

    checks = _extract_checks(entry)
    if checks or "checks" in entry or "layers" in entry:
        summary = _qa_summary(checks)
        explicit_green = entry.get("green")
        if explicit_green is True:
            return _status_dict(green=True, failure=False, source="qa_report")
        if explicit_green is False and summary["green"] and (entry.get("error") or entry.get("ok") is False):
            return _status_dict(green=False, failure=True, hard_failure=True, source="qa_report")
        return _status_dict(
            green=summary["green"],
            failure=summary["failure"],
            ratio_only=summary["ratio_only"],
            warn_only=summary["warn_only"],
            hard_failure=bool(summary["hard_failures"]),
            nonpass_count=len(summary["nonpass"]),
            source="qa_report",
        )

    if isinstance(entry.get("nonpass"), (list, tuple)):
        summary = _qa_summary(_extract_checks(entry))
        explicit_green = entry.get("green")
        failure_count = _as_int(entry.get("failure_count"))
        warning_count = _as_int(entry.get("warning_count"))
        if explicit_green is None and failure_count is not None and warning_count is not None:
            explicit_green = failure_count == 0 and warning_count == 0 and entry.get("ok") is not False
        if explicit_green is True:
            return _status_dict(green=True, failure=False, source="runner_attempt")
        if explicit_green is False and summary["green"]:
            if entry.get("ok") is False or entry.get("error"):
                return _status_dict(green=False, failure=True, hard_failure=True, source="runner_attempt")
            if failure_count and failure_count > 0:
                return _status_dict(green=False, failure=True, hard_failure=True, source="runner_attempt")
            if warning_count and warning_count > 0:
                return _status_dict(green=False, failure=False, warn_only=True, source="runner_attempt")
            return _status_dict(green=False, failure=False, unknown=True, source="runner_attempt")
        return _status_dict(
            green=summary["green"],
            failure=summary["failure"],
            ratio_only=summary["ratio_only"],
            warn_only=summary["warn_only"],
            hard_failure=bool(summary["hard_failures"]),
            nonpass_count=len(summary["nonpass"]),
            source="runner_attempt",
        )

    if "tokens" in entry and isinstance(entry.get("tokens"), (list, tuple)):
        tokens = [str(token) for token in entry["tokens"] if token is not None]
        if entry.get("green") is True or not tokens:
            return _status_dict(green=True, failure=False, source="signature")
        fail_tokens = [
            token
            for token in tokens
            if token.lower().startswith("fail:") and "ratio" not in token.lower()
        ]
        ratio_tokens = [token for token in tokens if "ratio" in token.lower()]
        warn_only = not fail_tokens and any(token.lower().startswith("warn:") for token in tokens)
        ratio_only = bool(tokens) and not fail_tokens and not warn_only and len(ratio_tokens) == len(tokens)
        return _status_dict(
            green=False,
            failure=bool(fail_tokens),
            ratio_only=ratio_only,
            warn_only=warn_only,
            hard_failure=bool(fail_tokens),
            nonpass_count=len(tokens),
            source="signature",
        )

    recognizable = any(
        key in entry
        for key in (
            "green",
            "ok",
            "error",
            "failure_count",
            "warning_count",
            "qa_status",
            "digest",
            "status",
        )
    )
    if not recognizable:
        return _status_dict(green=False, failure=False, unknown=True, source="unknown")

    explicit_green = entry.get("green")
    failure_count = _as_int(entry.get("failure_count"))
    warning_count = _as_int(entry.get("warning_count"))
    qa_status = str(entry.get("qa_status") or entry.get("status") or "").strip().lower()
    if explicit_green is None and failure_count is not None and warning_count is not None:
        explicit_green = failure_count == 0 and warning_count == 0 and entry.get("ok") is not False
    if explicit_green is None:
        if entry.get("ok") is False or entry.get("error"):
            explicit_green = False
        elif qa_status == "pass":
            explicit_green = True
        elif qa_status in ("fail", "warn"):
            explicit_green = False
        elif entry.get("digest") == "green":
            explicit_green = True
    if explicit_green is True:
        return _status_dict(green=True, failure=False, source="summary")
    if explicit_green is False:
        if entry.get("ok") is False or entry.get("error"):
            return _status_dict(green=False, failure=True, hard_failure=True, source="summary")
        if failure_count is not None and failure_count > 0:
            return _status_dict(green=False, failure=True, hard_failure=True, source="summary")
        if qa_status == "fail":
            return _status_dict(green=False, failure=True, hard_failure=True, source="summary")
        if (warning_count is not None and warning_count > 0) or qa_status == "warn":
            return _status_dict(green=False, failure=False, warn_only=True, source="summary")
        if entry.get("digest") and str(entry.get("digest")).lower() != "green":
            return _status_dict(green=False, failure=True, hard_failure=True, source="digest")
    return _status_dict(green=False, failure=False, unknown=True, source="unknown")


def diagnose_attempts(
    attempts: Sequence[Any] | None,
    *,
    repeat_threshold: int = DEFAULT_STOP_AFTER_FAILURES,
) -> dict[str, Any]:
    """Evaluate the 2-consecutive-failures retry policy."""

    if repeat_threshold < 2:
        raise ValueError("repeat_threshold must be at least 2")
    entries = list(attempts or [])
    statuses = [_attempt_status(entry) for entry in entries]
    if not statuses:
        return {
            "stop_retrying": False,
            "stop_reason": "no_attempts",
            "consecutive_failures": 0,
            "attempts_evaluated": 0,
            "warn_only": False,
            "ratio_only": False,
            "repeat_threshold": repeat_threshold,
            "attempts": [],
        }
    latest = statuses[-1]
    consecutive = 0
    if not latest.get("green") and latest.get("failure"):
        for status in reversed(statuses):
            if status.get("failure"):
                consecutive += 1
            else:
                break
    if latest.get("green"):
        stop = False
        reason = "green"
    elif latest.get("ratio_only"):
        stop = False
        reason = "ratio_only_soft_metric"
    elif latest.get("warn_only"):
        stop = False
        reason = "warn_only_soft_metric"
    elif latest.get("unknown"):
        stop = False
        reason = "unknown_attempt"
    elif consecutive >= repeat_threshold:
        stop = True
        reason = "consecutive_failures"
    else:
        stop = False
        reason = "retry_once_then_diagnose"
    return {
        "stop_retrying": stop,
        "stop_reason": reason,
        "consecutive_failures": consecutive,
        "attempts_evaluated": len(statuses),
        "warn_only": bool(latest.get("warn_only")),
        "ratio_only": bool(latest.get("ratio_only")),
        "repeat_threshold": repeat_threshold,
        "attempts": statuses,
    }


# ---------------------------------------------------------------------------
# diagnosis context
# ---------------------------------------------------------------------------


def _sampling_from(value: Mapping[str, Any]) -> dict[str, Any]:
    sampling = dict(_mapping(value.get("sampling")))
    for key in (
        "steps",
        "sampler",
        "scheduler",
        "cfg",
        "shift",
        "sigma_shift",
        "spark",
        "spectral",
        "step_cache",
        "liteca",
        "renoise",
        "denoise",
        "prompt_neg",
        "negative_prompt",
        "guidance",
        "slg",
        "size",
        "first_frame",
        "acceleration",
        "knots",
        "window_frames",
        "window_overlap",
        "windowed",
    ):
        if key in value and key not in sampling and value.get(key) is not None:
            sampling[key] = value[key]
    return sampling


def _normalize_sampling(sampling: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "steps" in sampling:
        steps = _as_int(sampling.get("steps"))
        if steps is not None:
            out["steps"] = steps
    knots = sampling.get("knots")
    if knots is not None and "steps" not in out:
        if isinstance(knots, str):
            parts = [part for part in knots.split(",") if part.strip()]
        elif isinstance(knots, Sequence) and not isinstance(knots, (str, bytes)):
            parts = list(knots)
        else:
            parts = []
        if len(parts) >= 2:
            out["steps"] = len(parts) - 1
            out["knots"] = parts
    for key in ("sampler", "scheduler", "shift", "sigma_shift", "acceleration"):
        if sampling.get(key) not in (None, ""):
            out[key] = str(sampling[key]).strip()
    for key in ("cfg", "renoise", "denoise"):
        if key in sampling:
            number = _as_float(sampling[key])
            if number is not None:
                out[key] = number
    if "renoise" not in out and "denoise" in out:
        out["renoise"] = out["denoise"]
    for key in ("spark", "spectral", "step_cache", "liteca", "windowed"):
        if key in sampling:
            switch = _parse_switch(sampling[key])
            out[key] = switch if switch is not None else sampling[key]
    for key in ("prompt_neg", "negative_prompt"):
        if isinstance(sampling.get(key), str) and sampling[key].strip():
            out["negative_prompt"] = sampling[key].strip()
            break
    for key in ("guidance", "slg"):
        if sampling.get(key) not in (None, "", False, "off"):
            out[key] = sampling[key]
    return out


def _resolve_prompt(prompt: Any, sidecar: Mapping[str, Any], request: Mapping[str, Any], extra: Mapping[str, Any]) -> str | None:
    if prompt is not None:
        return str(prompt)
    for source in (extra, request, sidecar):
        value = source.get("prompt")
        if isinstance(value, str) and value != "":
            return value
    return None


def _resolve_first_frame(
    first_frame: Any,
    sidecar: Mapping[str, Any],
    request: Mapping[str, Any],
    sidecar_sampling: Mapping[str, Any],
    request_sampling: Mapping[str, Any],
    extra: Mapping[str, Any],
) -> tuple[Any, dict[str, Any]]:
    candidates = [
        first_frame,
        extra.get("first_frame"),
        request_sampling.get("first_frame"),
        request.get("first_frame"),
        sidecar_sampling.get("first_frame"),
        sidecar.get("first_frame"),
    ]
    data_uri_value: Any = None
    fallback_value: Any = None
    info: dict[str, Any] = {}
    for candidate in candidates:
        if candidate is None:
            continue
        if isinstance(candidate, Mapping):
            info = {**candidate, **info}
            for key in ("data_uri", "uri", "value", "path", "file", "ref"):
                raw = candidate.get(key)
                if raw is None or not isinstance(raw, str) or not raw.strip():
                    continue
                if raw.strip().lower().startswith("data:"):
                    data_uri_value = raw
                elif fallback_value is None:
                    fallback_value = raw
        elif isinstance(candidate, str) and candidate.strip():
            if candidate.strip().lower().startswith("data:"):
                data_uri_value = candidate
            elif fallback_value is None:
                fallback_value = candidate
    extra_info = extra.get("first_frame_info")
    if isinstance(extra_info, Mapping):
        info = {**extra_info, **info}
        for key in ("data_uri", "uri"):
            raw = extra_info.get(key)
            if isinstance(raw, str) and raw.strip().lower().startswith("data:"):
                data_uri_value = raw
    return (data_uri_value if data_uri_value is not None else fallback_value), info


def _first_frame_bytes_from_data_uri(uri: str) -> tuple[bool, int | None]:
    match = re.match(r"^data:image/[A-Za-z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)$", uri.strip())
    if not match:
        return False, None
    payload = re.sub(r"\s+", "", match.group(1))
    try:
        if base64.b64decode(payload, validate=True) is None:
            return False, None
        decoded_len = len(payload) * 3 // 4 - payload[-2:].count("=")
    except Exception:
        # Be tolerant of non-padded payloads; only reject obviously malformed ones.
        if not re.fullmatch(r"[A-Za-z0-9+/=]+", payload):
            return False, None
        decoded_len = len(payload) * 3 // 4
    return True, decoded_len


def _lora_file_found(name: str, dirs: Sequence[str], available: Sequence[str]) -> bool:
    base = Path(name.replace("\\", "/")).name.lower()
    if available:
        if any(str(item).replace("\\", "/").lower().endswith(base) or Path(str(item).replace("\\", "/")).name.lower() == base for item in available):
            return True
    for directory in dirs:
        try:
            candidate = Path(directory).expanduser() / name
            if candidate.is_file():
                return True
            if (candidate.parent / base).is_file():
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------
# main diagnosis
# ---------------------------------------------------------------------------


def diagnose_config(
    qa_report: Any = None,
    *,
    sidecar: Any = None,
    preset: Any = None,
    request: Any = None,
    prompt: str | None = None,
    first_frame: Any = None,
    attempts: Sequence[Any] | None = None,
    repeat_threshold: int = DEFAULT_STOP_AFTER_FAILURES,
    prompt_config: Mapping[str, Any] | None = None,
    expected: Mapping[str, Any] | None = None,
    config_context: Mapping[str, Any] | None = None,
    filesystem_checks: bool | None = None,
) -> dict[str, Any]:
    """Return a structured configuration-level diagnosis.

    ``qa_report`` may be a full QA report dict, a runner attempt summary or a
    list of check dicts.  ``sidecar`` is the render sidecar
    (``tela.render.sidecar/1``), ``preset`` a preset path/text/mapping,
    ``request`` the render request fields (prompt/seed/frames/fps/sampling/
    refs/lora/audio...), and ``attempts`` the ordered attempt history used for
    the two-failures retry policy (newest last).
    """

    if repeat_threshold < 2:
        raise ValueError("repeat_threshold must be at least 2")
    extra = dict(config_context or {})
    if sidecar is None:
        sidecar = extra.get("sidecar")
    if preset is None:
        preset = extra.get("preset")
    if request is None:
        request = extra.get("request") or extra.get("params")
    if prompt is None:
        prompt = extra.get("prompt")
    if first_frame is None:
        first_frame = extra.get("first_frame")
    if prompt_config is None:
        prompt_config = extra.get("prompt_config") or extra.get("prompt_lint")
    if expected is None:
        expected = extra.get("expected") or extra.get("spec")
    if attempts is None:
        attempts = extra.get("attempts")
    if qa_report is None:
        qa_report = extra.get("qa_report")
    if filesystem_checks is None:
        filesystem_checks = bool(extra.get("filesystem_checks"))

    sidecar_map = _mapping(sidecar)
    request_map = _mapping(request)
    expected_map = _mapping(expected)
    prompt_cfg = dict(_mapping(prompt_config))
    preset_info = load_preset(preset)
    if not preset_info and extra.get("preset_values") is not None:
        preset_info = load_preset(extra.get("preset_values"))
    if not preset_info and sidecar_map.get("preset") and isinstance(sidecar_map.get("preset"), Mapping):
        preset_info = load_preset(sidecar_map.get("preset"))

    # If only attempts were supplied, diagnose the newest attempt's QA report.
    attempt_entries: list[Any] = list(attempts) if attempts is not None else []
    effective_report = qa_report
    if effective_report is None and attempt_entries:
        last = attempt_entries[-1]
        if isinstance(last, Mapping) and (_extract_checks(last) or "nonpass" in last):
            effective_report = last
    if qa_report is not None and not attempt_entries:
        attempt_entries = [qa_report]

    checks = _extract_checks(effective_report)
    qa_summary = _qa_summary(checks)
    measurements = _extract_measurements(effective_report, checks)
    qa_green = qa_summary["green"]
    retry_info = diagnose_attempts(attempt_entries, repeat_threshold=repeat_threshold)

    request_sampling_raw = _sampling_from(request_map)
    sidecar_sampling_raw = _sampling_from(sidecar_map)
    observed_sampling_raw = _mapping(sidecar_map.get("observed_sampling"))
    actual_sampling = _normalize_sampling(observed_sampling_raw or sidecar_sampling_raw)
    request_sampling = _normalize_sampling(request_sampling_raw)
    preset_steps = _as_int(preset_info.get("steps"))
    preset_sampling = {
        "steps": preset_steps,
        "sampler": preset_info.get("sampler"),
        "scheduler": preset_info.get("scheduler"),
        "cfg": preset_info.get("cfg"),
        "shift": preset_info.get("shift"),
        "spark": preset_info.get("spark"),
        "spectral": preset_info.get("spectral"),
        "renoise": preset_info.get("renoise"),
        "acceleration": preset_info.get("acceleration"),
    }
    preset_sampling = {key: value for key, value in preset_sampling.items() if value is not None}

    effective_sampling = {**request_sampling, **actual_sampling}
    prompt_text = _resolve_prompt(prompt, sidecar_map, request_map, extra)
    has_prompt = prompt_text is not None
    prompt_text = prompt_text or ""

    checkpoint = _first_present(
        sidecar_map.get("checkpoint"),
        sidecar_map.get("observed_checkpoint"),
        request_map.get("checkpoint"),
        preset_info.get("checkpoint"),
        expected_map.get("checkpoint"),
        extra.get("checkpoint"),
    )
    checkpoint = str(checkpoint).strip() if isinstance(checkpoint, str) and checkpoint.strip() else None
    preset_name = str(preset_info.get("name") or Path(str(sidecar_map.get("preset") or "")).name or "").strip() or None
    if not preset_name and isinstance(sidecar_map.get("preset"), str):
        preset_name = Path(sidecar_map["preset"].replace("\\", "/")).name or None

    loras_preset = normalize_lora_entries(preset_info.get("lora")) if "lora" in preset_info else None
    loras_request = normalize_lora_entries(request_map.get("lora")) if "lora" in request_map else (
        normalize_lora_entries(request_sampling_raw.get("lora")) if "lora" in request_sampling_raw else None
    )
    sidecar_lora_known = "observed_lora" in sidecar_map or "lora" in sidecar_map
    sidecar_lora_value = (
        sidecar_map.get("observed_lora")
        if sidecar_map.get("observed_lora") is not None
        else sidecar_map.get("lora")
    )
    loras_sidecar = normalize_lora_entries(sidecar_lora_value) if sidecar_lora_known else None
    loras_effective = _first_present(loras_preset, loras_request, loras_sidecar) or []

    prompt_config_trigger = prompt_cfg.get("trigger_token")
    lora_names_blob = " ".join(str(item.get("name") or "") for item in (loras_effective or []) + (loras_sidecar or [])).lower()
    trigger_context = (
        "3dsrx" in lora_names_blob
        or "3dsrx" in (preset_name or "").lower()
        or "3dsrx" in (checkpoint or "").lower()
        or bool(prompt_config_trigger)
        or bool(prompt_cfg.get("require_trigger"))
    )
    trigger = str(prompt_config_trigger or (DEFAULT_TRIGGER_TOKEN if trigger_context else "")) if trigger_context else ""

    # geometry sources
    frames_requested = _as_int(
        _first_present(
            request_map.get("frames"),
            _mapping(expected_map.get("video")).get("frame_count"),
            sidecar_map.get("requested_frames"),
            sidecar_map.get("frames"),
        )
    )
    frames_actual = measurements["frame_count"] or _as_int(sidecar_map.get("frames"))
    fps_values = [
        value
        for value in (
            _as_float(request_map.get("fps")),
            _as_float(_mapping(expected_map.get("video")).get("fps")),
            _as_float(sidecar_map.get("fps")),
            measurements["fps"],
        )
        if value is not None
    ]
    engine_info = _mapping(sidecar_map.get("engine"))
    engine_name = _first_present(
        engine_info.get("id") if isinstance(engine_info, Mapping) else None,
        engine_info.get("type") if isinstance(engine_info, Mapping) else None,
        request_map.get("engine"),
        extra.get("engine"),
        sidecar_map.get("engine") if isinstance(sidecar_map.get("engine"), str) else None,
    )
    if isinstance(engine_name, str) and engine_name.strip():
        tela_specific = "tela" in engine_name.lower()
    else:
        tela_specific = bool(
            sidecar_map
            or preset_info
            or request_map
            or extra.get("tela")
            or extra.get("expected")
            or extra.get("request")
            or filesystem_checks
        )
    size_candidates = [
        _parse_size(request_map.get("size")),
        _parse_size(request_sampling_raw.get("size")),
        _parse_size(sidecar_sampling_raw.get("size")),
        _parse_size(expected_map.get("video")),
        _parse_size((measurements["width"], measurements["height"]))
        if measurements["width"] and measurements["height"]
        else None,
    ]
    sizes = [pair for pair in size_candidates if pair]
    expected_duration = _as_float(expected_map.get("duration_sec"))
    if expected_duration is None:
        shots = expected_map.get("shots")
        if isinstance(shots, Sequence) and not isinstance(shots, (str, bytes)):
            ends = [_as_float(_mapping(shot).get("end_sec")) for shot in shots if isinstance(shot, Mapping)]
            ends = [end for end in ends if end is not None]
            if ends:
                expected_duration = max(ends)
    if expected_duration is None:
        if sidecar_map.get("duration") is not None:
            expected_duration = _as_float(sidecar_map.get("duration"))
        elif frames_requested and fps_values:
            expected_duration = round(frames_requested / fps_values[0], 4)

    ff_value, ff_info = _resolve_first_frame(
        first_frame,
        sidecar_map,
        request_map,
        sidecar_sampling_raw,
        request_sampling_raw,
        extra,
    )
    prompt_lower = prompt_text.lower()
    is_i2va = (
        "<picture 1>" in prompt_lower
        or "<subject 1>" in prompt_lower
        or "i2va" in str(request_map.get("mode") or request_map.get("type") or sidecar_map.get("type") or "").lower()
        or "first_frame" in prompt_lower
        or ff_value is not None
    )
    is_i2va = is_i2va and tela_specific

    checks_by_id: dict[str, dict[str, Any]] = {}
    for check in checks:
        checks_by_id.setdefault(str(check.get("id")), check)

    def check_status(check_id: str) -> str | None:
        check = checks_by_id.get(check_id)
        return str(check.get("status")).lower() if check else None

    def is_nonpass(check_id: str) -> bool:
        return check_status(check_id) in ("fail", "warn")

    # ------------------------------------------------------------------
    # suspicion collection
    # ------------------------------------------------------------------
    items: list[dict[str, Any]] = []

    def add(
        code: str,
        severity: str,
        area: str,
        message: str,
        *,
        evidence: Mapping[str, Any] | None = None,
        suggested_fix: str = "",
    ) -> None:
        if severity not in _SEVERITY_ORDER:
            severity = "warning"
        items.append(
            {
                "code": code,
                "severity": severity,
                "area": area,
                "message": message,
                "evidence": _json_safe(dict(evidence or {})),
                "suggested_fix": suggested_fix,
            }
        )

    qa_not_green = not qa_green
    qa_failed = not qa_green

    # ---- a) LoRA ------------------------------------------------
    if loras_effective:
        expected_names = [str(item.get("name")) for item in loras_effective]
        if loras_sidecar is not None:
            loaded_names = [str(item.get("name")) for item in loras_sidecar]
            missing = [
                name
                for name in expected_names
                if not any(loaded == name or Path(loaded.replace("\\", "/")).name == Path(name.replace("\\", "/")).name for loaded in loaded_names)
            ]
            if not loras_sidecar:
                add(
                    "lora_not_loaded",
                    "error" if qa_failed else "warning",
                    "lora",
                    "preset/request configures LoRA but the render sidecar observed no loaded LoRA",
                    evidence={
                        "configured_lora": loras_effective,
                        "sidecar_lora": loras_sidecar,
                        "attribution_source": sidecar_map.get("attribution_source"),
                    },
                    suggested_fix="确认 serve 启动用的 preset 含 lora=，且 sidecar attribution_source 为 serve_preset/serve_profile/engine；必要时重启 serve 或把 LoRA 显式放进 preset/请求。",
                )
            elif missing:
                add(
                    "lora_not_loaded",
                    "error" if qa_failed else "warning",
                    "lora",
                    "configured LoRA(s) are missing from the render sidecar's observed LoRA list",
                    evidence={"missing": missing, "configured_lora": loras_effective, "sidecar_lora": loras_sidecar},
                    suggested_fix="核对 serve 实际加载的 preset 与请求的 LoRA 名称/权重；同名覆盖，避免请求里 lora 为空覆盖掉 preset。",
                )
        elif "lora" in sidecar_map and loras_sidecar is None and sidecar_map.get("lora") is None:
            add(
                "lora_not_loaded",
                "warning",
                "lora",
                "render sidecar has no LoRA attribution (null/unknown) while config expects a LoRA",
                evidence={"configured_lora": loras_effective, "sidecar_lora": None},
                suggested_fix="给后端服务配置 TELA_SERVE_PRESET 或通过 serve profile 启动，让 sidecar 能记录实际 preset/LoRA。",
            )

        dirs = [str(item) for item in (extra.get("lora_dirs") or []) if item]
        available = [str(item) for item in (extra.get("available_loras") or extra.get("lora_files") or [])]
        if dirs or available or filesystem_checks:
            for entry in loras_effective:
                name = str(entry.get("name") or "")
                if not name:
                    continue
                if not _lora_file_found(name, dirs, available):
                    add(
                        "lora_file_missing",
                        "error",
                        "lora",
                        f"LoRA file not found: {name}",
                        evidence={"lora": name, "lora_dirs": dirs, "available_loras": available[:20]},
                        suggested_fix="把 LoRA 文件放到 models 目录 / lora_dirs 中，或改正 preset/请求里的 LoRA 文件名。",
                    )

    for entry in loras_effective or []:
        name = str(entry.get("name") or "")
        weight = _as_float(entry.get("weight"))
        if weight is not None:
            if weight <= 0 or weight > 2.0:
                add(
                    "lora_weight_unusual",
                    "warning",
                    "lora",
                    f"LoRA {name} weight {weight:g} is outside the usual range (0, 2]",
                    evidence={"lora": name, "weight": weight},
                    suggested_fix="按配方设回合理权重（3dsrx 参考配方为 1.0）；权重 0 等于没加 LoRA。",
                )
            elif "3dsrx" in name.lower() and abs(weight - 1.0) > 0.05:
                add(
                    "lora_weight_not_recommended",
                    "warning",
                    "lora",
                    f"3dsrx LoRA weight is {weight:g}; the reference recipe uses 1.0",
                    evidence={"lora": name, "weight": weight, "recommended": 1.0},
                    suggested_fix="把 preset/请求里的 3dsrx LoRA 权重设回 1.0。",
                )

    if checkpoint:
        ck_lower = checkpoint.lower()
        if "fasth3_trim" in ck_lower or "trim_8step" in ck_lower:
            add(
                "checkpoint_trim_unsupported",
                "error",
                "lora",
                "checkpoint is a 42-block FastH3 trim model; tela 0.5.20 loads 50-block H3 and rejects it",
                evidence={"checkpoint": checkpoint},
                suggested_fix="改用 50-block tela layout 的 minimax_h3_fl2va_pruned_int8_convrot.safetensors 或 minimax_h3_ref2va_pruned_int8_convrot.safetensors，并配对应 LoRA。",
            )
        ck_family = "ref2va" if "ref2va" in ck_lower else ("fl2va" if "fl2va" in ck_lower else None)
        for entry in loras_effective or []:
            name = str(entry.get("name") or "")
            name_lower = name.lower()
            mismatch = None
            if ck_family == "ref2va" and "fl2va" in name_lower:
                mismatch = "Ref2VA checkpoint with an FL2VA-family LoRA"
            elif ck_family == "fl2va" and "ref2va" in name_lower:
                mismatch = "FL2VA checkpoint with a Ref2VA-family LoRA"
            elif ck_family == "ref2va" and "3dsrx" in name_lower:
                mismatch = "3dsrx LoRA targets the FL2VA family, not the Ref2VA checkpoint"
            if mismatch:
                add(
                    "lora_checkpoint_family_mismatch",
                    "error" if qa_failed else "warning",
                    "lora",
                    f"LoRA/checkpoint family mismatch: {mismatch}",
                    evidence={"checkpoint": checkpoint, "checkpoint_family": ck_family, "lora": name},
                    suggested_fix="换用与 checkpoint 同家族的 preset/LoRA（3dsrx → fl2va；pika_h3_flex_ref2va → ref2va），或换对应 checkpoint。",
                )

    # ---- e) prompt trigger word (LoRA) --------------------------
    if has_prompt and trigger:
        if trigger.lower() not in prompt_lower:
            code = "lora_trigger_word_missing" if (loras_effective or loras_sidecar) else "prompt_trigger_word_missing"
            add(
                code,
                "error" if qa_failed else "warning",
                "lora" if code.startswith("lora_") else "prompt",
                f"prompt does not contain the LoRA trigger word '{trigger}'",
                evidence={"trigger_word": trigger, "prompt_has_trigger": False, "prompt_chars": len(prompt_text)},
                suggested_fix=f"在提示词开头（如 integrated_multimodal_description: [Shot 1] 后）加上 '{trigger}, ...' 触发词。",
            )
        else:
            position = prompt_lower.find(trigger.lower())
            if position > 220 or (position > 0 and "\n" in prompt_text[:position] and position > 200):
                add(
                    "lora_trigger_word_position",
                    "warning",
                    "lora",
                    f"trigger word '{trigger}' appears late in the prompt (char {position})",
                    evidence={"trigger_word": trigger, "first_index": position},
                    suggested_fix=f"把 '{trigger}' 放到提示词最前面（首个字段开头）。",
                )

    # ---- b) sampling / acceleration -----------------------------
    preset_expected_steps = preset_steps
    effective_steps = _first_present(
        actual_sampling.get("steps"),
        request_sampling.get("steps"),
        _as_int(sidecar_map.get("steps")),
        _as_int(extra.get("serve_steps")),
    )
    if preset_expected_steps is not None:
        if actual_sampling.get("steps") is not None and actual_sampling.get("steps") != preset_expected_steps:
            add(
                "preset_steps_not_applied",
                "error" if qa_failed else "warning",
                "sampling",
                f"preset expects {preset_expected_steps} steps but the render used {actual_sampling.get('steps')} steps",
                evidence={"preset_steps": preset_expected_steps, "actual_steps": actual_sampling.get("steps"), "preset": preset_name},
                suggested_fix="preset 的 steps= 未生效（tela 会回落到默认 6 步）：把 steps 放进 knots（点数=步数+1）或走 CLI/请求顶层 steps，并确认 serve 已按新 preset 重启。",
            )
        if request_sampling.get("steps") is not None and request_sampling.get("steps") != preset_expected_steps:
            add(
                "request_overrides_preset_steps",
                "warning",
                "sampling",
                f"request sampling steps ({request_sampling.get('steps')}) overrides preset steps ({preset_expected_steps})",
                evidence={"preset_steps": preset_expected_steps, "request_steps": request_sampling.get("steps")},
                suggested_fix="统一 preset 与请求里的 steps，避免请求覆盖预设。",
            )
        if actual_sampling.get("steps") is None and request_sampling.get("steps") is None and qa_not_green:
            if preset_expected_steps != 6:
                add(
                    "preset_steps_not_applied",
                    "warning",
                    "sampling",
                    f"preset declares {preset_expected_steps} steps but no render record confirms it; tela serve defaults to 6 steps when steps are not applied",
                    evidence={
                        "preset_steps": preset_expected_steps,
                        "actual_steps": None,
                        "engine_default_steps": 6,
                        "preset": preset_name,
                        "effective_steps": effective_steps,
                    },
                    suggested_fix="在 knots 里写 步数+1 个点，或在 render 请求里显式带 steps，并在 sidecar/日志确认实际步数不是 6。",
                )
    else:
        expected_accel_steps = None
        blob = " ".join(
            str(item or "")
            for item in (
                preset_name,
                checkpoint,
                request_map.get("model"),
                sidecar_map.get("model"),
            )
        ).lower()
        if "8step" in blob or "8-step" in blob or "8 step" in blob or "fasth3" in blob:
            expected_accel_steps = 8
        elif "4step" in blob or "4-step" in blob or "dmad" in blob:
            expected_accel_steps = 4
        if expected_accel_steps is not None and qa_not_green:
            add(
                "preset_steps_defaulted",
                "error" if qa_failed else "warning",
                "sampling",
                f"accelerated model/preset implies {expected_accel_steps} steps but preset declares no steps/knots; tela's default 6-step schedule may be used",
                evidence={
                    "inferred_steps": expected_accel_steps,
                    "preset": preset_name,
                    "actual_steps": effective_steps,
                    "engine_default_steps": 6,
                },
                suggested_fix=f"在 preset 里加 steps={expected_accel_steps}（或 {expected_accel_steps + 1} 点 knots），并在 render 侧确认实际步数。",
            )

    # sampler / scheduler / shift / cfg / spark / spectral
    for key, code, label in (
        ("sampler", "sampler_mismatch", "sampler"),
        ("shift", "shift_mismatch", "sigma shift"),
        ("cfg", "cfg_mismatch", "cfg"),
    ):
        expected_value = preset_info.get(key)
        if expected_value is None:
            expected_value = request_sampling.get(key)
        actual_value = actual_sampling.get(key)
        if actual_value is None:
            actual_value = effective_sampling.get(key) if key == "cfg" else None
        if expected_value is None:
            continue
        if key in ("cfg", "shift"):
            if _as_float(expected_value) is not None and _as_float(actual_value) is not None:
                if abs(float(expected_value) - float(actual_value)) > 1e-4:
                    add(
                        code,
                        "warning",
                        "sampling",
                        f"configured {label} {expected_value} differs from the actual {actual_value}",
                        evidence={"configured": expected_value, "actual": actual_value, key: expected_value},
                        suggested_fix=f"让 preset 与 render/请求的 {label} 保持一致。",
                    )
            elif isinstance(expected_value, str) and isinstance(actual_value, str) and expected_value.strip() != actual_value.strip():
                add(
                    code,
                    "warning",
                    "sampling",
                    f"configured {label} {expected_value!r} differs from actual {actual_value!r}",
                    evidence={"configured": expected_value, "actual": actual_value, key: expected_value},
                    suggested_fix=f"让 preset 与 render/请求的 {label} 保持一致。",
                )
        elif actual_value is not None and str(expected_value).strip().lower() != str(actual_value).strip().lower():
            add(
                code,
                "warning",
                "sampling",
                f"configured {label} {expected_value!r} differs from actual {actual_value!r}",
                evidence={"configured": expected_value, "actual": actual_value, key: expected_value},
                suggested_fix=f"让 preset 与 render/请求的 {label} 保持一致。",
            )

    scheduler = _first_present(preset_info.get("scheduler"), request_sampling.get("scheduler"), actual_sampling.get("scheduler"))
    if isinstance(scheduler, str) and scheduler.strip().lower() not in SUPPORTED_SCHEDULERS:
        add(
            "scheduler_not_supported",
            "warning",
            "sampling",
            f"scheduler '{scheduler}' is configured but tela 0.5.20 serve has no scheduler field (only its native schedule/knots/shift)",
            evidence={"scheduler": scheduler, "supported": sorted(SUPPORTED_SCHEDULERS)},
            suggested_fix="不要在 preset 里依赖 scheduler=beta；改用 knots（步数+1 个点）或 shift/steps，或接受 tela 内建 schedule。",
        )

    cfg_value = _as_float(_first_present(actual_sampling.get("cfg"), request_sampling.get("cfg"), preset_info.get("cfg")))
    negative_prompt = (
        actual_sampling.get("negative_prompt")
        or request_sampling.get("negative_prompt")
        or sidecar_map.get("prompt_neg")
        or preset_info.get("prompt_neg")
    )
    if cfg_value is not None and cfg_value <= 1.0:
        if negative_prompt:
            add(
                "cfg_le_one_negative_prompt_ineffective",
                "warning",
                "sampling",
                f"cfg={cfg_value:g} (<=1) means negative/guidance weighting is inactive; negative prompt is ignored",
                evidence={"cfg": cfg_value, "prompt_neg_present": True},
                suggested_fix="若依赖负向提示词，把 cfg 提到 >1（例如 1.5），并接受约两倍采样耗时；否则去掉负向词并别指望它生效。",
            )
        for extra_key in ("guidance", "slg"):
            if sidecar_sampling_raw.get(extra_key) not in (None, "", False, "off") or request_sampling_raw.get(extra_key) not in (None, "", False, "off"):
                add(
                    "cfg_le_one_guidance_dropped",
                    "warning",
                    "sampling",
                    f"cfg={cfg_value:g} (<=1) causes tela to drop {extra_key}",
                    evidence={"cfg": cfg_value, extra_key: _first_present(sidecar_sampling_raw.get(extra_key), request_sampling_raw.get(extra_key))},
                    suggested_fix=f"cfg<=1 时 tela 会移除 {extra_key}；要生效请把 cfg 提到 >1，或移除该参数。",
                )
                break

    for key, code in (("spark", "spark_mismatch"), ("spectral", "spectral_mismatch")):
        expected_switch = _parse_switch(preset_info.get(key))
        if expected_switch is None:
            expected_switch = _parse_switch(request_sampling.get(key))
        actual_switch = _parse_switch(actual_sampling.get(key))
        if expected_switch is not None and actual_switch is not None and expected_switch != actual_switch:
            add(
                code,
                "error" if qa_failed else "warning",
                "sampling",
                f"preset/request {key}={expected_switch} but the render actually used {key}={actual_switch}",
                evidence={"configured": expected_switch, "actual": actual_switch, key: expected_switch},
                suggested_fix=f"确认 serve 使用同一个 preset（改 preset 后需重启 serve），并让请求里的 {key} 与 preset 一致。",
            )

    spectral_on = _parse_switch(_first_present(actual_sampling.get("spectral"), request_sampling.get("spectral"), preset_info.get("spectral")))
    if spectral_on:
        sampler = _first_present(actual_sampling.get("sampler"), request_sampling.get("sampler"), preset_info.get("sampler"))
        steps_now = effective_steps if effective_steps is not None else preset_steps
        problems = []
        if isinstance(sampler, str) and sampler.strip() and sampler.strip().lower() not in SPECTRAL_SAMPLERS:
            problems.append(f"sampler {sampler!r} is not in the spectral whitelist")
        if steps_now is not None and steps_now < SPEED_MIN_STEPS:
            problems.append(f"steps {steps_now} < {SPEED_MIN_STEPS}")
        if problems:
            add(
                "spectral_config_incompatible",
                "error" if qa_failed else "warning",
                "acceleration",
                "spectral acceleration requires a whitelisted sampler and >=10 steps: " + "; ".join(problems),
                evidence={"spectral": True, "sampler": sampler, "steps": steps_now, "allowed_samplers": sorted(SPECTRAL_SAMPLERS), "min_steps": SPEED_MIN_STEPS},
                suggested_fix="关掉 spectral 或改用 lcm/euler/piflow/res_multistep/dpmpp_2m 且 steps>=10；步数 <10 的加速配方不要叠 spectral。",
            )

    step_cache = _first_present(actual_sampling.get("step_cache"), actual_sampling.get("liteca"), request_sampling.get("step_cache"), request_sampling.get("liteca"), preset_info.get("step_cache"), preset_info.get("liteca"))
    step_cache_on = _parse_switch(step_cache)
    if step_cache_on:
        sampler = _first_present(actual_sampling.get("sampler"), request_sampling.get("sampler"), preset_info.get("sampler"))
        steps_now = effective_steps if effective_steps is not None else preset_steps
        problems = []
        if isinstance(sampler, str) and sampler.strip() and sampler.strip().lower() not in LITECA_SAMPLERS:
            problems.append(f"sampler {sampler!r} is not in the LiteCa whitelist")
        if steps_now is not None and steps_now < SPEED_MIN_STEPS:
            problems.append(f"steps {steps_now} < {SPEED_MIN_STEPS}")
        if problems:
            add(
                "step_cache_config_incompatible",
                "error" if qa_failed else "warning",
                "acceleration",
                "step cache / LiteCa requires a whitelisted sampler and >=10 steps: " + "; ".join(problems),
                evidence={"step_cache": step_cache, "sampler": sampler, "steps": steps_now, "allowed_samplers": sorted(LITECA_SAMPLERS)},
                suggested_fix="关掉 step_cache/liteca 或改用 euler/dpmpp_2m/res_multistep/piflow 且 steps>=10。",
            )

    # DMAD / 4-step acceleration needs matching LoRA + renoise (+ cfg=1)
    acceleration_blob = " ".join(
        str(item or "")
        for item in (
            preset_name,
            checkpoint,
            request_map.get("model"),
            sidecar_map.get("model"),
            preset_info.get("acceleration"),
            request_sampling.get("acceleration"),
            actual_sampling.get("acceleration"),
        )
    ).lower()
    dmad_mode = "dmad" in acceleration_blob or _parse_switch(preset_info.get("dmad")) or _parse_switch(request_sampling.get("dmad"))
    steps_for_accel = effective_steps if effective_steps is not None else preset_steps
    is_accel_recipe = bool(dmad_mode) or (steps_for_accel is not None and steps_for_accel <= 4)
    if is_accel_recipe:
        accel_loras = [
            item
            for item in (loras_effective or [])
            if any(pattern in str(item.get("name") or "").lower() for pattern in ACCELERATION_LORA_PATTERNS)
        ]
        if not accel_loras:
            code = "acceleration_lora_missing"
            if loras_effective:
                code = "acceleration_lora_mismatch"
            add(
                code,
                "error" if qa_failed else "warning",
                "acceleration",
                f"4-step/DMAD acceleration recipe requires a matching acceleration LoRA; found {[item.get('name') for item in loras_effective or []]}",
                evidence={"dmad": bool(dmad_mode), "steps": steps_for_accel, "lora": loras_effective or [], "accel_lora_patterns": list(ACCELERATION_LORA_PATTERNS)},
                suggested_fix="给 4-step/DMAD 配方配对应加速 LoRA（文件名含 dmad/lcm/speed 等），或换回与当前模型匹配的非加速 preset。",
            )
        renoise = _first_present(
            actual_sampling.get("renoise"),
            request_sampling.get("renoise"),
            preset_info.get("renoise"),
            sidecar_map.get("renoise"),
            extra.get("renoise"),
        )
        if _as_float(renoise) is None:
            add(
                "acceleration_renoise_missing",
                "error" if qa_failed else "warning",
                "acceleration",
                "4-step/DMAD acceleration requires renoise/denoise paired with its acceleration LoRA, but none is configured",
                evidence={"dmad": bool(dmad_mode), "steps": steps_for_accel, "renoise": None},
                suggested_fix="在 preset 或请求里补 renoise（或 denoise）以匹配加速 LoRA 的蒸馏步数。",
            )
        if cfg_value is not None and cfg_value > 1.0:
            add(
                "acceleration_cfg_incompatible",
                "warning",
                "acceleration",
                f"4-step/DMAD acceleration recipe uses cfg={cfg_value:g}; acceleration LoRAs normally require cfg=1",
                evidence={"steps": steps_for_accel, "cfg": cfg_value},
                suggested_fix="加速/DMAD 配方把 cfg 设为 1.0，并去掉仅 cfg>1 生效的负向/guidance 选项。",
            )

    corrections = sidecar_map.get("option_corrections") or _mapping(sidecar_map.get("option_validation")).get("corrections") or []
    if corrections:
        dropped = [
            _mapping(entry).get("option") or _mapping(entry).get("rule") or str(entry)
            for entry in corrections
            if isinstance(entry, Mapping)
        ]
        add(
            "engine_option_corrections",
            "warning",
            "sampling",
            f"engine auto-corrected/dropped render options before execution: {dropped[:6]}",
            evidence={"corrections": list(corrections)[:12]},
            suggested_fix="按被 drop/rewrite 的选项修配置（常见：cfg<=1 去掉 guidance/slg、spectral/step_cache 冲突、nvenc fallback）。",
        )

    # ---- c) frames / resolution / fps ---------------------------
    geometry_related = any(is_nonpass(cid) for cid in ("frame_count", "duration", "resolution", "fps", "scene_cuts", "transitions"))
    for label, frames_value in (("requested", frames_requested), ("actual", frames_actual)) if tela_specific else ():
        if frames_value is None:
            continue
        if not is_legal_frame_count(frames_value):
            lower, upper = _nearest_legal_frames(frames_value)
            add(
                "frames_not_17k_plus_5",
                "error" if (geometry_related or qa_failed) else "warning",
                "geometry",
                f"{label} frame count {frames_value} is not a legal 17k+5 tela frame count; the engine snaps it (e.g. to {upper}), causing duration/cut/QA mismatch",
                evidence={
                    "which": label,
                    "frames": frames_value,
                    "nearest_legal_floor": lower,
                    "nearest_legal_ceil": upper,
                    "snap_up": snap_frame_count(frames_value),
                    "rule": "frames = 17k + 5",
                },
                suggested_fix=f"把帧数改成 17k+5（例如 {upper}）并同步更新 spec 的 frame_count/duration/shots。",
            )
            break

    bad_sizes = (
        [(w, h) for w, h in sizes if w % DIMENSION_MULTIPLE or h % DIMENSION_MULTIPLE]
        if tela_specific
        else []
    )
    if bad_sizes:
        w, h = bad_sizes[0]
        add(
            "resolution_not_multiple_of_32",
            "error" if (is_nonpass("resolution") or qa_failed) else "warning",
            "geometry",
            f"resolution {w}x{h} is not a multiple of 32 on both axes; tela requires width/height % 32 == 0",
            evidence={"width": w, "height": h, "width_mod": w % DIMENSION_MULTIPLE, "height_mod": h % DIMENSION_MULTIPLE, "sizes_checked": sizes},
            suggested_fix="把宽高改为 32 的倍数（例如 1248x704、1376x768、1632x928）并同步 spec。",
        )

    bad_fps = [value for value in fps_values if abs(value - TARGET_FPS) > 0.01] if tela_specific else []
    if bad_fps:
        add(
            "fps_not_24",
            "error" if (is_nonpass("fps") or qa_failed) else "warning",
            "geometry",
            f"fps {bad_fps[0]:g} is not 24; tela renders at a fixed 24 fps",
            evidence={"fps_values": fps_values, "target_fps": TARGET_FPS},
            suggested_fix="把请求/spec 的 fps 统一为 24，并重新按 24fps 计算帧数与时长。",
        )

    # ---- d) first frame / refs ----------------------------------
    ff_mode = ff_info.get("mode") or extra.get("first_frame_mode") or request_map.get("first_frame_mode")
    if not tela_specific:
        ff_value = None
        ff_info = {}
        ff_value_is_str = False
        ff_path_for_label = ""
    if ff_mode is None and isinstance(extra.get("first_frame_info"), Mapping):
        ff_mode = _mapping(extra.get("first_frame_info")).get("mode")
    ff_value_is_str = isinstance(ff_value, str) and bool(ff_value.strip())
    ff_path_for_label = ""
    if ff_value_is_str:
        ff_str = ff_value.strip()
        if ff_str.lower().startswith("data:"):
            valid, decoded_bytes = _first_frame_bytes_from_data_uri(ff_str)
            if not valid:
                add(
                    "first_frame_data_uri_invalid",
                    "error",
                    "first_frame",
                    "first_frame data URI is malformed; tela HTTP requires data:image/<type>;base64,...",
                    evidence={"prefix": ff_str[:48], "chars": len(ff_str)},
                    suggested_fix="重新生成正确的 data:image/png;base64,... data URI（或通过 refstore digest 提交）。",
                )
            elif decoded_bytes is not None and (decoded_bytes < 1024 or decoded_bytes > 25 * 1024 * 1024):
                add(
                    "first_frame_size_unusual",
                    "warning",
                    "first_frame",
                    f"first_frame data URI decodes to {decoded_bytes} bytes, which is outside the usual image range",
                    evidence={"decoded_bytes": decoded_bytes, "chars": len(ff_str)},
                    suggested_fix="检查首帧图是否是空图/占位图或过大的原图；用正常尺寸的 PNG/JPEG 重新生成。",
                )
        elif ff_str.startswith("refstore://") or ff_str.startswith("digest:"):
            pass
        elif re.match(r"^https?://", ff_str, re.IGNORECASE):
            add(
                "first_frame_not_data_uri",
                "warning",
                "first_frame",
                "first_frame is an HTTP URL; the tela HTTP adapter expects a data URI (or refstore digest)",
                evidence={"first_frame_prefix": ff_str[:80], "mode": ff_mode},
                suggested_fix="把首帧图片以内联 data URI 提交（不要把本机路径/HTTP URL 直接交给 tela HTTP）。",
            )
        else:
            ff_path_for_label = ff_str
            is_win = _looks_like_windows_path(ff_str)
            if str(ff_mode or "").lower() == "datauri" or not is_win:
                add(
                    "first_frame_not_data_uri",
                    "warning" if str(ff_mode or "").lower() != "datauri" else "error",
                    "first_frame",
                    "first_frame is a plain path, not a data URI; tela HTTP rejects local paths for first_frame",
                    evidence={"first_frame_prefix": ff_str[:120], "mode": ff_mode, "windows_path": is_win},
                    suggested_fix="提交前把首帧转成 data:image/png;base64,...（或让后端 refstore 处理）；不要直接传本地绝对路径（例如 D:\\...）。",
                )
            if extra.get("first_frame_exists") is False or (
                filesystem_checks and not is_win and not Path(ff_str).expanduser().is_file()
            ):
                add(
                    "first_frame_file_missing",
                    "error",
                    "first_frame",
                    f"first_frame file does not exist: {ff_str}",
                    evidence={"first_frame": ff_str},
                    suggested_fix="检查首帧图路径是否写错/文件是否已上传到远端。",
                )
    for key in ("path", "file"):
        if not ff_path_for_label and isinstance(ff_info.get(key), str):
            ff_path_for_label = ff_info[key]
    if ff_info.get("exists") is False:
        add(
            "first_frame_file_missing",
            "error",
            "first_frame",
            "first_frame metadata reports exists=false",
            evidence={"first_frame_info": ff_info},
            suggested_fix="先确认首帧图片存在并重新上传/生成。",
        )
    ff_bytes = _as_float(ff_info.get("bytes") or ff_info.get("size"))
    if ff_value_is_str and str(ff_value).strip().lower().startswith("data:"):
        pass
    elif ff_bytes is not None and (ff_bytes < 1024 or ff_bytes > 25 * 1024 * 1024):
        add(
            "first_frame_size_unusual",
            "warning",
            "first_frame",
            f"first_frame size {int(ff_bytes)} bytes is outside the usual image range",
            evidence={"bytes": int(ff_bytes)},
            suggested_fix="检查首帧图是否是空图/占位图或过大的原图。",
        )

    if is_i2va and not ff_value_is_str and not ff_info:
        add(
            "first_frame_missing",
            "error" if qa_failed else "warning",
            "first_frame",
            "prompt/request looks like I2VA (references <Picture 1>/first_frame) but no first_frame image was supplied",
            evidence={"prompt_has_picture1": "<picture 1>" in prompt_lower, "mode": request_map.get("mode") or request_map.get("type")},
            suggested_fix="I2VA 必须在 sampling.first_frame 里提供首帧 data URI（如 ref_ollie.png 转 base64 data URI）。",
        )

    # stale/old first frame: compare any recorded hashes
    hash_sources: dict[str, str] = {}
    if ff_info.get("sha256"):
        hash_sources["first_frame_info"] = str(ff_info["sha256"]).lower()
    for label, source in (("request", request_map), ("sidecar", sidecar_map), ("extra", extra), ("expected", expected_map)):
        raw_sha = _first_present(
            source.get("first_frame_sha256"),
            source.get("first_frame_sha"),
            _mapping(source.get("first_frame")).get("sha256") if isinstance(source.get("first_frame"), Mapping) else None,
        )
        if isinstance(raw_sha, str) and raw_sha.strip():
            hash_sources[label] = raw_sha.strip().lower()
    if len(set(hash_sources.values())) > 1:
        add(
            "first_frame_stale",
            "error" if qa_failed else "warning",
            "first_frame",
            "first_frame hashes differ between request/expected/sidecar; the render may have used a stale or different first-frame image",
            evidence={"hashes": hash_sources},
            suggested_fix="重新上传当前首帧图/刷新首帧缓存，确认 sidecar 与请求记录的首帧 sha256 一致后再渲。",
        )

    if has_prompt and ff_path_for_label:
        label_lower = ff_path_for_label.lower()
        label_chars = {name for name in KNOWN_CHARACTERS if name in label_lower}
        prompt_chars = {name for name in KNOWN_CHARACTERS if name in prompt_lower}
        for key in ("character", "label", "persona"):
            val = ff_info.get(key)
            if isinstance(val, str):
                val_lower = val.lower()
                label_chars |= {name for name in KNOWN_CHARACTERS if name in val_lower}
        for key in ("first_frame_character", "first_frame_persona"):
            val = extra.get(key)
            if isinstance(val, str):
                label_lower += " " + val.lower()
                label_chars |= {name for name in KNOWN_CHARACTERS if name in val.lower()}
        if label_chars and prompt_chars and label_chars.isdisjoint(prompt_chars):
            add(
                "first_frame_persona_mismatch",
                "warning",
                "first_frame",
                f"first_frame looks like {sorted(label_chars)} but prompt mentions {sorted(prompt_chars)}",
                evidence={"first_frame_label": ff_path_for_label[-120:], "first_frame_characters": sorted(label_chars), "prompt_characters": sorted(prompt_chars)},
                suggested_fix="确认首帧图与提示词人设/角色一致（例如 Ollie 段的 prompt 配 ref_ollie.png，而不是其他角色/旧图）。",
            )

    refs = request_map.get("refs")
    if not isinstance(refs, (list, tuple)):
        refs = sidecar_map.get("refs") if isinstance(sidecar_map.get("refs"), (list, tuple)) else []
    refs_list = [ref for ref in refs if isinstance(ref, (str, Mapping))]
    needs_refs = "<picture 2>" in prompt_lower or "<subject 2>" in prompt_lower or "ref2va" in str(request_map.get("mode") or "").lower()
    if needs_refs and not refs_list:
        add(
            "reference_images_missing",
            "error" if qa_failed else "warning",
            "reference",
            "prompt/mode references Ref2VA images (<Picture 2>/<Subject 2>/ref2va) but no refs were supplied",
            evidence={"prompt_has_picture2": "<picture 2>" in prompt_lower, "refs": refs_list},
            suggested_fix="在请求 refs 里提供参考图（data URI / refstore digest），并与提示词 <Picture N> 编号一一对应。",
        )
    for ref in refs_list:
        if isinstance(ref, str) and not (
            ref.lower().startswith("data:") or ref.startswith("refstore://") or ref.startswith("digest:")
        ):
            add(
                "refs_not_data_uri",
                "warning",
                "reference",
                "refs contains a plain path/URL; tela HTTP expects data URIs or refstore digests",
                evidence={"ref_prefix": ref[:120]},
                suggested_fix="把 refs 也转成 data URI 提交（本机路径会被 tela HTTP 以 400 拒绝）。",
            )
            break

    # ---- d) audio / silence -------------------------------------
    audio_stream_check = checks_by_id.get("audio_stream")
    audio_related_nonpass = any(
        is_nonpass(cid)
        for cid in ("loudness_lufs", "true_peak", "silence", "audio_stream", "audio_events", "audio_sync", "asr_alignment")
    )
    audio_mode = _first_present(
        sidecar_map.get("audio_mode"),
        request_map.get("audio"),
        request_map.get("audio_mode"),
        expected_map.get("audio"),
    )
    audio_present = sidecar_map.get("audio_present")
    audio_disabled = str(audio_mode or "").strip().lower() in ("none", "off", "false") or audio_present is False
    expected_audio = _mapping(expected_map.get("video")).get("has_audio")
    if audio_disabled and (audio_related_nonpass or qa_failed or expected_audio is True):
        add(
            "audio_disabled",
            "error" if (audio_related_nonpass or qa_failed) else "warning",
            "audio",
            f"audio is disabled/absent (audio_mode={audio_mode!r}, audio_present={audio_present!r}) while the spec expects audio",
            evidence={"audio_mode": audio_mode, "audio_present": audio_present, "expected_has_audio": expected_audio, "audio_post_checks": [f"{c.get('id')}:{c.get('status')}" for c in checks if c.get("id") in ("audio_stream", "loudness_lufs", "silence")]},
            suggested_fix="把请求 audio 设为 generate（或正确的 audio_path）并确认 sidecar audio_present=true。",
        )
    if check_status("audio_stream") == "fail":
        add(
            "audio_stream_missing",
            "error",
            "audio",
            "QA audio_stream failed: the rendered file has no usable audio stream",
            evidence={"check": audio_stream_check},
            suggested_fix="确认 audio=generate 且 preset/checkpoint 支持音频；重新渲染并在 QA 里查 audio_stream。",
        )
    lufs = measurements["integrated_lufs"]
    target_lufs = measurements["target_lufs"]
    if target_lufs is None:
        target_lufs = _as_float(extra.get("loudness_target_lufs")) or -16.0
    if lufs is not None and (lufs <= -30.0 or (target_lufs is not None and lufs < target_lufs - 10.0)):
        add(
            "audio_near_silent",
            "error",
            "audio",
            f"audio is effectively silent: integrated loudness {lufs:.1f} LUFS vs target {target_lufs:.1f} LUFS (delta {lufs - target_lufs:+.1f})",
            evidence={
                "integrated_lufs": lufs,
                "target_lufs": target_lufs,
                "delta_lu": round(lufs - target_lufs, 2),
                "true_peak_db": measurements["true_peak_db"],
                "silence_total_s": measurements["silence_total_s"],
                "audio_mode": audio_mode,
                "preset_steps": preset_steps,
                "preset": preset_name,
            },
            suggested_fix="这是配置/提示词层问题，不是换 seed 能修：核对 audio=generate 与音频是否被 preset 静音（低步数/错误预设）；提示词 overall_soundscape/non_diegetic_music/<d> 写清可闻声源；先用手上已知能出声的 preset/提示词对照测一条。",
        )
    if is_nonpass("silence"):
        silence_total = measurements["silence_total_s"]
        severity = "error" if (check_status("silence") == "fail" or (lufs is not None and lufs <= -30.0)) else "warning"
        add(
            "audio_silence_gaps",
            f"{severity}",
            "audio",
            f"QA silence check {check_status('silence')}: silent segments detected"
            + (f" totaling {silence_total:.2f}s" if silence_total is not None else ""),
            evidence={
                "status": check_status("silence"),
                "silence_total_s": silence_total,
                "segments": measurements["silence_segments"][:12],
                "integrated_lufs": lufs,
            },
            suggested_fix="在提示词里把句间/片尾声音写实：声景/音乐全程不断、每拍有可闻 foley（脚步/翅膀/呼吸/环境声），避免只有表情动作；若同时近静音，先查 audio/采样配置。",
        )
    if has_prompt and (audio_related_nonpass or (lufs is not None and lufs <= -30.0)):
        missing_audio_fields = [
            field for field in ("overall_soundscape", "non_diegetic_music") if field.lower() not in prompt_lower
        ]
        if missing_audio_fields:
            add(
                "audio_prompt_missing_cues",
                "error" if qa_failed else "warning",
                "audio",
                "audio is failing/silent and the prompt is missing audio fields: " + ", ".join(missing_audio_fields),
                evidence={"missing_fields": missing_audio_fields, "prompt_chars": len(prompt_text)},
                suggested_fix="补齐 overall_soundscape / non_diegetic_music，明确全程可闻的声景、音乐和台词 <d>。",
            )
        elif not AUDIBLE_CUE_RE.search(prompt_text):
            add(
                "audio_prompt_no_audible_cues",
                "warning",
                "audio",
                "prompt text contains no audible cue words (ambience/music/footsteps/breath/voice...) while audio QA is failing",
                evidence={"prompt_chars": len(prompt_text), "integrated_lufs": lufs},
                suggested_fix="在提示词里加入具体可闻声源（脚步、围巾窸窣、呼吸、音乐/环境声）并确认有声轨。",
            )
    request_audio = str(request_map.get("audio") or request_map.get("audio_mode") or "").strip().lower()
    sidecar_audio = str(sidecar_map.get("audio_mode") or "").strip().lower()
    if request_audio and sidecar_audio and request_audio != sidecar_audio:
        add(
            "audio_mode_mismatch",
            "warning",
            "audio",
            f"request audio mode {request_audio!r} differs from sidecar audio_mode {sidecar_audio!r}",
            evidence={"request_audio": request_audio, "sidecar_audio_mode": sidecar_audio, "audio_present": audio_present},
            suggested_fix="让请求 audio 与 sidecar 记录一致（generate/path/none），确认不是请求被旧配置覆盖。",
        )

    # ---- e) prompt lint -----------------------------------------
    if has_prompt:
        if not prompt_text.strip():
            add(
                "prompt_empty",
                "error",
                "prompt",
                "prompt text is empty",
                evidence={},
                suggested_fix="提供非空提示词（h3-prompt-writing 结构）。",
            )
        else:
            required_fields = prompt_cfg.get("required_fields") or prompt_cfg.get("required_prompt_fields") or DEFAULT_REQUIRED_PROMPT_FIELDS
            missing_fields = [
                str(field)
                for field in required_fields
                if str(field).lower() not in prompt_lower
            ]
            if missing_fields:
                add(
                    "prompt_missing_field",
                    "error" if qa_failed else "warning",
                    "prompt",
                    "prompt is missing required field(s): " + ", ".join(missing_fields),
                    evidence={"missing_fields": missing_fields, "required_fields": list(required_fields)},
                    suggested_fix="补齐 integrated_multimodal_description / overall_soundscape / non_diegetic_music 三个字段。",
                )

            stable_phrases = prompt_cfg.get("required_phrases") or prompt_cfg.get("stable_phrases") or []
            missing_phrases = [
                str(phrase)
                for phrase in stable_phrases
                if str(phrase).lower() not in prompt_lower
            ]
            if missing_phrases:
                add(
                    "prompt_stable_phrase_missing",
                    "error" if (qa_failed and prompt_cfg.get("strict_lint")) else "warning",
                    "prompt",
                    "prompt is missing required stable phrase(s): " + "; ".join(p[:60] for p in missing_phrases),
                    evidence={"missing_phrases": missing_phrases},
                    suggested_fix="把缺失的稳定句（如只出现一个角色/锁首帧/声音固定句）补回提示词。",
                )

            banned_terms = prompt_cfg.get("banned_terms")
            if banned_terms is None:
                banned_terms = DEFAULT_BANNED_TERMS
            if isinstance(banned_terms, str):
                banned_terms = [part.strip() for part in re.split(r"[,;\s]+", banned_terms) if part.strip()]
            hits: list[str] = []
            for term in banned_terms or []:
                term_text = str(term).strip()
                if not term_text:
                    continue
                if re.search(r"(?<!\w)" + re.escape(term_text.lower()) + r"(?!\w)", prompt_lower):
                    hits.append(term_text)
            if hits:
                add(
                    "prompt_banned_term",
                    "warning",
                    "prompt",
                    "prompt contains banned term(s): " + ", ".join(sorted(set(hits))),
                    evidence={"hits": sorted(set(hits))},
                    suggested_fix="移除禁用词（物种/缝线毛毡/睫毛等），改用允许的角色/材质描述。",
                )

            expected_dialogue = bool(
                expected_map.get("dialogue")
                or [
                    event
                    for event in (expected_map.get("audio_events") or [])
                    if isinstance(event, Mapping) and (event.get("text") or event.get("kind") in ("dialogue", "voice"))
                ]
            )
            prompt_mentions_dialogue = bool(
                re.search(r"<d>|</d>|\(\s*S\d+\s*\)|\bsays\b|\bspeaks\b|\bdialogue\b|\bvoiceover\b", prompt_text, re.IGNORECASE)
            )
            require_dialogue_tag = bool(prompt_cfg.get("require_dialogue_tag")) or expected_dialogue
            if (require_dialogue_tag or prompt_mentions_dialogue) and "<d>" not in prompt_lower:
                add(
                    "prompt_missing_dialogue_tag",
                    "error" if (require_dialogue_tag and qa_failed) else "warning",
                    "prompt",
                    "prompt describes dialogue/voice but has no <d>...</d> dialogue tags",
                    evidence={"expected_dialogue": expected_dialogue, "mentions_dialogue": prompt_mentions_dialogue},
                    suggested_fix="把台词写成 <d>[English] ...</d>（或对应语言标签），并让角色台词/声音描述齐全。",
                )

            shot_numbers = [int(match) for match in re.findall(r"\[Shot\s+(\d+)\]", prompt_text, re.IGNORECASE)]
            max_shot = max(shot_numbers) if shot_numbers else 0
            expected_shots = prompt_cfg.get("expected_shots")
            if expected_shots is None:
                spec_shots = expected_map.get("shots")
                if isinstance(spec_shots, Sequence) and not isinstance(spec_shots, (str, bytes)) and spec_shots:
                    expected_shots = len(spec_shots)
            if expected_shots is None and prompt_cfg.get("single_shot"):
                expected_shots = 1
            if expected_shots is not None:
                if int(expected_shots) == 1 and max_shot > 1:
                    add(
                        "prompt_unexpected_multiple_shots",
                        "error" if qa_failed else "warning",
                        "prompt",
                        f"spec expects a single shot (0 cuts) but prompt has [Shot {max_shot}]",
                        evidence={"expected_shots": int(expected_shots), "max_shot_in_prompt": max_shot, "shot_numbers": sorted(set(shot_numbers))},
                        suggested_fix="多镜提示词会引入可见切点，按单镜头 spec 改写为 [Shot 1] 一段（或把 spec/cuts 改成对应镜数）。",
                    )
                elif int(expected_shots) > 0 and max_shot != int(expected_shots):
                    add(
                        "prompt_shot_count_mismatch",
                        "warning",
                        "prompt",
                        f"spec expects {expected_shots} shot(s) but prompt has {max_shot}",
                        evidence={"expected_shots": int(expected_shots), "max_shot_in_prompt": max_shot, "shot_numbers": sorted(set(shot_numbers))},
                        suggested_fix="让提示词的 [Shot N] 数与 spec 的 shots/cuts 一一对应。",
                    )

            if expected_duration is not None and expected_duration > 0:
                try:
                    from app.reviews.q0 import validate_prompt_structure

                    timeline_errors = validate_prompt_structure(
                        prompt_text,
                        required_fields=(),
                        end_seconds=float(expected_duration),
                        tolerance=0.05,
                    )
                except Exception:
                    timeline_errors = []
                if timeline_errors:
                    add(
                        "prompt_timeline_mismatch",
                        "error" if qa_failed else "warning",
                        "prompt",
                        "prompt timeline does not match expected duration "
                        f"{expected_duration:g}s: " + "; ".join(timeline_errors),
                        evidence={"expected_duration_sec": round(float(expected_duration), 4), "errors": timeline_errors},
                        suggested_fix="把提示词里的时间轴/结束秒数对齐 spec 的 duration（frames/24），并同步镜头切点。",
                    )

    # ------------------------------------------------------------------
    # sort / dedupe
    # ------------------------------------------------------------------
    seen: set[tuple[str, str, str]] = set()
    ordered: list[dict[str, Any]] = []
    for item in sorted(
        items,
        key=lambda entry: (
            _SEVERITY_ORDER.get(entry["severity"], 9),
            _AREA_ORDER.get(entry["area"], 9),
            entry["code"],
            entry["message"],
        ),
    ):
        key = (item["code"], item["area"], item["message"])
        if key in seen:
            continue
        seen.add(key)
        ordered.append(item)

    stop_retrying = bool(retry_info["stop_retrying"])
    top = ordered[0] if ordered else None
    if retry_info["stop_reason"] == "green" and not stop_retrying:
        next_step = "none"
    elif retry_info["stop_reason"] == "ratio_only_soft_metric":
        next_step = "ignore_ratio_soft_metric"
    elif retry_info["stop_reason"] == "warn_only_soft_metric":
        next_step = "ignore_warn_only_soft_metric"
    elif stop_retrying:
        next_step = _AREA_NEXT_STEP.get(top["area"], "review_config") if top else "review_config"
    elif retry_info["attempts_evaluated"] > 0:
        next_step = "retry_once_then_diagnose"
    else:
        next_step = _AREA_NEXT_STEP.get(top["area"], "review_config") if top else "none"

    if qa_green and top is None:
        summary = "QA is green and no configuration suspicion was found."
    elif stop_retrying:
        codes = ", ".join(item["code"] for item in ordered[:5]) or "none"
        summary = (
            f"{retry_info['consecutive_failures']} consecutive attempts failed on the same configuration; "
            f"stop retrying and inspect config first ({codes})."
        )
    elif retry_info["stop_reason"] == "warn_only_soft_metric":
        summary = "Latest attempt is WARN-only (no FAIL): warn-only results do not count as failures for stop_retrying."
    elif top is not None:
        summary = f"config suspicion ({len(ordered)} item(s)); top: {top['code']} — {top['message']}"
    else:
        summary = "No configuration suspicion detected."

    outcome = outcome_signature({"checks": checks}) if checks else None
    suggested_next_steps = [item["suggested_fix"] for item in ordered[:6] if item.get("suggested_fix")]
    diagnosis: dict[str, Any] = {
        "schema": DIAGNOSIS_SCHEMA,
        "green": qa_green,
        "stop_retrying": stop_retrying,
        "stop_reason": retry_info["stop_reason"],
        "next_step": next_step,
        "next_step_message": _NEXT_STEP_LABELS.get(next_step, next_step),
        "attempts_evaluated": retry_info["attempts_evaluated"],
        "consecutive_failures": retry_info["consecutive_failures"],
        "warn_only": bool(retry_info.get("warn_only")),
        "warn_nonpass": qa_summary["warn_nonpass"],
        "repeat_threshold": retry_info["repeat_threshold"],
        "attempt_statuses": retry_info["attempts"],
        "config_suspicion": ordered,
        "suspicion_count": len(ordered),
        "hard_failure_count": len(qa_summary["hard_failures"]),
        "hard_failures": qa_summary["hard_failures"],
        "soft_nonpass": qa_summary["ratio_soft"],
        "trigger_ids": qa_summary["trigger_ids"],
        "qa_outcome": outcome,
        "suggested_next_steps": suggested_next_steps,
        "summary": summary,
    }
    return _json_safe(diagnosis)


def diagnose_attempts_only(
    attempts: Sequence[Any] | None,
    *,
    repeat_threshold: int = DEFAULT_STOP_AFTER_FAILURES,
) -> dict[str, Any]:
    """Backward-friendly helper when only attempt histories are available."""

    return diagnose_attempts(attempts, repeat_threshold=repeat_threshold)


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)
