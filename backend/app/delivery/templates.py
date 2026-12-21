"""Delivery / export format templates (1080p, 4K, 9:16 vertical, source).

Templates are applied on the *delivery* side: the frozen cut is assembled at
the series resolution (the tela generation resolution), then each deliverable
video is re-encoded once with the template's scale/letterbox/crop filter, fps,
codec/bitrate settings.  Audio is stream-copied (``-c:a copy``) so the
``-16 LUFS / <= -1 dBTP`` loudness master produced by ``assemble`` is kept
bit-exact.

Because the tela engine only generates dimensions that are multiples of 32,
the catalogue also reports a generation mapping for every template.  For
example 1080×1920 (9:16) maps to a 1088×1920 generation frame; the delivery
transform scales/crops that 8 px overscan back to the exact 1080×1920 output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Literal

from ..audio.timeline import _fmt, ensure_output_path, validate_binary, validate_path_arg
from ..core.template_names import (
    TEMPLATE_ALIASES,
    TemplateNameError,
    normalize_template_name,
)
from ..engine.tela_frames import SIZE_MULTIPLE, snap_size

TemplateFit = Literal["auto", "pad", "crop", "stretch"]
TEMPLATE_FITS: tuple[str, ...] = ("auto", "pad", "crop", "stretch")
AUTO_CROP_ASPECT_TOLERANCE = 0.02

TemplateError = TemplateNameError


@dataclass(frozen=True)
class DeliveryTemplate:
    id: str
    label: str
    width: int
    height: int
    aspect: str
    aliases: tuple[str, ...] = ()
    fit: TemplateFit = "auto"
    fps: float | None = None
    video_codec: str = "libx264"
    preset: str = "medium"
    crf: int = 18
    video_bitrate: str | None = None
    maxrate: str | None = None
    bufsize: str | None = None
    audio_codec: str = "copy"
    audio_bitrate: str | None = None
    pad_color: str = "black"

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise TemplateError("template dimensions must be positive")
        if self.width % 2 or self.height % 2:
            raise TemplateError("template dimensions must be even for yuv420p")
        if self.fit not in TEMPLATE_FITS:
            raise TemplateError(f"template fit must be one of {TEMPLATE_FITS}")
        if self.fps is not None and self.fps <= 0:
            raise TemplateError("template fps must be > 0")
        if not 0 <= self.crf <= 51:
            raise TemplateError("template crf must be within [0, 51]")
        if not isinstance(self.video_codec, str) or not self.video_codec.strip():
            raise TemplateError("template video_codec must be a non-empty string")


TEMPLATES: tuple[DeliveryTemplate, ...] = (
    DeliveryTemplate(
        id="default",
        label="Default 1376×768 (16:9)",
        width=1376,
        height=768,
        aspect="16:9",
        aliases=TEMPLATE_ALIASES["default"],
        fit="auto",
        crf=18,
    ),
    DeliveryTemplate(
        id="1080p",
        label="Full HD 1080p (1920×1080)",
        width=1920,
        height=1080,
        aspect="16:9",
        aliases=TEMPLATE_ALIASES["1080p"],
        fit="auto",
        crf=18,
        video_bitrate="8M",
        maxrate="8M",
        bufsize="16M",
    ),
    DeliveryTemplate(
        id="4k",
        label="UHD 4K (3840×2160)",
        width=3840,
        height=2160,
        aspect="16:9",
        aliases=TEMPLATE_ALIASES["4k"],
        fit="auto",
        crf=20,
        video_bitrate="35M",
        maxrate="35M",
        bufsize="70M",
    ),
    DeliveryTemplate(
        id="vertical_1080",
        label="Vertical 9:16 (1080×1920)",
        width=1080,
        height=1920,
        aspect="9:16",
        aliases=TEMPLATE_ALIASES["vertical_1080"],
        fit="auto",
        crf=18,
        video_bitrate="8M",
        maxrate="8M",
        bufsize="16M",
    ),
)

_TEMPLATE_BY_KEY: dict[str, DeliveryTemplate] = {}
for _template in TEMPLATES:
    _TEMPLATE_BY_KEY[_template.id.lower()] = _template
    for _alias in _template.aliases:
        _TEMPLATE_BY_KEY[_alias.lower()] = _template


def get_template(name: str | None) -> DeliveryTemplate | None:
    canonical = normalize_template_name(name)
    if canonical is None:
        return None
    return _TEMPLATE_BY_KEY[canonical]


def resolve_delivery_template(
    name: str | None,
    *,
    fps: float | None = None,
    fit: str | None = None,
) -> DeliveryTemplate | None:
    """Resolve a template name/alias plus optional per-request overrides."""

    template = get_template(name)
    if template is None:
        return None
    if fps is not None:
        if fps <= 0:
            raise TemplateError("fps must be > 0")
        template = replace(template, fps=float(fps))
    if fit is not None:
        normalized = fit.strip().lower()
        if normalized not in TEMPLATE_FITS:
            raise TemplateError(f"fit must be one of {TEMPLATE_FITS}")
        template = replace(template, fit=normalized)  # type: ignore[arg-type]
    return template


def resolve_template_fit(
    template: DeliveryTemplate,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
) -> str:
    """Resolve ``fit=auto`` against the source/target aspect ratio.

    Near-matching aspects (<= 2% relative difference, e.g. the 32-multiple
    generation sizes 1088×1920 / 1920×1088 / 3840×2176, or 1376×768 → 1080p)
    resolve to ``crop`` so no thin letterbox bars are introduced; genuinely
    different aspects resolve to ``pad`` (letterbox) unless overridden.
    """

    if template.fit != "auto":
        return template.fit
    if not source_width or not source_height:
        return "pad"
    try:
        source_aspect = float(source_width) / float(source_height)
        target_aspect = template.width / template.height
    except (TypeError, ValueError, ZeroDivisionError):
        return "pad"
    if target_aspect <= 0:
        return "pad"
    if abs(source_aspect - target_aspect) / target_aspect <= AUTO_CROP_ASPECT_TOLERANCE:
        return "crop"
    return "pad"


def template_video_filter(
    template: DeliveryTemplate,
    *,
    fps: float | None = None,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
    fit: str | None = None,
) -> str:
    """ffmpeg ``-vf`` chain for scaling/padding/fps conversion."""

    rate = fps if fps is not None else template.fps
    effective_fit = fit or resolve_template_fit(template, source_width, source_height)
    if effective_fit not in TEMPLATE_FITS:
        raise TemplateError(f"fit must be one of {TEMPLATE_FITS}")
    parts: list[str] = []
    if rate is not None:
        parts.append(f"fps={_fmt(float(rate))}")
    if effective_fit == "pad":
        parts.append(
            f"scale={template.width}:{template.height}"
            ":force_original_aspect_ratio=decrease:flags=lanczos"
        )
        parts.append(
            f"pad={template.width}:{template.height}"
            f":(ow-iw)/2:(oh-ih)/2:color={template.pad_color}"
        )
    elif effective_fit == "crop":
        parts.append(
            f"scale={template.width}:{template.height}"
            ":force_original_aspect_ratio=increase:flags=lanczos"
        )
        parts.append(f"crop={template.width}:{template.height}")
    else:
        parts.append(
            f"scale={template.width}:{template.height}:flags=lanczos"
        )
    parts.extend(["setsar=1", "format=yuv420p"])
    return ",".join(parts)


def build_template_command(
    ffmpeg: str,
    source: str,
    output: str,
    template: DeliveryTemplate,
    *,
    allowed_roots: list[str] | tuple[str, ...] | None = None,
    fps: float | None = None,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
    fit: str | None = None,
) -> list[str]:
    """ffmpeg argv that converts ``source`` into the template format."""

    binary = validate_binary(ffmpeg)
    src = validate_path_arg(source, field_name="template source")
    target = ensure_output_path(output, allowed_roots)
    effective_fps = fps if fps is not None else template.fps
    argv: list[str] = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        src,
        "-vf",
        template_video_filter(
            template,
            fps=effective_fps,
            source_width=source_width,
            source_height=source_height,
            fit=fit,
        ),
        "-c:v",
        template.video_codec,
        "-preset",
        template.preset,
    ]
    if template.video_bitrate:
        argv.extend(["-b:v", template.video_bitrate])
        if template.maxrate:
            argv.extend(["-maxrate", template.maxrate])
        if template.bufsize:
            argv.extend(["-bufsize", template.bufsize])
    else:
        argv.extend(["-crf", str(template.crf)])
    argv.extend(["-pix_fmt", "yuv420p", "-c:a", template.audio_codec])
    if template.audio_codec != "copy" and template.audio_bitrate:
        argv.extend(["-b:a", template.audio_bitrate])
    argv.extend(["-movflags", "+faststart", target])
    return argv


def generation_mapping(template: DeliveryTemplate) -> dict[str, Any]:
    """Exact delivery size vs. tela's 32-multiple generation frame size."""

    generation_w, generation_h = snap_size(
        template.width, template.height, multiple=SIZE_MULTIPLE, mode="ceil"
    )
    delta_w = generation_w - template.width
    delta_h = generation_h - template.height
    exact = delta_w == 0 and delta_h == 0
    auto_fit = resolve_template_fit(template, generation_w, generation_h)
    return {
        "width": generation_w,
        "height": generation_h,
        "multiple": SIZE_MULTIPLE,
        "snap_mode": "ceil",
        "exact": exact,
        "strategy": "exact" if exact else "crop_or_scale",
        "auto_fit": auto_fit,
        "delta_px": {"width": delta_w, "height": delta_h},
        "note": (
            "tela requires 32-multiple frame dimensions; generate at "
            f"{generation_w}x{generation_h}; the <=2% aspect overscan is "
            f"auto-fitted with {auto_fit} to "
            f"{template.width}x{template.height}"
            if not exact
            else f"{template.width}x{template.height} is already a 32-multiple"
        ),
    }


