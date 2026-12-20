"""Tela option rules: compatibility table, auto-corrections and downgrade hints.

Pure, dependency-free rules for tela ``0.5.20`` / ``0.5.25`` option
combinations. Facts come from ``scripts/windows/TELA-0.5.20-PROBE.md`` and the
upstream analysis report (``REPORT.md`` P1-3/P1-6, §5 license limits); the
implementation, naming and tests are ours. Unknown CLI/API flags are never
invented here.

Integration points (no I/O, no GPU, no retries, no engine calls):

* :func:`apply_option_rules` — call once before submitting ``POST /v1/videos``
  (or building CLI argv). Returns a corrected deep copy plus a correction log;
  the input mapping is never mutated. Persist ``corrections`` as job events so
  QA can explain *why* an option was not sent.
* :func:`validate_option_conflicts` — pre-submit validation returning blocking
  ``errors``, user-facing ``warnings`` and the auto-correction ``corrections``
  (plus the corrected payload preview).
* :func:`error_text_rules` / :func:`suggest_retry_without` — map engine error
  text to options that should be dropped for a single downgrade retry. The
  scheduler performs (or skips) the retry itself.
* :func:`plan_chained_extras` — latent second pass and pixel upscale cannot
  share one pass; keep the latent pass and defer the pixel upscaler as a
  follow-up task descriptor.

Facts encoded (see ``docs/TELA_RULES_CAPS_PARAMS.md`` for citations):

* Spectral (``on``/``speed``) sampler whitelist: lcm / euler / piflow /
  res_multistep / dpmpp_2m.
* LiteCa step cache sampler whitelist: euler / dpmpp_2m / res_multistep /
  piflow.
* Both speed options conflict with: windowed mode, extend, dub-only, guidance,
  SLG, local redraw/facefix, ControlNet, latent second pass, Remake and
  steps < 10.
* ``video_codec=nvenc`` on non-trim tasks falls back to ``video_codec=auto``
  with ``video_preset=p4`` (engine falls back to libx264 when nvenc is
  unavailable).
* Windowed mode forces ``cfg=1`` and drops ``prompt_neg``; ``cfg <= 1`` drops
  ``guidance`` and ``slg``.
* ControlNet conflicts with local redraw/facefix and windowed mode are
  structured pre-submit errors.
* LoRA/ref paths must be absolute (relative paths produce warnings, or errors
  when ``require_absolute_paths`` is requested).
"""
from __future__ import annotations

import copy
import ntpath
import posixpath
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Option identifiers (wire keys used by build_video_payload / build_render_payload)
# ---------------------------------------------------------------------------
KEY_CFG = "cfg"
KEY_PROMPT_NEG = "prompt_neg"
KEY_GUIDANCE = "guidance"
KEY_SLG = "slg"
KEY_SAMPLER = "sampler"
KEY_STEPS = "steps"
KEY_SPECTRAL = "spectral"
KEY_STEP_CACHE = "step_cache"
KEY_LITECA = "liteca"
KEY_VIDEO_CODEC = "video_codec"
KEY_VIDEO_PRESET = "video_preset"
KEY_WINDOW_FRAMES = "window_frames"
KEY_FIRST_FRAME = "first_frame"

# ---------------------------------------------------------------------------
# Facts: sampler whitelists and incompatible modes (REPORT.md P1-3)
# ---------------------------------------------------------------------------
SPECTRAL_SAMPLERS: tuple[str, ...] = ("lcm", "euler", "piflow", "res_multistep", "dpmpp_2m")
LITECA_SAMPLERS: tuple[str, ...] = ("euler", "dpmpp_2m", "res_multistep", "piflow")
SPEED_MIN_STEPS = 10

SPEED_CONFLICTS: tuple[str, ...] = (
    "windowed",
    "extend",
    "dub",
    "remake",
    "guidance",
    "slg",
    "facefix",
    "local_redraw",
    "controlnet",
    "latent_second_pass",
    "steps_below_min",
)

NVENC_VALUES: tuple[str, ...] = ("nvenc", "h264_nvenc", "hevc_nvenc")
NVENC_FALLBACK_CODEC = "auto"
NVENC_FALLBACK_PRESET = "p4"
NVENC_FEATURE_KEYS: tuple[str, ...] = ("nvenc", "h264_nvenc", "video_codec_nvenc")
TRIM_TASK_KINDS: frozenset[str] = frozenset(
    {"trim", "cut", "crop", "trim_tail", "reencode", "reencode_tail", "crop_tail"}
)

LATENT_UPSCALER_KEYS: tuple[str, ...] = ("latent_upscaler", "latent_upscale", "second_pass")
PIXEL_UPSCALER_KEYS: tuple[str, ...] = ("upscaler", "pixel_upscaler", "pixel_upscale")

STEP_CACHE_ALIASES: tuple[str, ...] = (KEY_STEP_CACHE, KEY_LITECA)

# Correction actions / severities (stable strings for job events).
ACTION_DROP = "drop"
ACTION_REWRITE = "rewrite"
ACTION_DEFER = "defer"
SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"

_DISABLED_STRINGS = frozenset({"", "off", "none", "false", "no", "0", "disable", "disabled"})


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OptionRule:
    """Declarative option rule entry (table data, not executable code)."""

    name: str
    option: str
    aliases: tuple[str, ...] = ()
    enabled_values: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    samplers: tuple[str, ...] = ()
    min_steps: int | None = None
    auto_drop: bool = True
    retry_without: bool = True
    log_code: str = ""
    reason: str = ""

    def option_keys(self) -> tuple[str, ...]:
        return (self.option, *self.aliases)


SPECTRAL_RULE = OptionRule(
    name="spectral",
    option=KEY_SPECTRAL,
    enabled_values=("on", "speed", "true", "yes"),
    requires=("spectral",),
    conflicts=SPEED_CONFLICTS,
    samplers=SPECTRAL_SAMPLERS,
    min_steps=SPEED_MIN_STEPS,
    auto_drop=True,
    retry_without=True,
    log_code="spectral_dropped",
    reason="Spectral acceleration needs its sampler whitelist and none of the incompatible modes",
)

