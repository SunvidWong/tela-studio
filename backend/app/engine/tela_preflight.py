"""Preflight validation for ``tela serve`` presets and H3 checkpoints (#57d).

tela 0.5.20 serves H3 checkpoints in the tela layout (932 tensors with an
``adaln_t_table`` tensor).  Other H3 variants -- for example
``Minimax-h3_Singularity_ref2va_v2_int8.safetensors`` (1035 tensors with
``model.diffusion_model.time_embedder`` and full-width adaLN, no
``adaln_t_table``) -- make ``tela serve`` exit 1 with
``no tensor model.diffusion_model.adaln_t_table``.

This module reads only the safetensors JSON header and the preset text, then
reports the expected vs actual model family before the server starts:

* ``python -m app.engine.tela_preflight --preset <preset.txt> --models <dir>``
* ``python -m app.engine.tela_preflight --serve --preset <preset.txt> --listen 127.0.0.1:8765``
  runs the preflight and refuses to start ``tela serve`` when it fails.

No model data is read beyond the header and nothing is downloaded or written.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from . import tela_caps
from .tela_messages import explain

EXPECTED_FAMILY = "h3-tela"
FAMILY_COMFY_REF2VA_V2 = "h3-comfy-ref2va-v2"
FAMILY_COMFY_UNKNOWN = "h3-comfy-unknown"
ADALN_T_TABLE_MARKER = "adaln_t_table"
TIME_EMBEDDER_MARKER = "time_embedder"
EXPECTED_H3_BLOCKS = 50
MIN_TRIM_BLOCK_EVIDENCE = 4
COMPATIBLE_FL2VA_CHECKPOINT_HINT = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
COMPATIBLE_CHECKPOINT_HINT = "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
COMPATIBLE_PRESET_HINT = "m0-ref2va-pruned-int8.txt"
MAX_SAFETENSORS_HEADER_BYTES = 64 * 1024 * 1024
_BLOCK_INDEX_RE = re.compile(
    r"^(?:model\.diffusion_model\.|diffusion_model\.)?blocks\.(\d+)(?:\.|$)"
)


class TelaPreflightError(ValueError):
    """A preset/checkpoint preflight failure with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SafetensorsHeader:
    path: str
    tensor_names: tuple[str, ...]
    metadata: Mapping[str, Any]

    @property
    def tensor_count(self) -> int:
        return len(self.tensor_names)


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    preset: str
    preset_name: str
    models_dir: str | None = None
    checkpoint: str | None = None
    checkpoint_path: str | None = None
    expected_family: str = EXPECTED_FAMILY
    actual_family: str | None = None
    tensor_count: int | None = None
    has_adaln_t_table: bool | None = None
    has_time_embedder: bool | None = None
    block_indices: tuple[int, ...] = ()
    block_count: int | None = None
    expected_block_count: int = EXPECTED_H3_BLOCKS
    missing_block: int | None = None
    lora: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    code: str | None = None
    error: str | None = None
    hints: tuple[str, ...] = ()
    capabilities: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        doc = asdict(self)
        doc["block_indices"] = list(self.block_indices)
        doc["lora"] = list(self.lora)
        doc["warnings"] = list(self.warnings)
        doc["hints"] = list(self.hints)
        if self.capabilities is not None:
            doc["capabilities"] = dict(self.capabilities)
        return doc