def template_to_dict(template: DeliveryTemplate) -> dict[str, Any]:
    generation = generation_mapping(template)
    preview_w = generation["width"]
    preview_h = generation["height"]
    effective_preview_fit = resolve_template_fit(template, preview_w, preview_h)
    return {
        "id": template.id,
        "label": template.label,
        "aliases": list(template.aliases),
        "width": template.width,
        "height": template.height,
        "aspect": template.aspect,
        "fit": template.fit,
        "effective_fit_preview": effective_preview_fit,
        "auto_crop_aspect_tolerance": AUTO_CROP_ASPECT_TOLERANCE,
        "fps": template.fps,
        "video": {
            "codec": template.video_codec,
            "preset": template.preset,
            "crf": template.crf,
            "bitrate": template.video_bitrate,
            "maxrate": template.maxrate,
            "bufsize": template.bufsize,
        },
        "audio": {
            "codec": template.audio_codec,
            "bitrate": template.audio_bitrate,
            "preserve_loudness": template.audio_codec == "copy",
        },
        "filter": template_video_filter(
            template, source_width=preview_w, source_height=preview_h
        ),
        "generation": generation,
    }


def list_templates() -> list[dict[str, Any]]:
    return [template_to_dict(template) for template in TEMPLATES]


_BITRATE_RE = re.compile(r"^(\d+(?:\.\d+)?)([kKmMgG]?)$")