STEP_CACHE_RULE = OptionRule(
    name="step_cache",
    option=KEY_STEP_CACHE,
    aliases=(KEY_LITECA,),
    enabled_values=("liteca", "on", "true", "yes"),
    requires=("step_cache", "liteca"),
    conflicts=SPEED_CONFLICTS,
    samplers=LITECA_SAMPLERS,
    min_steps=SPEED_MIN_STEPS,
    auto_drop=True,
    retry_without=True,
    log_code="step_cache_dropped",
    reason="LiteCa step cache needs its sampler whitelist and none of the incompatible modes",
)

NVENC_RULE = OptionRule(
    name="nvenc",
    option=KEY_VIDEO_CODEC,
    enabled_values=NVENC_VALUES,
    requires=NVENC_FEATURE_KEYS,
    auto_drop=False,
    retry_without=True,
    log_code="nvenc_fallback",
    reason="nvenc is only attempted on trim tasks; otherwise fall back to video_codec=auto + video_preset=p4",
)

DROP_RULES: tuple[OptionRule, ...] = (SPECTRAL_RULE, STEP_CACHE_RULE)
OPTION_RULES: tuple[OptionRule, ...] = (*DROP_RULES, NVENC_RULE)


@dataclass(frozen=True)
class CorrectionLogEntry:
    """One automatic drop/rewrite/defer decision, explainable by QA."""

    option: str
    action: str
    rule: str
    reason: str
    severity: str = SEVERITY_INFO
    before: Any = None
    after: Any = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationIssue:
    """User-facing validation problem (error blocks submission, warning does not)."""

    code: str
    message: str
    option: str | None = None
    severity: str = SEVERITY_ERROR
    rule: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "option": self.option,
            "severity": self.severity,
            "rule": self.rule,
        }


@dataclass(frozen=True)
class RelativePathFinding:
    """A LoRA/ref/media option value that is not an absolute path."""

    option: str
    value: str
    path: str
    message: str
    severity: str = SEVERITY_WARNING

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationResult:
    errors: tuple[ValidationIssue, ...] = ()
    warnings: tuple[ValidationIssue, ...] = ()
    corrections: tuple[CorrectionLogEntry, ...] = ()
    notes: tuple[str, ...] = ()
    payload: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": [issue.to_dict() for issue in self.errors],
            "warnings": [issue.to_dict() for issue in self.warnings],
            "corrections": [entry.to_dict() for entry in self.corrections],
            "notes": list(self.notes),
            "payload": dict(self.payload),
        }


@dataclass(frozen=True)
class RuleContext:
    """Job context used to evaluate option rules.

    ``features`` describes job-level features/modes (``extend``, ``dub``,
    ``remake``, ``guidance``, ``slg``, ``facefix``, ``local_redraw``,
    ``controlnet``, ``latent_second_pass``, ``windowed``, ``chain``...).
    ``capabilities`` carries engine capability flags probed elsewhere
    (``spectral``, ``step_cache``/``liteca``, ``nvenc``); values may be
    ``True`` / ``False`` / ``None`` / ``"unknown"``. ``params`` holds extra
    knobs: ``require_absolute_paths`` (bool), ``task_kind`` (str),
    ``trim_only`` (bool), ``windowed`` (bool), ``retry_downgrade_used`` (bool).
    """

    mode: str = "video"
    features: Mapping[str, Any] = field(default_factory=dict)
    capabilities: Mapping[str, Any] = field(default_factory=dict)
    windowed: bool = False
    cfg: float | None = None
    sampler: str | None = None
    window_cfg: Mapping[str, Any] = field(default_factory=dict)
    params: Mapping[str, Any] = field(default_factory=dict)
    steps: int | None = None
    chain: bool = False
    task_kind: str = "render"