def probe_binary_capabilities(
    tela: str | os.PathLike[str],
    *,
    cache: Any | None = None,
    reader: Any | None = None,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Scan the tela executable for capability hints without executing it.

    Missing files or read errors return a structured ``available=False``
    result instead of raising; doctor/HTTP probes remain authoritative.
    """
    path = Path(tela)
    try:
        if not path.is_file():
            return {
                "available": False,
                "reason": "missing_binary",
                "features": {},
                "evidence": {},
            }
    except OSError:
        return {
            "available": False,
            "reason": "missing_binary",
            "features": {},
            "evidence": {},
        }
    kwargs: dict[str, Any] = {"cache": cache, "reader": reader}
    if max_bytes is not None:
        kwargs["max_bytes"] = max_bytes
    try:
        evidence = tela_caps.probe_tela_capabilities(path, **kwargs)
        hints = tela_caps.to_capability_hints(evidence)
    except Exception as exc:
        return {
            "available": False,
            "reason": "probe_failed",
            "features": {},
            "evidence": {},
            "error": f"{type(exc).__name__}: {exc}",
        }
    return {
        "available": hints.get("error") is None,
        **hints,
    }


def parse_preset_text(text: str) -> dict[str, str]:
    """Parse ``key=value`` lines from a tela preset (``#`` comments ignored)."""
    values: dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise TelaPreflightError(
                "invalid_preset",
                f"invalid preset line (expected key=value): {line[:120]}",
            )
        key, raw_value = line.split("=", 1)
        key = key.strip().lower()
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if not key:
            raise TelaPreflightError("invalid_preset", "preset line has an empty key")
        values[key] = value
    return values


def parse_preset_file(path: str | os.PathLike[str]) -> dict[str, str]:
    target = Path(path)
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise TelaPreflightError(
            "preset_not_found", f"preset file unreadable: {target}: {exc}"
        ) from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise TelaPreflightError(
                "invalid_preset_encoding",
                f"preset file is not valid UTF-8 (with or without BOM) or GB18030: "
                f"{target}: {exc}",
            ) from exc
    return parse_preset_text(text)


def _read_exact(handle: Any, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = handle.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_safetensors_header(
    path: str | os.PathLike[str],
) -> SafetensorsHeader:
    """Read only the JSON header (tensor names + metadata) of a safetensors file."""
    target = Path(path)
    try:
        with open(target, "rb") as handle:
            raw_len = _read_exact(handle, 8)
            if len(raw_len) != 8:
                raise TelaPreflightError(
                    "invalid_safetensors",
                    f"file is too short to be safetensors: {target}",
                )
            (header_len,) = struct.unpack("<Q", raw_len)
            if header_len == 0 or header_len > MAX_SAFETENSORS_HEADER_BYTES:
                raise TelaPreflightError(
                    "invalid_safetensors",
                    f"invalid safetensors header length {header_len} in {target}",
                )
            header_bytes = _read_exact(handle, int(header_len))
    except OSError as exc:
        raise TelaPreflightError(
            "checkpoint_unreadable", f"checkpoint unreadable: {target}: {exc}"
        ) from exc
    if len(header_bytes) != int(header_len):
        raise TelaPreflightError(
            "invalid_safetensors", f"truncated safetensors header in {target}"
        )
    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise TelaPreflightError(
            "invalid_safetensors", f"safetensors header is not valid JSON: {target}: {exc}"
        ) from exc
    if not isinstance(header, dict):
        raise TelaPreflightError(
            "invalid_safetensors", f"safetensors header is not an object: {target}"
        )
    metadata = header.get("__metadata__")
    tensor_names = tuple(str(name) for name in header if name != "__metadata__")
    return SafetensorsHeader(
        path=str(target),
        tensor_names=tensor_names,
        metadata=metadata if isinstance(metadata, dict) else {},
    )


def classify_h3_model_family(
    tensor_names: Sequence[str],
) -> tuple[str, bool, bool]:
    """Return ``(family, has_adaln_t_table, has_time_embedder)``."""
    names = [str(name) for name in tensor_names]
    has_adaln = any(
        name == ADALN_T_TABLE_MARKER or name.endswith(f".{ADALN_T_TABLE_MARKER}")
        for name in names
    )
    has_time_embedder = any(TIME_EMBEDDER_MARKER in name for name in names)
    if has_adaln and not has_time_embedder:
        return EXPECTED_FAMILY, has_adaln, has_time_embedder
    if has_time_embedder:
        return FAMILY_COMFY_REF2VA_V2, has_adaln, has_time_embedder
    if any(name.startswith("model.diffusion_model.") for name in names):
        return FAMILY_COMFY_UNKNOWN, has_adaln, has_time_embedder
    if has_adaln:
        return EXPECTED_FAMILY, has_adaln, has_time_embedder
    return "unknown", has_adaln, has_time_embedder


def collect_block_indices(tensor_names: Sequence[str]) -> tuple[int, ...]:
    """Return sorted main-diffusion block indices (``blocks.N``), ignoring refiner blocks."""
    indices: set[int] = set()
    for raw in tensor_names:
        match = _BLOCK_INDEX_RE.match(str(raw))
        if match is not None:
            indices.add(int(match.group(1)))
    return tuple(sorted(indices))


def detect_trim_block_count(
    block_indices: Sequence[int],
    *,
    expected: int = EXPECTED_H3_BLOCKS,
) -> int | None:
    """Return the contiguous block count when a checkpoint is a trim H3.

    tela 0.5.20 loads a 50-block H3 (``blocks.0..49``).  A trim checkpoint
    such as FastH3 ``fastvideo_fasth3_trim_8step_int8_convrot.safetensors``
    keeps only ``blocks.0..41`` (42 blocks) and fails with
    ``no tensor blocks.42``.  Minimal probe headers with fewer than two block
    indices are not classified as trim.
    """
    if len(block_indices) < 2:
        return None
    present = {int(value) for value in block_indices}
    if min(present) < 0 or min(present) != 0:
        return None
    if all(index in present for index in range(expected)):
        return None
    if max(present) >= expected:
        return None
    if present != set(range(max(present) + 1)):
        return None
    return len(present)


def detect_missing_block(
    block_indices: Sequence[int],
    *,
    expected: int = EXPECTED_H3_BLOCKS,
    min_blocks: int = 2,
) -> int | None:
    """Return the first missing main block index in ``0..expected-1``.

    Minimal probe headers with fewer than ``min_blocks`` block indices are
    left alone so tiny fixtures do not trigger false positives.
    """
    if len(block_indices) < min_blocks:
        return None
    present = {int(value) for value in block_indices}
    for index in range(expected):
        if index not in present:
            return index
    return None


def trim_checkpoint_error(
    *,
    preset_name: str,
    checkpoint: str,
    block_indices: Sequence[int],
    block_count: int,
    missing_block: int,
) -> str:
    first = block_indices[0]
    last = block_indices[-1]
    contiguous = tuple(block_indices) == tuple(range(block_count))
    if contiguous:
        layout = f"只有 {block_count} 个主 blocks（blocks.{first}..{last}）"
        fix_suffix = (
            f"或改用支持 {block_count}-block trim checkpoint 的引擎/ComfyUI 配置"
            "（tela 0.5.20 没有 trim/block-count 参数）。"
        )
    else:
        layout = f"主 blocks 不完整：只有 {block_count} 个主 blocks（范围 blocks.{first}..{last}）"
        fix_suffix = "或换回完整的 50-block checkpoint（tela 0.5.20 没有跳过缺失 block 的参数）。"
    return (
        f"不支持该 trim checkpoint：preset={preset_name} checkpoint={checkpoint} "
        f"{layout}，"
        f"而 tela 0.5.20 serve 按 {EXPECTED_H3_BLOCKS}-block H3 加载"
        f"（预期 blocks.0..{EXPECTED_H3_BLOCKS - 1}），缺少 blocks.{missing_block}；"
        f"加载会报 'no tensor blocks.{missing_block}' 并可能一直卡在 loading。"
        f"请改用 50-block 的 {COMPATIBLE_FL2VA_CHECKPOINT_HINT}（FL2VA）或 "
        f"{COMPATIBLE_CHECKPOINT_HINT}（Ref2VA），{fix_suffix}"
    )


def _checkpoint_diagnosis(
    header: SafetensorsHeader,
    *,
    base: Mapping[str, str],
    models_text: str | None,
    checkpoint: str,
    checkpoint_path: Path,
    lora_entries: tuple[str, ...],
    warnings: Sequence[str],
) -> PreflightResult:
    family, has_adaln, has_time_embedder = classify_h3_model_family(
        header.tensor_names
    )
    block_indices = collect_block_indices(header.tensor_names)
    block_count = len(block_indices) if block_indices else None
    contiguous_from_zero = bool(block_indices) and block_indices == tuple(
        range(len(block_indices))
    )
    missing_block: int | None = None
    if family == EXPECTED_FAMILY:
        missing_block = detect_missing_block(block_indices)
    elif (
        family in (FAMILY_COMFY_REF2VA_V2, FAMILY_COMFY_UNKNOWN)
        and len(block_indices) >= MIN_TRIM_BLOCK_EVIDENCE
        and contiguous_from_zero
        and len(block_indices) < EXPECTED_H3_BLOCKS
    ):
        # A trim checkpoint from a recognised Comfy H3 family may lack
        # adaln_t_table; report the trim block layout before the family
        # mismatch so the guidance is about the 42-block trim model instead
        # of ref2va/adaln.  Unknown families fail open: only tela layouts and
        # recognised Comfy H3 families get trim/missing-block diagnostics.
        missing_block = len(block_indices)
    actual_detail_parts = [f"{header.tensor_count} tensors"]
    actual_detail_parts.append(
        "has time_embedder" if has_time_embedder else "no time_embedder"
    )
    actual_detail_parts.append(
        "has adaln_t_table" if has_adaln else "missing adaln_t_table"
    )
    if block_count is not None:
        actual_detail_parts.append(f"{block_count} main blocks")
    if missing_block is None:
        actual_detail_parts.append("all 50 main blocks present")
    else:
        actual_detail_parts.append(f"missing block {missing_block}")
    if missing_block is not None:
        error = trim_checkpoint_error(
            preset_name=base["preset_name"],
            checkpoint=checkpoint,
            block_indices=block_indices,
            block_count=len(block_indices),
            missing_block=missing_block,
        )
        if family == FAMILY_COMFY_UNKNOWN:
            # ``h3-comfy-unknown`` is only the generic ``model.diffusion_model.*``
            # fallback (it does not prove H3); keep the trim guidance but flag
            # that a non-H3 Comfy DiT with a matching block layout lands here.
            error += (
                "（注意：family 'h3-comfy-unknown' 只是 "
                "`model.diffusion_model.*` 前缀的兜底，不一定是 H3；非 H3 的 "
                "Comfy DiT 若剛好是這種連續 block 佈局，也會收到同樣的 trim 提示。）"
            )
        explanation = explain(error)
        hints = tuple(explanation.hints) if explanation.known else ()
        return PreflightResult(
            ok=False,
            models_dir=models_text,
            checkpoint=checkpoint,
            checkpoint_path=str(checkpoint_path),
            actual_family=family,
            tensor_count=header.tensor_count,
            has_adaln_t_table=has_adaln,
            has_time_embedder=has_time_embedder,
            block_indices=block_indices,
            block_count=block_count,
            missing_block=missing_block,
            lora=lora_entries,
            warnings=tuple(warnings),
            code="trim_checkpoint_unsupported",
            error=error,
            hints=hints,
            **base,
        )
    if family != EXPECTED_FAMILY:
        actual_detail = ", ".join(actual_detail_parts)
        error = (
            f"incompatible H3 checkpoint model family for tela 0.5.20 serve: "
            f"preset={base['preset_name']} checkpoint={checkpoint}; "
            f"expected model family '{EXPECTED_FAMILY}' "
            f"(tensor '{ADALN_T_TABLE_MARKER}', e.g. {COMPATIBLE_CHECKPOINT_HINT}), "
            f"actual model family '{family}' ({actual_detail}). "
            f"Use a tela-layout checkpoint and preset {COMPATIBLE_PRESET_HINT}."
        )
        return PreflightResult(
            ok=False,
            models_dir=models_text,
            checkpoint=checkpoint,
            checkpoint_path=str(checkpoint_path),
            actual_family=family,
            tensor_count=header.tensor_count,
            has_adaln_t_table=has_adaln,
            has_time_embedder=has_time_embedder,
            block_indices=block_indices,
            block_count=block_count,
            lora=lora_entries,
            warnings=tuple(warnings),
            code="incompatible_model_family",
            error=error,
            **base,
        )
    return PreflightResult(
        ok=True,
        models_dir=models_text,
        checkpoint=checkpoint,
        checkpoint_path=str(checkpoint_path),
        actual_family=family,
        tensor_count=header.tensor_count,
        has_adaln_t_table=has_adaln,
        has_time_embedder=has_time_embedder,
        block_indices=block_indices,
        block_count=block_count,
        lora=lora_entries,
        warnings=tuple(warnings),
        **base,
    )


def _resolve_models_dir(
    models_dir: str | os.PathLike[str] | None,
    env: Mapping[str, str] | None,
) -> Path | None:
    if models_dir:
        return Path(models_dir).expanduser()
    environ = os.environ if env is None else env
    for name in ("TELA_MODELS", "H3_MODELS"):
        raw = environ.get(name)
        if raw and raw.strip():
            return Path(raw.strip()).expanduser()
    return None


def _resolve_checkpoint(
    checkpoint: str,
    *,
    preset_path: Path,
    models_dir: Path | None,
) -> tuple[Path, list[str]]:
    candidate_path = Path(checkpoint).expanduser()
    candidates: list[Path] = []
    if candidate_path.is_absolute():
        candidates.append(candidate_path)
    if models_dir is not None:
        candidates.append(models_dir / "diffusion_models" / checkpoint)
        candidates.append(models_dir / checkpoint)
    candidates.append(preset_path.parent / checkpoint)
    seen: list[str] = []
    for candidate in candidates:
        text = str(candidate)
        if text in seen:
            continue
        seen.append(text)
        try:
            if candidate.is_file():
                return candidate, seen
        except OSError:
            continue
    raise TelaPreflightError(
        "checkpoint_not_found",
        f"checkpoint '{checkpoint}' not found (searched: {', '.join(seen) or 'none'}; "
        "pass --models <dir> or set TELA_MODELS)",
    )


def _parse_lora_entries(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    text = raw.strip()
    if not text or text.lower() in ("none", "off", "false"):
        return ()
    entries: list[str] = []
    for piece in text.split(","):
        item = piece.strip()
        if item and item.lower() != "none":
            entries.append(item)
    return tuple(entries)


def parse_lora_preset_entries(raw: str | None) -> list[dict[str, Any]] | None:
    """Parse preset ``lora=name[:weight[:mode]]`` into ``[{name, weight}]``.

    Returns ``None`` when the preset has no ``lora`` key at all (unknown) and
    ``[]`` when it explicitly says ``lora=none``.
    """
    if raw is None:
        return None
    entries = _parse_lora_entries(raw)
    parsed: list[dict[str, Any]] = []
    for entry in entries:
        parts = entry.split(":")
        name = parts[0].strip()
        if not name:
            continue
        weight = 1.0
        if len(parts) > 1 and parts[1].strip():
            try:
                weight = float(parts[1])
            except ValueError:
                weight = 1.0
        parsed.append({"name": name, "weight": weight})
    return parsed


def preflight_preset(
    preset: str | os.PathLike[str],
    *,
    models_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> PreflightResult:
    """Validate a tela preset + checkpoint header without starting ``tela serve``."""
    preset_path = Path(preset).expanduser()
    try:
        resolved_preset = preset_path.resolve()
    except OSError:
        resolved_preset = preset_path
    base = {
        "preset": str(resolved_preset),
        "preset_name": resolved_preset.name,
    }
    resolved_models = _resolve_models_dir(models_dir, env)
    try:
        values = parse_preset_file(resolved_preset)
        models_text = str(resolved_models) if resolved_models is not None else None
        lora_entries = _parse_lora_entries(values.get("lora"))
        checkpoint = values.get("checkpoint")
        if not checkpoint:
            return PreflightResult(
                ok=True,
                models_dir=models_text,
                lora=lora_entries,
                warnings=(
                    "preset has no checkpoint=<file>; checkpoint model family not checked",
                ),
                **base,
            )
        checkpoint_path, _searched = _resolve_checkpoint(
            checkpoint,
            preset_path=resolved_preset,
            models_dir=resolved_models,
        )
        header = read_safetensors_header(checkpoint_path)
        warnings: list[str] = []
        if resolved_models is not None:
            for entry in lora_entries:
                lora_name = entry.split(":", 1)[0].strip()
                if not lora_name:
                    continue
                lora_candidate = Path(lora_name).expanduser()
                if lora_candidate.is_absolute():
                    exists = lora_candidate.is_file()
                    searched = str(lora_candidate)
                else:
                    searched_path = resolved_models / "loras" / lora_name
                    exists = searched_path.is_file()
                    searched = str(searched_path)
                if not exists:
                    warnings.append(
                        f"lora not found: {lora_name} (searched: {searched})"
                    )
        return _checkpoint_diagnosis(
            header,
            base=base,
            models_text=models_text,
            checkpoint=checkpoint,
            checkpoint_path=str(checkpoint_path),
            lora_entries=lora_entries,
            warnings=warnings,
        )
    except TelaPreflightError as exc:
        return PreflightResult(
            ok=False,
            models_dir=str(resolved_models) if resolved_models is not None else None,
            code=exc.code,
            error=str(exc),
            **base,
        )


def preflight_serve_profile(profile: Any) -> PreflightResult | None:
    """Best-effort preflight for a serve profile before spawning ``tela serve``.

    Only inspects files that can actually be found on disk and only blocks
    confirmed incompatibilities: a missing/unreadable preset or checkpoint,
    a corrupt/non-safetensors header, an invalid preset or an unrecognised
    model family is left for the engine to report (fail-open).  Confirmed trim
    block layouts and clearly identified Comfy H3 family mismatches are
    returned as failures so the manager can fail fast instead of hanging in
    loading.
    """
    preset = getattr(profile, "preset", None)
    checkpoint = getattr(profile, "checkpoint", None)
    models_dir = getattr(profile, "models_dir", None)
    env: dict[str, str] = dict(os.environ)
    for pair in getattr(profile, "env", ()) or ():
        try:
            key, value = pair
        except (TypeError, ValueError):
            continue
        env[str(key)] = str(value)
    if preset:
        preset_path = Path(str(preset)).expanduser()
        if not preset_path.is_file():
            return None
        try:
            result = preflight_preset(preset_path, models_dir=models_dir, env=env)
        except Exception:
            return None
        return _narrow_serve_preflight(result)
    if not checkpoint:
        return None
    resolved_models = _resolve_models_dir(models_dir, env)
    try:
        checkpoint_path, _searched = _resolve_checkpoint(
            str(checkpoint),
            preset_path=Path.cwd() / "_",
            models_dir=resolved_models,
        )
    except TelaPreflightError:
        return None
    base = {"preset": "", "preset_name": ""}
    models_text = str(resolved_models) if resolved_models is not None else None
    lora_entries_list: list[str] = []
    for item in getattr(profile, "loras", ()) or ():
        if isinstance(item, (tuple, list)) and item:
            lora_entries_list.append(str(item[0]))
        elif hasattr(item, "name"):
            lora_entries_list.append(str(item.name))
        else:
            lora_entries_list.append(str(item))
    lora_entries = tuple(lora_entries_list)
    try:
        header = read_safetensors_header(checkpoint_path)
        result = _checkpoint_diagnosis(
            header,
            base=base,
            models_text=models_text,
            checkpoint=str(checkpoint),
            checkpoint_path=checkpoint_path,
            lora_entries=lora_entries,
            warnings=[],
        )
    except TelaPreflightError:
        return None
    return _narrow_serve_preflight(result)


def _narrow_serve_preflight(result: PreflightResult) -> PreflightResult | None:
    """Keep only confirmed serve-blocking preflight failures."""
    if result.ok:
        return result
    if result.code == "trim_checkpoint_unsupported":
        return result
    if (
        result.code == "incompatible_model_family"
        and result.actual_family in (FAMILY_COMFY_REF2VA_V2, FAMILY_COMFY_UNKNOWN)
    ):
        return result
    return None


def build_serve_command(
    result: PreflightResult,
    *,
    tela: str = "tela",
    listen: str = "127.0.0.1:8765",
    extra_args: Sequence[str] = (),
) -> list[str]:
    command = [str(tela), "serve", "--preset", result.preset, "--listen", str(listen)]
    if result.models_dir:
        command += ["--models", result.models_dir]
    command += [str(arg) for arg in extra_args]
    return command


def run_preflight_serve(
    preset: str | os.PathLike[str],
    *,
    models_dir: str | os.PathLike[str] | None = None,
    tela: str = "tela",
    listen: str = "127.0.0.1:8765",
    extra_args: Sequence[str] = (),
    runner: Callable[[Sequence[str]], int] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[PreflightResult, int]:
    """Run preflight and launch ``tela serve`` only when it passes."""
    result = preflight_preset(preset, models_dir=models_dir, env=env)
    try:
        result = replace(result, capabilities=probe_binary_capabilities(tela))
    except Exception:  # pragma: no cover - defensive
        pass
    if not result.ok:
        return result, 2
    command = build_serve_command(
        result, tela=tela, listen=listen, extra_args=extra_args
    )
    execute = runner or (
        lambda argv: subprocess.run(list(argv), check=False).returncode
    )
    try:
        return result, int(execute(command))
    except FileNotFoundError as exc:
        return result, 127 if "tela" in str(exc).lower() else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.engine.tela_preflight",
        description="Validate a tela serve preset/checkpoint before starting the server.",
    )
    parser.add_argument("--preset", required=True, help="tela preset .txt file")
    parser.add_argument(
        "--models",
        default=None,
        help="tela models directory (default: TELA_MODELS or H3_MODELS)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON result")
    parser.add_argument(
        "--serve",
        action="store_true",
        help="run tela serve after a successful preflight",
    )
    parser.add_argument("--tela", default="tela", help="tela executable path")
    parser.add_argument("--listen", default="127.0.0.1:8765")
    parser.add_argument(
        "extra_args",
        nargs=argparse.REMAINDER,
        help="extra arguments appended to tela serve (prefix with -- if needed)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    extra = [arg for arg in args.extra_args if arg != "--"]
    if args.serve:
        result, code = run_preflight_serve(
            args.preset,
            models_dir=args.models,
            tela=args.tela,
            listen=args.listen,
            extra_args=extra,
        )
    else:
        result = preflight_preset(args.preset, models_dir=args.models)
        code = 0 if result.ok else 2
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    if not result.ok:
        print(
            f"tela serve preflight failed [{result.code}]: {result.error}",
            file=sys.stderr,
        )
        for hint in result.hints:
            print(f"hint: {hint}", file=sys.stderr)
        return 2 if code == 0 else code
    if not args.json:
        print(
            "tela serve preflight ok: "
            f"preset={result.preset_name} checkpoint={result.checkpoint} "
            f"family={result.actual_family} tensors={result.tensor_count}"
        )
        for warning in result.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return code


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())