def parse_bitrate_bps(value: str | None) -> int | None:
    """Parse ffmpeg-style bitrate strings (``35M`` / ``8M`` / ``500k``)."""

    if not value:
        return None
    match = _BITRATE_RE.match(str(value).strip())
    if match is None:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    scale = {"": 1, "k": 1000, "m": 1_000_000, "g": 1_000_000_000}[unit]
    return int(amount * scale)


def estimate_delivery_size(
    template: DeliveryTemplate | str | None,
    seconds: float,
) -> dict[str, Any]:
    """Estimate the video bitstream size for *seconds* of a template output.

    The estimate is based on the template's target video bitrate (``-b:v``).
    Audio is stream-copied from the assembled master, so its size is the
    source audio bitrate and is not included here.  ``deliver`` writes both
    ``full_subs`` and ``full_nosubs`` (two encodes) unless one variant cannot
    be produced, so ``two_outputs_bytes`` doubles the estimate.
    """

    resolved = (
        get_template(template) if isinstance(template, str) else template
    )
    if resolved is None:
        raise TemplateError("estimate_delivery_size requires a template")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise TemplateError("seconds must be a number")
    if seconds <= 0:
        raise TemplateError("seconds must be > 0")
    bitrate_bps = parse_bitrate_bps(resolved.video_bitrate)
    if bitrate_bps is None:
        return {
            "template": resolved.id,
            "seconds": float(seconds),
            "video_bitrate_bps": None,
            "estimated": False,
            "reason": "template_uses_crf_without_target_bitrate",
        }
    video_bytes = int(bitrate_bps * float(seconds) / 8)
    return {
        "template": resolved.id,
        "seconds": float(seconds),
        "video_bitrate_bps": bitrate_bps,
        "video_bitrate_mbps": round(bitrate_bps / 1_000_000, 3),
        "estimated_video_bytes": video_bytes,
        "estimated_video_mb": round(video_bytes / 1_000_000, 1),
        "estimated_video_mib": round(video_bytes / (1024 * 1024), 1),
        "two_outputs_bytes": video_bytes * 2,
        "two_outputs_mb": round(video_bytes * 2 / 1_000_000, 1),
        "estimated": True,
        "basis": (
            "video target bitrate (container overhead / muxed copied audio "
            "not included); both full_subs and full_nosubs variants counted "
            "in two_outputs_*"
        ),
    }
