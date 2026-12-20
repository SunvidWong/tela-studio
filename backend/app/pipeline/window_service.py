"""Service layer wiring long-video window planning into pipeline/production.

This is the safe first-stage integration of P1-2: it combines the engine
frame/VRAM limits (:mod:`app.engine.tela_frames`) with the prompt splitter and
contract checks (:mod:`app.pipeline.windowing`) and exposes one service
function used by the ``POST /api/v1/pipeline/window-plan`` endpoint and by
opt-in ``windowed`` prompt-task creation.

Single-window requests keep the original prompt byte-for-byte unchanged; only
when the timeline exceeds the single-generation limit do we split into one
complete prompt per window.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..core.errors import Error
from ..engine.tela_frames import (
    DEFAULT_WINDOW_FRAMES,
    WINDOW_OVERLAP,
    is_valid_frames,
    single_max_frames,
)
from .windowing import (
    H3_SCHEMA,
    PromptFormatError,
    PromptSchema,
    SectionSpec,
    build_window_rewrite_template,
    contract_checks,
    plan_windows,
    split_prompt_segments,
    split_prompt_windows,
    storyboard_prompt,
    validate_segments_count,
)


def _invalid(code: str, message: str, **details: Any) -> Error:
    return Error(code, 422, message=message, **details)


def resolve_window_geometry(
    total_frames: int,
    *,
    window_frames: int | None = None,
    overlap_frames: int = WINDOW_OVERLAP,
    vram_gb: float | None = None,
    fps: float = 24.0,
) -> dict[str, Any]:
    """Validate inputs and resolve the window frame count.

    ``window_frames`` wins when given; otherwise ``single_max_frames(vram_gb)``
    is used when ``vram_gb`` is known, else the default 481-frame window.
    """

    if isinstance(total_frames, bool) or not isinstance(total_frames, int) or total_frames <= 0:
        raise _invalid(
            "invalid_window_plan",
            "total_frames must be a positive integer",
            total_frames=total_frames,
        )
    if not is_valid_frames(total_frames):
        raise _invalid(
            "invalid_window_plan",
            "total_frames must be a legal 17k+5 frame count",
            total_frames=total_frames,
        )
    limit: int | None = None
    if vram_gb is not None:
        try:
            limit = single_max_frames(float(vram_gb))
        except (TypeError, ValueError) as exc:
            raise _invalid(
                "invalid_window_plan", str(exc), vram_gb=vram_gb
            ) from exc
    if window_frames is None:
        resolved = limit if limit is not None else DEFAULT_WINDOW_FRAMES
    else:
        resolved = int(window_frames)
        if limit is not None and resolved > limit:
            raise _invalid(
                "invalid_window_plan",
                f"window_frames {resolved} exceeds single_max_frames({vram_gb}={limit})",
                window_frames=resolved,
                single_max_frames=limit,
                vram_gb=vram_gb,
            )
    if not is_valid_frames(resolved):
        raise _invalid(
            "invalid_window_plan",
            "window_frames must be a legal 17k+5 frame count",
            window_frames=resolved,
        )
    try:
        plans = plan_windows(total_frames, resolved, int(overlap_frames), float(fps))
    except (TypeError, ValueError) as exc:
        raise _invalid(
            "invalid_window_plan",
            str(exc),
            total_frames=total_frames,
            window_frames=resolved,
            overlap_frames=overlap_frames,
            fps=fps,
        ) from exc
    return {
        "total_frames": total_frames,
        "fps": float(fps),
        "window_frames": resolved,
        "overlap_frames": int(overlap_frames),
        "vram_gb": vram_gb,
        "single_max_frames": limit,
        "plans": plans,
    }


def plan_prompt_windows(
    total_frames: int,
    *,
    prompt: str | None = None,
    beats: Sequence[Any] | None = None,
    segments: str | Sequence[str] | None = None,
    source_prompt: str | None = None,
    window_frames: int | None = None,
    overlap_frames: int = WINDOW_OVERLAP,
    vram_gb: float | None = None,
    fps: float = 24.0,
    schema: PromptSchema | str | None = None,
    section_specs: Sequence[SectionSpec] | None = None,
    continuation_style: str = "zh",
    windowed: bool = True,
    include_template: bool = False,
) -> dict[str, Any]:
    """Plan windows and (optionally) split/validate prompts for each window.

    * ``segments`` validates caller-supplied per-window prompts (pre-check).
    * ``prompt`` splits an existing full prompt (H3 six-section or local
      three-field schema; auto-detected by default).
    * ``beats`` builds an H3 prompt from storyboard beats and splits it.
    * With no prompt/beats/segments only the window geometry is returned.

    Single-window inputs return the original prompt unchanged.  Invalid input
    or failed pre-checks raise :class:`app.core.errors.Error` with status 422
    (``windowed=False`` while the timeline exceeds the limit raises 409).
    """

    geometry = resolve_window_geometry(
        total_frames,
        window_frames=window_frames,
        overlap_frames=overlap_frames,
        vram_gb=vram_gb,
        fps=fps,
    )
    plans = geometry["plans"]
    window_count = len(plans)
    single_window = window_count == 1
    if not windowed and not single_window:
        raise Error(
            "windowed_required",
            409,
            message=(
                f"total_frames {total_frames} exceeds window_frames "
                f"{geometry['window_frames']}; enable windowed mode to split it"
            ),
            total_frames=total_frames,
            window_frames=geometry["window_frames"],
            window_count=window_count,
            windows=[plan.to_dict() for plan in plans],
        )
    provided = [
        name
        for name, present in (
            ("prompt", prompt is not None),
            ("beats", beats is not None),
            ("segments", segments is not None),
        )
        if present
    ]
    if len(provided) > 1:
        raise Error(
            "invalid_input",
            422,
            message="provide only one of prompt, beats or segments",
            fields=provided,
        )

    resolved_segments: list[str] | None = None
    report: dict[str, Any] | None = None
    prompt_source: str | None = prompt

    if segments is not None:
        parts = (
            [part.strip() for part in split_prompt_segments(segments)]
            if isinstance(segments, str)
            else [str(part) for part in segments]
        )
        if single_window:
            problems = validate_segments_count(parts, plans)
            if problems:
                raise Error(
                    "window_segment_count_mismatch",
                    422,
                    expected=window_count,
                    actual=len(parts),
                    problems=problems,
                )
            resolved_segments = parts
            report = {
                "ok": True,
                "skipped": True,
                "reason": "single_window",
                "segment_count": len(parts),
                "window_count": 1,
                "problems": [],
            }
        else:
            problems = validate_segments_count(parts, plans)
            if problems:
                raise Error(
                    "window_segment_count_mismatch",
                    422,
                    expected=window_count,
                    actual=len(parts),
                    problems=problems,
                )
            contract = contract_checks(
                parts,
                plans,
                fps=fps,
                schema=schema,
                section_specs=section_specs,
                source_prompt=source_prompt,
                total_frames=total_frames,
                continuation_style=continuation_style,
            )
            if not contract.ok:
                raise Error(
                    "window_contract_failed",
                    422,
                    problems=list(contract.problems),
                    contract=contract.to_dict(),
                )
            resolved_segments = parts
            report = {**contract.to_dict(), "skipped": False}
    elif beats is not None:
        beat_list = list(beats)
        if not beat_list:
            raise _invalid("invalid_window_plan", "beats must not be empty", beats=0)
        try:
            source = storyboard_prompt(beat_list, total_frames, fps=fps)
        except (TypeError, ValueError) as exc:
            raise _invalid("invalid_window_plan", str(exc)) from exc
        prompt_source = source
        if single_window:
            resolved_segments = [source]
            report = {
                "ok": True,
                "skipped": True,
                "reason": "single_window",
                "segment_count": 1,
                "window_count": 1,
                "problems": [],
            }
        else:
            try:
                resolved_segments = split_prompt_windows(
                    source,
                    total_frames,
                    plans,
                    fps=fps,
                    schema=H3_SCHEMA,
                    continuation_style=continuation_style,
                )
            except PromptFormatError as exc:
                raise Error(
                    "invalid_prompt",
                    422,
                    prompt_error=exc.to_dict(),
                ) from exc
            except (TypeError, ValueError) as exc:
                raise _invalid("invalid_window_plan", str(exc)) from exc
            contract = contract_checks(
                resolved_segments,
                plans,
                fps=fps,
                schema=H3_SCHEMA,
                source_prompt=source,
                total_frames=total_frames,
                continuation_style=continuation_style,
            )
            if not contract.ok:
                raise Error(
                    "window_contract_failed",
                    422,
                    problems=list(contract.problems),
                    contract=contract.to_dict(),
                )
            report = {**contract.to_dict(), "skipped": False}
    elif prompt is not None:
        if not isinstance(prompt, str) or not prompt.strip():
            raise _invalid("invalid_prompt", "prompt is empty")
        if single_window:
            resolved_segments = [prompt]
            report = {
                "ok": True,
                "skipped": True,
                "reason": "single_window",
                "segment_count": 1,
                "window_count": 1,
                "problems": [],
            }
        else:
            try:
                resolved_segments = split_prompt_windows(
                    prompt,
                    total_frames,
                    plans,
                    fps=fps,
                    schema=schema,
                    section_specs=section_specs,
                    continuation_style=continuation_style,
                )
            except PromptFormatError as exc:
                raise Error(
                    "invalid_prompt",
                    422,
                    prompt_error=exc.to_dict(),
                ) from exc
            except (TypeError, ValueError) as exc:
                raise _invalid("invalid_window_plan", str(exc)) from exc
            contract = contract_checks(
                resolved_segments,
                plans,
                fps=fps,
                schema=schema,
                section_specs=section_specs,
                source_prompt=prompt,
                total_frames=total_frames,
                continuation_style=continuation_style,
            )
            if not contract.ok:
                raise Error(
                    "window_contract_failed",
                    422,
                    problems=list(contract.problems),
                    contract=contract.to_dict(),
                )
            report = {**contract.to_dict(), "skipped": False}

    if segments is not None:
        mode = "validated"
    elif prompt is not None or beats is not None:
        mode = "single" if single_window else "windowed"
    else:
        mode = "plan"

    result: dict[str, Any] = {
        "ok": True,
        "mode": mode,
        "windowed": not single_window,
        "single_window": single_window,
        "total_frames": total_frames,
        "fps": float(fps),
        "window_frames": geometry["window_frames"],
        "overlap_frames": geometry["overlap_frames"],
        "vram_gb": vram_gb,
        "single_max_frames": geometry["single_max_frames"],
        "window_count": window_count,
        "windows": [plan.to_dict() for plan in plans],
        "segments": resolved_segments,
        "segment_count": len(resolved_segments) if resolved_segments is not None else 0,
        "contract": report,
    }
    if include_template:
        source_for_template = source_prompt or prompt_source
        try:
            result["rewrite_template"] = build_window_rewrite_template(
                total_frames,
                plans,
                fps=fps,
                schema=schema,
                section_specs=section_specs,
                source_prompt=source_for_template,
                continuation_style=continuation_style,
            )
        except (TypeError, ValueError) as exc:
            raise _invalid("invalid_window_plan", str(exc)) from exc
    return result


def windowing_summary(window_plan: Mapping[str, Any]) -> dict[str, Any]:
    """Compact windowing block stored on prompt-task payloads."""

    return {
        "schema_version": 1,
        "windowed": bool(window_plan.get("windowed")),
        "single_window": bool(window_plan.get("single_window")),
        "total_frames": window_plan.get("total_frames"),
        "fps": window_plan.get("fps"),
        "window_frames": window_plan.get("window_frames"),
        "overlap_frames": window_plan.get("overlap_frames"),
        "vram_gb": window_plan.get("vram_gb"),
        "window_count": window_plan.get("window_count"),
        "windows": list(window_plan.get("windows") or []),
        "segments": list(window_plan.get("segments") or []),
        "contract": window_plan.get("contract"),
    }


__all__ = [
    "plan_prompt_windows",
    "resolve_window_geometry",
    "windowing_summary",
]