# ---------------------------------------------------------------------------
# Small coercion helpers
# ---------------------------------------------------------------------------
def _is_enabled(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value.strip().lower() not in _DISABLED_STRINGS
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    if number != int(number):
        return None
    return int(number)


def _as_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _positive(value: Any) -> bool:
    number = _as_float(value)
    return number is not None and number > 0


def _flag_value(value: Any) -> bool | None:
    """Coerce a tri-state feature/capability value to True / False / None."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, Mapping) and "value" in value:
        return _flag_value(value.get("value"))
    enum_value = getattr(value, "value", None)
    if enum_value is not None and enum_value is not value:
        return _flag_value(enum_value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"yes", "true", "on", "1", "available", "supported"}:
            return True
        if lowered in {"no", "false", "off", "0", "unavailable", "unsupported"}:
            return False
    return None


def _feature_enabled(features: Mapping[str, Any] | None, keys: tuple[str, ...]) -> bool:
    if not features:
        return False
    return any(key in features and _is_enabled(features[key]) for key in keys)


def _capability_state(capabilities: Mapping[str, Any] | None, keys: tuple[str, ...]) -> bool | None:
    """True if any alias is True, False if all known aliases are False, else None."""
    if not capabilities:
        return None
    states = [_flag_value(capabilities[key]) for key in keys if key in capabilities]
    if any(state is True for state in states):
        return True
    if states and all(state is False for state in states):
        return False
    return None


def _option_enabled(rule: OptionRule, value: Any) -> bool:
    if not _is_enabled(value):
        return False
    if rule.enabled_values and isinstance(value, str):
        return value.strip().lower() in rule.enabled_values
    return True


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------
def _is_windowed(payload: Mapping[str, Any], context: RuleContext) -> bool:
    mode = (context.mode or "").strip().lower()
    if context.windowed or mode == "windowed":
        return True
    if _positive(payload.get(KEY_WINDOW_FRAMES)):
        return True
    window_cfg = context.window_cfg or {}
    if _positive(window_cfg.get(KEY_WINDOW_FRAMES)):
        return True
    if _feature_enabled(context.features, ("windowed", "window")):
        return True
    return bool(_is_enabled((context.params or {}).get("windowed")))


def _collect_conflicts(
    payload: Mapping[str, Any],
    context: RuleContext,
    effective_steps: int | None,
) -> dict[str, str]:
    """Return ``{conflict_token: human detail}`` for the current attempt."""
    conflicts: dict[str, str] = {}
    mode = (context.mode or "video").strip().lower()
    features = context.features or {}
    params = context.params or {}

    if _is_windowed(payload, context):
        conflicts["windowed"] = "windowed mode (patch-based MultiDiffusion) is requested"
    if (
        mode in {"extend", "continuation", "extend_video"}
        or _is_enabled(payload.get("extend"))
        or _feature_enabled(features, ("extend", "continuation"))
    ):
        conflicts["extend"] = "extend/continuation task is requested"
    if mode == "dub" or _is_enabled(payload.get("dub")) or _feature_enabled(features, ("dub", "audio_only")):
        conflicts["dub"] = "dub-only (audio-only) task is requested"
    if mode == "remake" or _is_enabled(payload.get("remake")) or _feature_enabled(features, ("remake",)):
        conflicts["remake"] = "Remake mode is requested"
    if _is_enabled(payload.get(KEY_GUIDANCE)) or _feature_enabled(features, ("guidance",)):
        conflicts["guidance"] = "guidance is requested"
    if _is_enabled(payload.get(KEY_SLG)) or _feature_enabled(features, ("slg",)):
        conflicts["slg"] = "SLG is requested"
    if _is_enabled(payload.get("facefix")) or mode == "facefix" or _feature_enabled(features, ("facefix",)):
        conflicts["facefix"] = "facefix is requested"
    if (
        mode in {"inpaint", "repaint", "local_redraw", "redraw", "inpaint_video"}
        or _is_enabled(payload.get("local_redraw"))
        or _is_enabled(payload.get("mask"))
        or _feature_enabled(features, ("local_redraw", "inpaint", "repaint", "mask"))
    ):
        conflicts["local_redraw"] = "local redraw/inpaint is requested"
    if _is_enabled(payload.get("controlnet")) or _feature_enabled(features, ("controlnet",)):
        conflicts["controlnet"] = "ControlNet is requested"
    if _has_latent_upscaler(payload) or _feature_enabled(features, ("latent_second_pass", *LATENT_UPSCALER_KEYS)):
        conflicts["latent_second_pass"] = "latent second pass is requested"
    if effective_steps is not None and effective_steps < SPEED_MIN_STEPS:
        conflicts["steps_below_min"] = f"steps={effective_steps} is below {SPEED_MIN_STEPS}"
    # ``params`` can carry a fallback mode hint when the caller keeps it out of payload.
    params_mode = _as_str(params.get("mode"))
    if params_mode:
        lowered = params_mode.lower()
        if lowered in {"extend", "continuation", "extend_video"} and "extend" not in conflicts:
            conflicts["extend"] = "params.mode indicates extend"
        if lowered == "dub" and "dub" not in conflicts:
            conflicts["dub"] = "params.mode indicates dub"
        if lowered == "remake" and "remake" not in conflicts:
            conflicts["remake"] = "params.mode indicates remake"
        if lowered in {"inpaint", "repaint", "local_redraw", "redraw"} and "local_redraw" not in conflicts:
            conflicts["local_redraw"] = "params.mode indicates local redraw"
    return conflicts


def _has_latent_upscaler(payload: Mapping[str, Any]) -> bool:
    return any(_is_enabled(payload.get(key)) for key in LATENT_UPSCALER_KEYS)


def _has_pixel_upscaler(payload: Mapping[str, Any]) -> bool:
    return any(_is_enabled(payload.get(key)) for key in PIXEL_UPSCALER_KEYS)


def _effective_cfg(payload: Mapping[str, Any], context: RuleContext) -> float | None:
    if KEY_CFG in payload:
        return _as_float(payload.get(KEY_CFG))
    return _as_float(context.cfg)


def _effective_sampler(payload: Mapping[str, Any], context: RuleContext) -> str | None:
    raw = payload.get(KEY_SAMPLER) if KEY_SAMPLER in payload else context.sampler
    return _as_str(raw)


def _effective_steps(payload: Mapping[str, Any], context: RuleContext) -> int | None:
    if KEY_STEPS in payload:
        return _as_int(payload.get(KEY_STEPS))
    return _as_int(context.steps)


def _task_kind(context: RuleContext) -> str:
    params = context.params or {}
    raw = context.task_kind or _as_str(params.get("task_kind")) or "render"
    return raw.strip().lower()


# ---------------------------------------------------------------------------
# Path handling (absolute paths for LoRA / refs / media options)
# ---------------------------------------------------------------------------
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_LORA_SPEC_RE = re.compile(
    r"^(?P<path>.+?)(?::(?P<strength>-?\d+(?:\.\d+)?))?(?::(?P<mode>fold|branch|ref))?$"
)
_MEDIA_MODE_VALUES = frozenset({"none", "generate", "forced", "off", "auto"})


def is_absolute_path(value: str) -> bool:
    """Platform-aware absolute check (POSIX root, Windows drive or UNC)."""
    if not isinstance(value, str) or not value:
        return False
    stripped = value.strip()
    if stripped.startswith("/") or stripped.startswith("\\\\"):
        return True
    return bool(_WINDOWS_DRIVE_RE.match(stripped))


def normalize_absolute_path(value: str) -> str:
    """Lexically normalise an absolute path without touching the filesystem."""
    stripped = value.strip()
    if not stripped or not is_absolute_path(stripped):
        return stripped
    if _WINDOWS_DRIVE_RE.match(stripped) or stripped.startswith("\\\\"):
        return ntpath.normpath(stripped)
    return posixpath.normpath(stripped)


def _split_on_non_drive_colon(spec: str) -> tuple[str, str]:
    """Split ``path:suffix`` without breaking a Windows drive colon."""
    start = 2 if _WINDOWS_DRIVE_RE.match(spec) else 0
    idx = spec.find(":", start)
    if idx == -1:
        return spec, ""
    return spec[:idx], spec[idx:]


def _split_lora_spec(spec: str) -> tuple[str, str]:
    match = _LORA_SPEC_RE.match(spec)
    if not match:
        return spec, ""
    path = match.group("path")
    suffix = spec[len(path) :]
    return path, suffix


def _iter_path_specs(payload: Mapping[str, Any]):
    """Yield ``(option, entry_index, path, suffix, setter)`` for path options."""
    def _inline(value: str) -> bool:
        # Inline data URIs / persisted ref tokens are not filesystem paths.
        stripped = value.lstrip()
        return stripped.startswith("data:") or stripped.startswith("refstore://")

    # LoRA entries: list[str] ("path[:strength[:mode]]") or dicts/lists.
    lora = payload.get("lora")
    if isinstance(lora, str):
        if not _inline(lora):
            path, suffix = _split_lora_spec(lora)
            yield "lora", None, path, suffix
    elif isinstance(lora, (list, tuple)):
        for idx, entry in enumerate(lora):
            if isinstance(entry, str):
                if not _inline(entry):
                    path, suffix = _split_lora_spec(entry)
                    yield "lora", idx, path, suffix
            elif isinstance(entry, Mapping):
                for key in ("path", "file", "name"):
                    value = entry.get(key)
                    if isinstance(value, str):
                        if not _inline(value):
                            path, suffix = _split_lora_spec(value)
                            yield f"lora[{idx}].{key}", idx, path, suffix
                        break
            elif isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
                if not _inline(entry[0]):
                    path, suffix = _split_lora_spec(entry[0])
                    yield f"lora[{idx}][0]", idx, path, suffix
    # Reference media: refs/ref may be a string or list of "path[:size]" specs.
    for option in ("refs", "ref"):
        ref_value = payload.get(option)
        if isinstance(ref_value, str):
            if not _inline(ref_value):
                path, suffix = _split_on_non_drive_colon(ref_value)
                yield option, None, path, suffix
        elif isinstance(ref_value, (list, tuple)):
            for idx, entry in enumerate(ref_value):
                if isinstance(entry, str):
                    if not _inline(entry):
                        path, suffix = _split_on_non_drive_colon(entry)
                        yield option, idx, path, suffix
    # Scalar path options (may carry "path[:...]" suffixes).
    for option in (
        "first_frame",
        "last_frame",
        "controlnet",
        "mask",
        "dub",
        "audio",
        "refmod",
        "upscaler",
    ):
        value = payload.get(option)
        if not isinstance(value, str) or not value.strip():
            continue
        if _inline(value):
            continue
        if option == "audio" and value.strip().lower() in _MEDIA_MODE_VALUES:
            continue
        if option in ("refmod", "upscaler") and "/" not in value and "\\" not in value and "." not in value:
            # Refmod/upscaler can be a preset or scale name rather than a path.
            continue
        path, suffix = _split_on_non_drive_colon(value)
        yield option, None, path, suffix


def _replace_path_spec(payload: dict[str, Any], option: str, index: int | None, new_spec: str) -> None:
    if option == "lora":
        if index is None:
            payload["lora"] = new_spec
        else:
            updated = list(payload["lora"])
            updated[index] = new_spec
            payload["lora"] = updated
        return
    if option.startswith("lora[") and index is not None:
        updated = list(payload["lora"])
        entry = updated[index]
        if isinstance(entry, Mapping):
            for key in ("path", "file", "name"):
                if isinstance(entry.get(key), str):
                    updated[index] = {**entry, key: new_spec}
                    break
        elif isinstance(entry, (list, tuple)):
            rest = list(entry[1:])
            updated[index] = [new_spec, *rest]
        payload["lora"] = updated
        return
    if option in ("refs", "ref"):
        if index is None:
            payload[option] = new_spec
        else:
            updated = list(payload[option])
            updated[index] = new_spec
            payload[option] = updated
        return
    payload[option] = new_spec


def _normalize_paths_inplace(
    payload: dict[str, Any],
    corrections: list[CorrectionLogEntry],
    notes: list[str],
) -> list[RelativePathFinding]:
    findings: list[RelativePathFinding] = []
    for option, index, path, suffix in list(_iter_path_specs(payload)):
        stripped = path.strip()
        if not stripped:
            continue
        if is_absolute_path(stripped):
            normalized = normalize_absolute_path(stripped)
            if normalized != path:
                _replace_path_spec(payload, option, index, f"{normalized}{suffix}")
                corrections.append(
                    CorrectionLogEntry(
                        option=option,
                        action=ACTION_REWRITE,
                        rule="paths.normalize",
                        reason="normalised absolute media path lexically",
                        severity=SEVERITY_INFO,
                        before=f"{path}{suffix}",
                        after=f"{normalized}{suffix}",
                    )
                )
                notes.append(f"{option}: normalised absolute path to {normalized}")
            continue
        message = (
            f"{option} path {stripped!r} is relative; pass an absolute path because tela resolves "
            "LoRA/ref/model names against its own model directory"
        )
        findings.append(RelativePathFinding(option=option, value=f"{path}{suffix}", path=stripped, message=message))
        notes.append(message)
    return findings


def find_relative_paths(payload: Mapping[str, Any]) -> tuple[RelativePathFinding, ...]:
    """Return relative-path findings without mutating ``payload``."""
    findings: list[RelativePathFinding] = []
    for option, _index, path, suffix in _iter_path_specs(payload):
        stripped = path.strip()
        if not stripped or is_absolute_path(stripped):
            continue
        message = (
            f"{option} path {stripped!r} is relative; pass an absolute path because tela resolves "
            "LoRA/ref/model names against its own model directory"
        )
        findings.append(RelativePathFinding(option=option, value=f"{path}{suffix}", path=stripped, message=message))
    return tuple(findings)


def normalize_option_paths(
    payload: Mapping[str, Any],
) -> tuple[dict[str, Any], tuple[CorrectionLogEntry, ...], tuple[RelativePathFinding, ...]]:
    """Deep-copy ``payload``, normalise absolute media paths and report relative ones."""
    working = copy.deepcopy(dict(payload or {}))
    corrections: list[CorrectionLogEntry] = []
    notes: list[str] = []
    findings = _normalize_paths_inplace(working, corrections, notes)
    return working, tuple(corrections), tuple(findings)


# ---------------------------------------------------------------------------
# Rule application
# ---------------------------------------------------------------------------
def _remove_option_keys(payload: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    removed: dict[str, Any] = {}
    for key in keys:
        if key in payload:
            removed[key] = payload.pop(key)
    return removed


def _drop_speed_option(
    payload: dict[str, Any],
    rule: OptionRule,
    context: RuleContext,
    conflicts: Mapping[str, str],
    effective_sampler: str | None,
    effective_steps: int | None,
    corrections: list[CorrectionLogEntry],
    notes: list[str],
) -> None:
    present_keys = [key for key in rule.option_keys() if key in payload and _option_enabled(rule, payload.get(key))]
    if not present_keys:
        return

    capability = _capability_state(context.capabilities, rule.requires)
    reason_code: str | None = None
    detail = ""

    if capability is False:
        reason_code = "capability_unavailable"
        detail = f"engine capability {rule.requires!r} is unavailable"
    else:
        for token in rule.conflicts:
            if token in conflicts:
                reason_code = token if token != "steps_below_min" else "steps_below_min"
                if token == "steps_below_min":
                    # Use the rule's min_steps when available for clearer detail.
                    min_steps = rule.min_steps if rule.min_steps is not None else SPEED_MIN_STEPS
                    detail = f"steps={effective_steps} is below {min_steps}"
                else:
                    detail = conflicts[token]
                break
        if reason_code is None and rule.samplers and effective_sampler is not None:
            allowed = {name.lower() for name in rule.samplers}
            if effective_sampler.lower() not in allowed:
                reason_code = "sampler_not_allowed"
                detail = f"sampler {effective_sampler!r} is not in the {rule.name} whitelist {list(rule.samplers)}"
        if reason_code is None and rule.min_steps is not None and effective_steps is not None:
            if effective_steps < rule.min_steps:
                reason_code = "steps_below_min"
                detail = f"steps={effective_steps} is below {rule.min_steps}"
        if reason_code is None and rule.samplers and effective_sampler is None:
            notes.append(f"{rule.name}: sampler is unknown; {rule.name} whitelist was not checked")
        if reason_code is None and capability is None:
            notes.append(f"{rule.name}: capability is unknown; option left enabled")

    if reason_code is None:
        notes.append(f"{rule.name}: allowed (sampler={effective_sampler}, steps={effective_steps})")
        return

    before = {key: payload.get(key) for key in present_keys}
    _remove_option_keys(payload, rule.option_keys())
    corrections.append(
        CorrectionLogEntry(
            option=rule.option,
            action=ACTION_DROP,
            rule=f"{rule.name}.{reason_code}",
            reason=f"{rule.reason}: {detail}",
            severity=SEVERITY_WARNING,
            before=before if len(before) > 1 else before[present_keys[0]],
            after=None,
        )
    )
    notes.append(f"{rule.name}: dropped ({reason_code}: {detail})")


def _apply_nvenc_rule(
    payload: dict[str, Any],
    context: RuleContext,
    corrections: list[CorrectionLogEntry],
    notes: list[str],
) -> None:
    value = payload.get(KEY_VIDEO_CODEC)
    if not isinstance(value, str) or value.strip().lower() not in NVENC_VALUES:
        return
    capability = _capability_state(context.capabilities, NVENC_RULE.requires)
    task_kind = _task_kind(context)
    is_trim = task_kind in TRIM_TASK_KINDS or bool(_is_enabled((context.params or {}).get("trim_only")))

    reason_code: str | None = None
    if capability is False:
        reason_code = "capability_unavailable"
        detail = "engine capability nvenc is unavailable"
    elif not is_trim:
        reason_code = "non_trim_task"
        detail = f"task_kind={task_kind!r} is not a trim/crop task"
    else:
        if capability is None:
            notes.append("nvenc: capability is unknown; trim task keeps video_codec=nvenc")
        else:
            notes.append("nvenc: kept on trim task")
        return

    before_codec = value
    payload[KEY_VIDEO_CODEC] = NVENC_FALLBACK_CODEC
    corrections.append(
        CorrectionLogEntry(
            option=KEY_VIDEO_CODEC,
            action=ACTION_REWRITE,
            rule=f"nvenc_fallback.{reason_code}",
            reason=(
                f"{NVENC_RULE.reason}: {detail}; the engine falls back to libx264 when nvenc is not usable"
            ),
            severity=SEVERITY_WARNING,
            before=before_codec,
            after=NVENC_FALLBACK_CODEC,
        )
    )
    before_preset = payload.get(KEY_VIDEO_PRESET)
    if before_preset != NVENC_FALLBACK_PRESET:
        payload[KEY_VIDEO_PRESET] = NVENC_FALLBACK_PRESET
        corrections.append(
            CorrectionLogEntry(
                option=KEY_VIDEO_PRESET,
                action=ACTION_REWRITE,
                rule=f"nvenc_fallback.{reason_code}",
                reason=f"paired with nvenc fallback: use safe preset {NVENC_FALLBACK_PRESET}",
                severity=SEVERITY_WARNING,
                before=before_preset,
                after=NVENC_FALLBACK_PRESET,
            )
        )
    notes.append(f"nvenc: fell back to video_codec={NVENC_FALLBACK_CODEC}, video_preset={NVENC_FALLBACK_PRESET}")


def _apply_windowed_rules(
    payload: dict[str, Any],
    context: RuleContext,
    corrections: list[CorrectionLogEntry],
    notes: list[str],
) -> None:
    if not _is_windowed(payload, context):
        return
    payload_cfg = payload.get(KEY_CFG)
    payload_cfg_num = _as_float(payload_cfg) if KEY_CFG in payload else None
    context_cfg_num = _as_float(context.cfg)

    if KEY_CFG in payload:
        if payload_cfg_num != 1.0:
            payload[KEY_CFG] = 1
            corrections.append(
                CorrectionLogEntry(
                    option=KEY_CFG,
                    action=ACTION_REWRITE,
                    rule="windowed.cfg_forced",
                    reason="windowed mode (MultiDiffusion) only supports cfg=1; forced cfg=1",
                    severity=SEVERITY_WARNING,
                    before=payload_cfg,
                    after=1,
                )
            )
            notes.append("windowed: cfg forced to 1")
        else:
            payload[KEY_CFG] = 1
            notes.append("windowed: cfg already 1")
    else:
        if context_cfg_num is None or context_cfg_num != 1.0:
            payload[KEY_CFG] = 1
            corrections.append(
                CorrectionLogEntry(
                    option=KEY_CFG,
                    action=ACTION_REWRITE,
                    rule="windowed.cfg_forced",
                    reason="windowed mode (MultiDiffusion) only supports cfg=1; forced cfg=1",
                    severity=SEVERITY_WARNING,
                    before=context.cfg,
                    after=1,
                )
            )
            notes.append("windowed: cfg forced to 1")
        else:
            payload[KEY_CFG] = 1
            notes.append("windowed: cfg already 1")

    if KEY_PROMPT_NEG in payload and _is_enabled(payload.get(KEY_PROMPT_NEG)):
        before = payload.pop(KEY_PROMPT_NEG)
        corrections.append(
            CorrectionLogEntry(
                option=KEY_PROMPT_NEG,
                action=ACTION_DROP,
                rule="windowed.prompt_neg_dropped",
                reason="windowed mode forces cfg=1; negative prompt is dropped with CFG disabled",
                severity=SEVERITY_WARNING,
                before=before,
                after=None,
            )
        )
        notes.append("windowed: prompt_neg dropped")


def _apply_low_cfg_rules(
    payload: dict[str, Any],
    context: RuleContext,
    corrections: list[CorrectionLogEntry],
    notes: list[str],
) -> None:
    cfg = _effective_cfg(payload, context)
    if cfg is None or cfg > 1.0:
        return
    for key, label in ((KEY_GUIDANCE, "guidance"), (KEY_SLG, "slg")):
        if key in payload and _is_enabled(payload.get(key)):
            before = payload.pop(key)
            corrections.append(
                CorrectionLogEntry(
                    option=key,
                    action=ACTION_DROP,
                    rule=f"cfg_le_one.{label}_dropped",
                    reason=f"{label} requires cfg>1 (effective cfg={cfg:g}); dropped automatically",
                    severity=SEVERITY_WARNING,
                    before=before,
                    after=None,
                )
            )
            notes.append(f"cfg<=1: {label} dropped (cfg={cfg:g})")


def apply_option_rules(
    base_payload: Mapping[str, Any] | None,
    context: RuleContext | None = None,
) -> tuple[dict[str, Any], tuple[CorrectionLogEntry, ...], tuple[str, ...]]:
    """Apply auto-corrections to a deep copy of ``base_payload``.

    Returns ``(payload, corrections, notes)``. The input mapping and nested
    values are never modified. Every automatic drop/rewrite/defer is recorded
    in ``corrections`` (``CorrectionLogEntry``), and ``notes`` carries short
    human-readable explanations for logs.
    """
    if base_payload is not None and not isinstance(base_payload, Mapping):
        raise TypeError("base_payload must be a mapping")
    ctx = context or RuleContext()
    payload: dict[str, Any] = copy.deepcopy(dict(base_payload or {}))
    corrections: list[CorrectionLogEntry] = []
    notes: list[str] = []

    # 1. Windowed constraints (CFG forced to 1, prompt_neg dropped).
    _apply_windowed_rules(payload, ctx, corrections, notes)

    # 2. CFG<=1 drops guidance/SLG.
    _apply_low_cfg_rules(payload, ctx, corrections, notes)

    # 3. Speed options (Spectral / LiteCa) against sampler whitelist & conflicts.
    effective_cfg = _effective_cfg(payload, ctx)
    effective_sampler = _effective_sampler(payload, ctx)
    effective_steps = _effective_steps(payload, ctx)
    conflicts = _collect_conflicts(payload, ctx, effective_steps)
    for rule in DROP_RULES:
        _drop_speed_option(
            payload,
            rule,
            ctx,
            conflicts,
            effective_sampler,
            effective_steps,
            corrections,
            notes,
        )

    # 4. nvenc fallback for non-trim tasks (or unavailable nvenc capability).
    _apply_nvenc_rule(payload, ctx, corrections, notes)

    # 5. Path normalisation / relative path notes.
    _normalize_paths_inplace(payload, corrections, notes)

    # 6. Extra notes: cfg value observed for auditability (no mutation).
    if effective_cfg is not None and not _is_windowed(payload, ctx):
        notes.append(f"cfg={effective_cfg:g}")
    return payload, tuple(corrections), tuple(notes)


# ---------------------------------------------------------------------------
# Pre-submit validation
# ---------------------------------------------------------------------------
def validate_option_conflicts(
    payload: Mapping[str, Any] | None,
    context: RuleContext | None = None,
) -> ValidationResult:
    """Validate option combinations before submission.

    Blocking errors: ControlNet with windowed mode or local redraw/facefix;
    relative media paths when ``context.params["require_absolute_paths"]`` is
    truthy. Auto-fixable issues are applied through :func:`apply_option_rules`
    and reported both as corrections (log) and warnings (user-facing).
    """
    if payload is not None and not isinstance(payload, Mapping):
        raise TypeError("payload must be a mapping")
    ctx = context or RuleContext()
    corrected, corrections, notes = apply_option_rules(payload, ctx)
    all_notes = list(notes)
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    effective_steps = _effective_steps(corrected, ctx)
    conflicts = _collect_conflicts(corrected, ctx, effective_steps)

    # Hard conflict 1: ControlNet vs windowed mode.
    if "controlnet" in conflicts and "windowed" in conflicts:
        errors.append(
            ValidationIssue(
                code="controlnet_windowed_conflict",
                message="ControlNet cannot be combined with windowed mode (render_windowed rejects --controlnet)",
                option="controlnet",
                severity=SEVERITY_ERROR,
                rule="controlnet.windowed",
            )
        )
    # Hard conflict 2: ControlNet vs local redraw / facefix.
    if "controlnet" in conflicts and ("local_redraw" in conflicts or "facefix" in conflicts):
        tokens = [token for token in ("local_redraw", "facefix") if token in conflicts]
        errors.append(
            ValidationIssue(
                code="controlnet_local_redraw_conflict",
                message=(
                    "ControlNet cannot be combined with local redraw/facefix "
                    f"({', '.join(tokens)}); choose one conditioning mode"
                ),
                option="controlnet",
                severity=SEVERITY_ERROR,
                rule="controlnet.local_redraw",
            )
        )

    # Relative paths: warnings by default, errors when strict.
    strict_paths = bool(_is_enabled((ctx.params or {}).get("require_absolute_paths")))
    findings = find_relative_paths(corrected)
    for finding in findings:
        issue = ValidationIssue(
            code="relative_path",
            message=finding.message,
            option=finding.option,
            severity=SEVERITY_ERROR if strict_paths else SEVERITY_WARNING,
            rule="paths.relative",
        )
        if strict_paths:
            errors.append(issue)
        else:
            warnings.append(issue)

    # Chained extras: latent second pass + pixel upscale cannot share one pass.
    if _has_latent_upscaler(corrected) and _has_pixel_upscaler(corrected):
        warnings.append(
            ValidationIssue(
                code="chained_extras_split_required",
                message=(
                    "latent second pass and pixel upscaler cannot run in the same pass; "
                    "plan_chained_extras() keeps the latent pass and defers the pixel upscaler"
                ),
                option="upscaler",
                severity=SEVERITY_WARNING,
                rule="chained_extras.follow_up",
            )
        )

    # Mirror auto-corrections as user-facing warnings (never silently dropped).
    for entry in corrections:
        if entry.severity not in (SEVERITY_WARNING, SEVERITY_ERROR):
            continue
        warnings.append(
            ValidationIssue(
                code=entry.rule,
                message=entry.reason,
                option=entry.option,
                severity=SEVERITY_WARNING,
                rule=entry.rule,
            )
        )

    all_notes.append(
        f"validation: errors={len(errors)} warnings={len(warnings)} corrections={len(corrections)}"
    )
    return ValidationResult(
        errors=tuple(errors),
        warnings=tuple(warnings),
        corrections=corrections,
        notes=tuple(all_notes),
        payload=corrected,
    )


# ---------------------------------------------------------------------------
# Failure downgrade suggestions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ErrorTextRule:
    """Error-text pattern -> options that can be dropped for one retry."""

    code: str
    pattern: str
    options: tuple[str, ...]
    reason: str

    @property
    def regex(self) -> re.Pattern[str]:
        return re.compile(self.pattern, re.IGNORECASE)


ERROR_TEXT_RULES: tuple[ErrorTextRule, ...] = (
    ErrorTextRule(
        code="spectral",
        pattern=r"spectral",
        options=(KEY_SPECTRAL,),
        reason="engine error mentions Spectral acceleration",
    ),
    ErrorTextRule(
        code="step_cache",
        pattern=r"step[\s._-]?cache|liteca",
        options=(KEY_STEP_CACHE,),
        reason="engine error mentions LiteCa step cache",
    ),
    ErrorTextRule(
        code="nvenc",
        pattern=r"nvenc|h264_nvenc|hevc_nvenc",
        options=(KEY_VIDEO_CODEC, KEY_VIDEO_PRESET),
        reason="engine error mentions nvenc",
    ),
    ErrorTextRule(
        code="video_codec",
        pattern=r"video[\s_-]?codec",
        options=(KEY_VIDEO_CODEC,),
        reason="engine error mentions video_codec",
    ),
    ErrorTextRule(
        code="video_preset",
        pattern=r"video[\s_-]?preset",
        options=(KEY_VIDEO_PRESET,),
        reason="engine error mentions video_preset",
    ),
)

_OPTION_ALIASES: Mapping[str, tuple[str, ...]] = {
    KEY_STEP_CACHE: STEP_CACHE_ALIASES,
}

_CHAIN_FIRST_FRAME_RE = re.compile(r"first[\s_-]?frame|chain", re.IGNORECASE)


def error_text_rules(text: str) -> list[str]:
    """Return canonical option keys suggested for removal by ``text``.

    Matching is case-insensitive over the patterns ``spectral``,
    ``step.cache``/``liteca``, ``nvenc``, ``video_codec``, ``video_preset``.
    The result is ordered and de-duplicated; an empty list means no rule
    matched (no downgrade suggestion).
    """
    if not isinstance(text, str) or not text.strip():
        return []
    matched: list[str] = []
    for rule in ERROR_TEXT_RULES:
        if rule.regex.search(text):
            for option in rule.options:
                if option not in matched:
                    matched.append(option)
    return matched


@dataclass(frozen=True)
class RetrySuggestion:
    """Structured downgrade suggestion for the scheduler (no retry performed)."""

    drop_options: tuple[str, ...]
    rule: str
    reason: str
    matched_rules: tuple[str, ...] = ()
    retry_once: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "drop_options": list(self.drop_options),
            "rule": self.rule,
            "reason": self.reason,
            "matched_rules": list(self.matched_rules),
            "retry_once": self.retry_once,
        }


def suggest_retry_without(
    error_text: str,
    payload: Mapping[str, Any] | None,
    *,
    context: RuleContext | None = None,
    already_retried: bool = False,
) -> RetrySuggestion | None:
    """Suggest options to drop for a single downgrade retry.

    Returns ``None`` when nothing in ``payload`` can be dropped, when the
    error text matches no rule, or when the retry downgrade was already used
    (``already_retried`` or ``context.params["retry_downgrade_used"]``).
    Explicit error-text rules take precedence over dropping ``first_frame``:
    when spectral/liteca/nvenc/video_codec/video_preset matched, only those
    options are dropped (first_frame is kept) even for chain jobs.
    """
    if already_retried:
        return None
    if context is not None and _is_enabled((context.params or {}).get("retry_downgrade_used")):
        return None
    if not isinstance(error_text, str) or not error_text.strip():
        return None
    data: Mapping[str, Any] = payload if isinstance(payload, Mapping) else {}

    drops: list[str] = []
    codes: list[str] = []
    reasons: list[str] = []

    for rule in ERROR_TEXT_RULES:
        if not rule.regex.search(error_text):
            continue
        rule_drops: list[str] = []
        for option in rule.options:
            for key in _OPTION_ALIASES.get(option, (option,)):
                if key in data and key not in rule_drops:
                    rule_drops.append(key)
        if rule_drops:
            codes.append(rule.code)
            reasons.append(rule.reason)
            for key in rule_drops:
                if key not in drops:
                    drops.append(key)

    # Only fall back to dropping first_frame when no explicit non-first-frame
    # rule matched.  With ``context.chain=True`` + first_frame, a spectral /
    # liteca / nvenc error used to also drop first_frame (semantics-changing,
    # and now rejected by the scheduler): prefer keeping the first frame and
    # retrying the explicitly matched non-first-frame option alone.
    explicit_first_frame = bool(_CHAIN_FIRST_FRAME_RE.search(error_text))
    if not drops and explicit_first_frame and KEY_FIRST_FRAME in data:
        drops.append(KEY_FIRST_FRAME)
        codes.append("chain_first_frame")
        reasons.append("chain/first-frame failure: retry once without first_frame")
    elif (
        not drops
        and context is not None
        and context.chain
        and KEY_FIRST_FRAME in data
    ):
        drops.append(KEY_FIRST_FRAME)
        codes.append("chain_first_frame")
        reasons.append("chain job with first_frame failed: retry once without first_frame")

    if not drops:
        return None
    return RetrySuggestion(
        drop_options=tuple(drops),
        rule="+".join(codes) if len(codes) > 1 else codes[0],
        reason="; ".join(reasons),
        matched_rules=tuple(codes),
        retry_once=True,
    )


# ---------------------------------------------------------------------------
# Chained extras (latent second pass + pixel upscale)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FollowUpTask:
    """Descriptor for a deferred follow-up task (kept data-only)."""

    kind: str = "pixel_upscale"
    payload: Mapping[str, Any] = field(default_factory=dict)
    depends_on: str = "primary_output"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "payload": dict(self.payload),
            "depends_on": self.depends_on,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ChainedExtrasPlan:
    """Result of :func:`plan_chained_extras`."""

    payload: Mapping[str, Any]
    follow_up: FollowUpTask | None = None
    corrections: tuple[CorrectionLogEntry, ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "payload": dict(self.payload),
            "follow_up": self.follow_up.to_dict() if self.follow_up is not None else None,
            "corrections": [entry.to_dict() for entry in self.corrections],
            "notes": list(self.notes),
        }


def plan_chained_extras(payload: Mapping[str, Any] | None) -> ChainedExtrasPlan:
    """Split latent second pass and pixel upscale into two chained passes.

    Policy: when both are requested, the latent second pass runs in the
    primary pass and the pixel upscaler is removed from this payload and
    returned as ``follow_up`` (``kind="pixel_upscale"``) to run on the primary
    output. The input mapping is never mutated.
    """
    if payload is not None and not isinstance(payload, Mapping):
        raise TypeError("payload must be a mapping")
    working: dict[str, Any] = copy.deepcopy(dict(payload or {}))
    notes: list[str] = []
    corrections: list[CorrectionLogEntry] = []

    latent_present = _has_latent_upscaler(working)
    pixel_keys_present = [key for key in PIXEL_UPSCALER_KEYS if key in working]
    pixel_enabled_keys = [key for key in PIXEL_UPSCALER_KEYS if _is_enabled(working.get(key))]

    if not (latent_present and pixel_enabled_keys):
        if latent_present:
            notes.append("latent second pass only; no follow-up needed")
        elif pixel_enabled_keys:
            notes.append("pixel upscaler only; runs in the primary pass")
        else:
            notes.append("no chained extras requested")
        return ChainedExtrasPlan(payload=working, follow_up=None, corrections=(), notes=tuple(notes))

    deferred: dict[str, Any] = {}
    for key in pixel_keys_present:
        value = working.pop(key)
        deferred[key] = value
        if key in pixel_enabled_keys:
            corrections.append(
                CorrectionLogEntry(
                    option=key,
                    action=ACTION_DEFER,
                    rule="chained_extras.follow_up",
                    reason=(
                        "latent second pass and pixel upscaler cannot share one pass; "
                        "deferred pixel upscale to a follow-up task"
                    ),
                    severity=SEVERITY_WARNING,
                    before=value,
                    after=None,
                )
            )
    follow_up = FollowUpTask(
        kind="pixel_upscale",
        payload=deferred,
        depends_on="primary_output",
        reason=(
            "run pixel upscale after the latent second pass completes; the two extras "
            "cannot execute in the same pass"
        ),
    )
    notes.append(
        "latent second pass kept in primary pass; pixel upscaler deferred: "
        f"{sorted(deferred)}"
    )
    return ChainedExtrasPlan(
        payload=working,
        follow_up=follow_up,
        corrections=tuple(corrections),
        notes=tuple(notes),
    )
