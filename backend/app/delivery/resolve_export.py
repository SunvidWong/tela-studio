"""DaVinci Resolve export pack: FCPXML / EDL with readback validation.

The response carries a truthful ``resolve_bridge`` block from
:mod:`app.delivery.resolve_bridge` (availability ``available`` /
``available_needs_resolve`` plus the latest ``resolve_bridge_receipt`` artifact
when ``POST /episodes/{ep}/resolve-bridge`` has pushed the export to Resolve).
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..core.errors import Error
from .repo import (
    artifact_row_to_dict,
    artifact_url,
    col,
    cut_stale_state,
    insert_artifact,
    list_artifact_rows,
    new_id,
    next_artifact_version,
    series_row,
)
from .resolve_bridge import resolve_bridge_block
from .storage import (
    atomic_write_text,
    file_info,
    now_iso,
    output_root,
    safe_segment,
    sha256_text,
)
from .timeline_build import build_cut_timeline, resolve_cut_tracks

logger = logging.getLogger(__name__)

# Bump when the FCPXML/EDL layout semantics change (e.g. transition layout);
# cached export artifacts with an older layout version are regenerated.
EXPORT_LAYOUT_VERSION = 3

_FCPXML_TIME_RE = re.compile(r"^(0s|\d+/\d+s)$")
_EDL_EVENT_RE = re.compile(
    r"^(\d{3})\s+(\S+)\s+([VA]\S*)\s+([CD])\s+(?:(\d{3})\s+)?"
    r"(\d{2}:\d{2}:\d{2}:\d{2})\s+(\d{2}:\d{2}:\d{2}:\d{2})\s+"
    r"(\d{2}:\d{2}:\d{2}:\d{2})\s+(\d{2}:\d{2}:\d{2}:\d{2})\s*$"
)
_EDL_TC_RE = re.compile(r"^\d{2}:\d{2}:\d{2}:\d{2}$")

# Final Cut Pro / DaVinci Resolve built-in Cross Dissolve effect. Final Cut
# writes FxPlug effects with the ``FxPlug:`` prefix; Resolve maps the FCP X
# XML "Cross Dissolve" transition to its own cross dissolve on import.
FCPXML_EFFECT_CROSS_DISSOLVE = {
    "name": "Cross Dissolve",
    "uid": "FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265",
}

# FCP X built-in transitions (display name + FxPlug UID) used for mapping the
# ffmpeg xfade types. The UIDs come from Final Cut Pro's own Filters.bundle
# plugin list (every built-in FxTransition); Final Cut writes them with the
# ``FxPlug:`` prefix.
#
# Real-device verification (gpu-host 2026-12-22, DaVinci Resolve Studio
# 21.2.0.5 headless, 12 per-type FCPXML exports + a mixed 5-clip export):
# every FCPXML import succeeded and placed each transition item at the exact
# expected offset/duration.  Resolve's own transition names (TimelineItem
# GetName()/GetProperties()["TransitionType"]) are recorded below:
#   * Cross Dissolve -> "交叉叠化" / "Cross Dissolve" (exact)
#   * Fade To Color  -> "浸入颜色叠化" / "Dip To Color Dissolve"
#     (fadeblack matches Resolve's default black dip; fadewhite colour is
#      not encoded)
#   * Wipe           -> "边缘划像" / "Edge Wipe" (direction/softness not
#     encoded; the direction of Resolve's default Edge Wipe relative to the
#     ffmpeg wipe directions is not visually verified)
#   * Slide          -> "边缘划像" / "Edge Wipe"  (Resolve substitutes Edge
#     Wipe instead of a slide transition; NOT verified)
# Parameters that FCPXML does not encode (fadewhite colour, wipe direction /
# smoothness, slide direction) are recorded in ``parameter_fidelity``.
FCPXML_EFFECTS: dict[str, dict[str, Any]] = {
    "cross_dissolve": {
        "name": FCPXML_EFFECT_CROSS_DISSOLVE["name"],
        "uid": FCPXML_EFFECT_CROSS_DISSOLVE["uid"],
        "mapping": "exact",
        "verified_in_nle": True,
        "resolve_effect_name": "交叉叠化",
        "resolve_transition_type": "Cross Dissolve",
        "parameter_fidelity": "exact",
        "note": (
            "FCP built-in Cross Dissolve; DaVinci Resolve Studio 21.2.0.5 "
            "headless imports it as 交叉叠化 (Cross Dissolve) at the exact "
            "offsets/durations (Final Cut Pro not tested)"
        ),
    },
    "fade_to_color": {
        "name": "Fade To Color",
        "uid": "FxPlug:F779C565-486D-4633-8035-0374B4DB8F5C",
        "mapping": "closest_builtin",
        "verified_in_nle": True,
        "resolve_effect_name": "浸入颜色叠化",
        "resolve_transition_type": "Dip To Color Dissolve",
        "parameter_fidelity": "colour_not_encoded",
        "note": (
            "FCP built-in Fade To Color; DaVinci Resolve Studio 21.2.0.5 "
            "headless imports it as 浸入颜色叠化 (Dip To Color Dissolve) at "
            "the exact offsets/durations. Resolve uses the default (black) "
            "dip colour: fadeblack matches (parameter_fidelity="
            "default_black_matches), while fadewhite's white colour is not "
            "encoded (parameter_fidelity=colour_not_encoded) and must be set "
            "in the NLE (Final Cut Pro not tested)"
        ),
    },
    "wipe": {
        "name": "Wipe",
        "uid": "FxPlug:857E2FBA-98DB-411B-A88C-CE6ABC1F65D8",
        "mapping": "closest_builtin",
        "verified_in_nle": True,
        "resolve_effect_name": "边缘划像",
        "resolve_transition_type": "Edge Wipe",
        "parameter_fidelity": "direction_softness_not_encoded",
        "note": (
            "FCP built-in Wipe (edge wipe); DaVinci Resolve Studio 21.2.0.5 "
            "headless imports it as 边缘划像 (Edge Wipe) at the exact "
            "offsets/durations. wipeleft/wiperight/wipeup/wipedown and "
            "smoothleft/smoothright direction and softness parameters are "
            "not encoded (all import as the default Edge Wipe; Final Cut "
            "Pro not tested). The direction of Resolve's default Edge Wipe "
            "relative to the ffmpeg wipe directions is not visually verified "
            "(unknown)"
        ),
    },
    "slide": {
        "name": "Slide",
        "uid": "FxPlug:6AAB0D54-FCD8-4EBD-A62D-D352A5ED1648",
        "mapping": "closest_builtin",
        "verified_in_nle": False,
        "resolve_effect_name": "边缘划像",
        "resolve_transition_type": "Edge Wipe",
        "parameter_fidelity": "direction_not_encoded_resolve_substitutes_edge_wipe",
        "note": (
            "FCP built-in Slide. DaVinci Resolve Studio 21.2.0.5 headless "
            "imports it as 边缘划像 (Edge Wipe), NOT a slide transition, at "
            "the exact offsets/durations; direction parameters are not "
            "encoded. Treated as unverified in Resolve (Final Cut Pro not "
            "tested)"
        ),
    },
}
# Backwards-compatible aliases accepted when resolving a mapping value.
FCPXML_EFFECT_ALIASES: dict[str, str] = {
    "fade": "cross_dissolve",
    "dissolve": "cross_dissolve",
    "cross_dissolve": "cross_dissolve",
    "fade_to_color": "fade_to_color",
    "dip_to_color": "fade_to_color",
    "wipe": "wipe",
    "edge_wipe": "wipe",
    "slide": "slide",
}

# ffmpeg xfade types -> FCPXML effect registry key. All currently supported
# xfade transitions have a closest FCP built-in mapping; if a mapping is
# removed/unknown at runtime the exporter keeps the truthful approximate
# hard-cut fallback and records the type in
# ``transition_export.unsupported_types`` / ``effects_not_exported``.
FCPXML_TRANSITION_MAP: dict[str, str] = {
    "fade": "cross_dissolve",
    "dissolve": "cross_dissolve",
    "fadeblack": "fade_to_color",
    "fadewhite": "fade_to_color",
    "wipeleft": "wipe",
    "wiperight": "wipe",
    "wipeup": "wipe",
    "wipedown": "wipe",
    "slideleft": "slide",
    "slideright": "slide",
    "smoothleft": "wipe",
    "smoothright": "wipe",
}
# Per-transition overrides for the effect-level ``parameter_fidelity``.
# fadeblack matches Resolve's default black Dip To Color Dissolve, so it is
# not flagged as colour-lossy (fadewhite keeps colour_not_encoded).
FCPXML_TRANSITION_FIDELITY_OVERRIDES: dict[str, str] = {
    "fadeblack": "default_black_matches",
}

# CMX 3600 EDL only has a dissolve transition (``D NNN``); ffmpeg's dip-to-
# colour transitions are represented as dissolves with an EFFECT NAME comment.
# Wipes/slides have no faithful CMX 3600 mapping here and keep the approximate
# hard-cut fallback with ``effects_not_exported``.
EDL_DISSOLVE_TRANSITION_TYPES = frozenset(
    {"fade", "dissolve", "fadeblack", "fadewhite"}
)
EDL_EFFECT_NAMES: dict[str, str] = {
    "fade": "CROSS DISSOLVE",
    "dissolve": "CROSS DISSOLVE",
    "fadeblack": "DIP TO BLACK",
    "fadewhite": "DIP TO WHITE",
}
# Real-device verification (gpu-host 2026-12-22, DaVinci Resolve Studio
# 21.2.0.5 headless): MediaPool.ImportTimelineFromFile() DOES accept EDL files
# (the scripting API documents AAF/EDL/XML/FCPXML/DRT/ADL/OTIO).  The two-line
# CMX 3600 dissolve EDL sample (fade 12 + fadeblack 6 and a dissolve-only
# sample) imported as a timeline with Cross Dissolve (交叉叠化) at the exact
# expected transition offsets/durations and matching total frames, but:
#   * Resolve centers the dissolve: clip edit points sit at rec_in + dur/2
#     (half the dissolve length later than the FCPXML layout), with the
#     transition item still spanning [rec_in, rec_in + dur];
#   * the clips are offline (no media pool items; ``* SOURCE FILE`` comments
#     are ignored), the timeline defaults to 1920x1080 and the audio track is
#     empty (the EDL carries no audio events);
#   * the ``* EFFECT NAME: DIP TO BLACK/WHITE`` comment is ignored: fadeblack/
#     fadewhite import as a plain Cross Dissolve, so the colour dip is NOT
#     represented.
EDL_DISSOLVE_VERIFICATION: dict[str, dict[str, Any]] = {
    "fade": {
        "verified_in_nle": True,
        "resolve_effect_name": "交叉叠化",
        "resolve_transition_type": "Cross Dissolve",
        "parameter_fidelity": "center_aligned_offline_default_1080p_no_audio",
    },
    "dissolve": {
        "verified_in_nle": True,
        "resolve_effect_name": "交叉叠化",
        "resolve_transition_type": "Cross Dissolve",
        "parameter_fidelity": "center_aligned_offline_default_1080p_no_audio",
    },
    "fadeblack": {
        "verified_in_nle": False,
        "resolve_effect_name": "交叉叠化",
        "resolve_transition_type": "Cross Dissolve",
        "parameter_fidelity": "dip_colour_not_represented",
    },
    "fadewhite": {
        "verified_in_nle": False,
        "resolve_effect_name": "交叉叠化",
        "resolve_transition_type": "Cross Dissolve",
        "parameter_fidelity": "dip_colour_not_represented",
    },
}
EDL_MAX_DISSOLVE_FRAMES = 999
RESOLVE_VERIFIED_WITH = (
    "DaVinci Resolve Studio 21.2.0.5 headless FCPXML import "
    "(gpu-host, 2026-12-22; Final Cut Pro not tested)"
)
RESOLVE_EDL_VERIFIED_WITH = (
    "DaVinci Resolve Studio 21.2.0.5 headless EDL import "
    "(gpu-host, 2026-12-22; Resolve centers dissolves, clips are offline, "
    "timeline defaults to 1920x1080 and has no audio events; Final Cut Pro "
    "not tested)"
)


def _fcpxml_effect_spec(mapping_value: Any) -> dict[str, Any] | None:
    if not isinstance(mapping_value, str):
        return None
    key = FCPXML_EFFECT_ALIASES.get(mapping_value, mapping_value)
    return FCPXML_EFFECTS.get(key)


def _transition_mapping_entry(fmt: str, transition_type: str) -> dict[str, Any]:
    if fmt == "fcpxml":
        spec = _fcpxml_effect_spec(FCPXML_TRANSITION_MAP.get(transition_type))
        if spec is None:
            return {
                "type": transition_type,
                "effect_name": None,
                "effect_uid": None,
                "mapping": "unsupported",
                "verified_in_nle": False,
                "verification_level": "unverified",
                "resolve_effect_name": None,
                "resolve_transition_type": None,
                "parameter_fidelity": None,
                "note": "no FCPXML transition mapping; approximate hard-cut fallback",
            }
        fidelity = FCPXML_TRANSITION_FIDELITY_OVERRIDES.get(
            transition_type, spec.get("parameter_fidelity")
        )
        verified = bool(spec["verified_in_nle"])
        if not verified:
            level = "unverified"
        elif fidelity in (None, "exact", "default_black_matches"):
            level = "exact"
        else:
            level = "with_caveats"
        return {
            "type": transition_type,
            "effect_name": spec["name"],
            "effect_uid": spec["uid"],
            "mapping": spec["mapping"],
            "verified_in_nle": verified,
            "verification_level": level,
            "resolve_effect_name": spec.get("resolve_effect_name"),
            "resolve_transition_type": spec.get("resolve_transition_type"),
            "parameter_fidelity": fidelity,
            "note": spec["note"],
        }
    if transition_type in EDL_DISSOLVE_TRANSITION_TYPES:
        verification = EDL_DISSOLVE_VERIFICATION.get(transition_type, {})
        approximate_colour = transition_type in ("fadeblack", "fadewhite")
        note = (
            "CMX 3600 two-line dissolve event (zero-length C from line + D NNN "
            "to line) with EFFECT NAME comment"
        )
        if approximate_colour:
            note += (
                "; dip-to-colour is only approximated by a standard dissolve: "
                "DaVinci Resolve Studio 21.2.0.5 ignores the EFFECT NAME "
                "comment and imports a plain Cross Dissolve (交叉叠化), so "
                "the colour dip is not represented"
            )
        else:
            note += (
                "; DaVinci Resolve Studio 21.2.0.5 headless imports the "
                "two-line event as 交叉叠化 (Cross Dissolve) at the exact "
                "transition offsets/durations, but centers the dissolve "
                "(clip edit points shift by half its length), ties clips "
                "offline, defaults to 1920x1080 and leaves the audio track "
                "empty"
            )
        note += "; Final Cut Pro not tested"
        verified = bool(verification.get("verified_in_nle"))
        fidelity = verification.get("parameter_fidelity")
        if not verified:
            level = "unverified"
        elif fidelity in (None, "exact"):
            level = "exact"
        else:
            level = "with_caveats"
        return {
            "type": transition_type,
            "effect_name": EDL_EFFECT_NAMES[transition_type],
            "effect_uid": None,
            "mapping": (
                "approximate_dissolve" if approximate_colour else "cmx3600_dissolve"
            ),
            "verified_in_nle": verified,
            "verification_level": level,
            "resolve_effect_name": verification.get("resolve_effect_name"),
            "resolve_transition_type": verification.get("resolve_transition_type"),
            "parameter_fidelity": fidelity,
            "note": note,
        }
    return {
        "type": transition_type,
        "effect_name": None,
        "effect_uid": None,
        "mapping": "unsupported",
        "verified_in_nle": False,
        "verification_level": "unverified",
        "resolve_effect_name": None,
        "resolve_transition_type": None,
        "parameter_fidelity": None,
        "note": "CMX 3600 dissolve export does not map this transition type",
    }


def _fps_fraction(fps: float) -> Fraction:
    return Fraction(float(fps)).limit_denominator(100000)


def _frames_time(frames: int, fps: float) -> str:
    frames = int(frames)
    if frames == 0:
        return "0s"
    frac = _fps_fraction(fps)
    return f"{frames * frac.denominator}/{frac.numerator}s"


def _frame_duration(fps: float) -> str:
    frac = _fps_fraction(fps)
    return f"{frac.denominator}/{frac.numerator}s"


def _file_uri(path: str) -> str:
    text = str(path)
    if re.match(r"^[A-Za-z]:[\\/]", text):
        normalized = text.replace("\\", "/")
        return "file:///" + quote(normalized, safe="/:")
    if text.startswith("/"):
        return "file://" + quote(text, safe="/:")
    return quote(text, safe="/:")


def _edl_tc(frames: int, fps: float) -> str:
    rate = max(1, round(fps))
    frames = max(0, int(frames))
    total_seconds, ff = divmod(frames, rate)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{ff:02d}"


def _export_warning(ctx: dict[str, Any]) -> str | None:
    effects = ctx.get("effects_not_exported") or []
    if not effects:
        return None
    return (
        "effects not represented in this FCPXML/EDL export: "
        + ", ".join(effects)
        + "; layout is approximate hard-cut 1x (see effects_not_exported)"
    )


def build_export_context(
    db, settings, ep_row, cut_row, *, fmt: str = "fcpxml"
) -> dict[str, Any]:
    series = series_row(db, ep_row["series_id"])
    timeline, clip_infos, _ = build_cut_timeline(db, settings, ep_row, cut_row)
    tracks, resolved_tracks = resolve_cut_tracks(db, settings, ep_row, cut_row)
    fps = float(timeline.fps)
    entries: list[dict[str, Any]] = []
    effects_not_exported: list[str] = []
    has_speed = any(abs(clip.speed - 1.0) > 1e-9 for clip in timeline.clips)
    has_transitions = any(
        transition.type != "cut" for transition in timeline.transitions
    )
    has_overlays = bool(timeline.overlays)
    has_video_effects = (
        timeline.video_effects is not None and not timeline.video_effects.is_noop
    )
    has_clip_video_effects = any(
        clip.video_effects is not None and not clip.video_effects.is_noop
        for clip in timeline.clips
    )
    has_clip_overlays = any(bool(clip.overlays) for clip in timeline.clips)
    transition_types = sorted(
        {
            transition.type
            for transition in timeline.transitions
            if transition.type != "cut"
        }
    )
    if fmt == "fcpxml":
        unsupported_transition_types = sorted(
            {
                transition_type
                for transition_type in transition_types
                if _fcpxml_effect_spec(FCPXML_TRANSITION_MAP.get(transition_type))
                is None
            }
        )
    else:
        unsupported_transition_types = sorted(
            {
                transition_type
                for transition_type in transition_types
                if transition_type not in EDL_DISSOLVE_TRANSITION_TYPES
            }
        )
    transition_mappings = [
        _transition_mapping_entry(fmt, transition_type)
        for transition_type in transition_types
    ]
    edl_duration_overflow = [
        transition.duration_frames
        for transition in timeline.transitions
        if transition.type != "cut"
        and int(transition.duration_frames) > EDL_MAX_DISSOLVE_FRAMES
    ]
    # FCPXML can represent transitions as <transition> elements with the real
    # overlapping timeline (outgoing clip is shortened by the overlap and its
    # trimmed tail becomes the transition handle). EDL can represent dissolve
    # transitions as CMX 3600 ``D NNN`` events (see
    # ``EDL_DISSOLVE_TRANSITION_TYPES``). Anything else (speed, overlays,
    # finishing filters, unsupported transition types, or an EDL dissolve longer
    # than 999 frames) keeps the truthful approximate hard-cut 1x layout with
    # ``effects_not_exported``.
    other_non_exported: list[str] = []
    if has_speed:
        other_non_exported.append("speed")
    if has_overlays:
        other_non_exported.append("overlays")
    if has_video_effects:
        other_non_exported.append("video_effects")
    if has_clip_video_effects:
        other_non_exported.append("clip_video_effects")
    if has_clip_overlays:
        other_non_exported.append("clip_overlays")
    native_transitions = (
        has_transitions
        and not unsupported_transition_types
        and not other_non_exported
        and not (fmt == "edl" and edl_duration_overflow)
    )
    overlap_by_boundary: dict[int, int] = {}
    if native_transitions:
        for index, clip in enumerate(timeline.clips):
            outgoing = (
                timeline.transitions[index].duration_frames
                if index < len(timeline.transitions)
                and index < len(timeline.clips) - 1
                and timeline.transitions[index].type != "cut"
                else 0
            )
            if outgoing:
                if clip.effective_frames - outgoing <= 0:
                    native_transitions = False
                    break
                overlap_by_boundary[index] = outgoing
    transition_items: list[dict[str, Any]] = []
    if native_transitions:
        effects_not_exported = []
        export_layout = (
            "fcpxml_transitions" if fmt == "fcpxml" else "edl_dissolves"
        )
    else:
        if has_speed:
            effects_not_exported.append("speed")
        if has_transitions:
            effects_not_exported.append("transitions")
        if has_overlays:
            effects_not_exported.append("overlays")
        if has_video_effects:
            effects_not_exported.append("video_effects")
        if has_clip_video_effects:
            effects_not_exported.append("clip_video_effects")
        if has_clip_overlays:
            effects_not_exported.append("clip_overlays")
        export_layout = (
            "approximate_hard_cut_1x" if effects_not_exported else "source_hard_cut"
        )
        overlap_by_boundary = {}

    # Sequential offsets.  Approximate layout ignores overlaps/speed; the
    # native FCPXML transition layout uses butt-cut clips whose visible
    # duration is shortened by the outgoing transition overlap, so the next
    # clip starts exactly at the cut (= transition offset) and the trimmed tail
    # acts as the FCPXML transition handle.
    cursor = 0
    if timeline.intro is not None:
        intro_frames = round(timeline.intro.duration_sec * fps)
        entries.append(
            {
                "kind": "bookend",
                "bookend_kind": "intro",
                "name": "intro",
                "render_id": "intro",
                "path": timeline.intro.path,
                "start_frames": 0,
                "source_duration_frames": intro_frames,
                "effective_frames": intro_frames,
                "offset_frames": cursor,
                "has_audio": timeline.intro.has_audio,
            }
        )
        cursor += intro_frames
    for index, clip in enumerate(timeline.clips):
        outgoing = overlap_by_boundary.get(index, 0)
        visible_frames = clip.effective_frames - outgoing
        entry_offset = cursor
        entry = {
            "kind": "clip",
            "clip_index": index,
            "name": clip.render_id,
            "render_id": clip.render_id,
            "path": clip.path,
            "start_frames": clip.source_start_frame,
            "source_duration_frames": clip.total_frames,
            "effective_frames": visible_frames,
            "configured_effective_frames": clip.effective_frames,
            "offset_frames": entry_offset,
            "has_audio": clip.has_audio,
            "transition_out_frames": outgoing,
        }
        if clip.speed != 1.0:
            entry["configured_speed"] = clip.speed
            entry["exported_speed"] = 1.0
        if clip.video_effects is not None and not clip.video_effects.is_noop:
            entry["configured_video_effects"] = clip.video_effects.to_dict()
        if clip.overlays:
            entry["configured_overlays"] = [
                overlay.to_dict() for overlay in clip.overlays
            ]
        entries.append(entry)
        cursor = entry_offset + visible_frames
        if outgoing:
            transition = timeline.transitions[index]
            mapping = _transition_mapping_entry(fmt, transition.type)
            transition_items.append(
                {
                    "boundary_index": index,
                    "after_clip": clip.render_id,
                    "before_clip": timeline.clips[index + 1].render_id,
                    "type": transition.type,
                    "effect_name": mapping["effect_name"],
                    "effect_uid": mapping["effect_uid"],
                    "mapping": mapping["mapping"],
                    "mapping_note": mapping["note"],
                    "verified_in_nle": mapping["verified_in_nle"],
                    "verification_level": mapping.get("verification_level"),
                    "resolve_effect_name": mapping.get("resolve_effect_name"),
                    "resolve_transition_type": mapping.get(
                        "resolve_transition_type"
                    ),
                    "parameter_fidelity": mapping.get("parameter_fidelity"),
                    "edl_effect_name": (
                        EDL_EFFECT_NAMES.get(transition.type)
                        if fmt == "edl"
                        else None
                    ),
                    "offset_frames": cursor,
                    "duration_frames": outgoing,
                }
            )
    if timeline.outro is not None:
        outro_frames = round(timeline.outro.duration_sec * fps)
        entries.append(
            {
                "kind": "bookend",
                "bookend_kind": "outro",
                "name": "outro",
                "render_id": "outro",
                "path": timeline.outro.path,
                "start_frames": 0,
                "source_duration_frames": outro_frames,
                "effective_frames": outro_frames,
                "offset_frames": cursor,
                "has_audio": timeline.outro.has_audio,
            }
        )
        cursor += outro_frames
    total_frames = cursor
    width = int(col(series, "width", 1376) or 1376)
    height = int(col(series, "height", 768) or 768)
    exported_effects = []
    seen_effects: set[tuple[Any, Any]] = set()
    for item in transition_items:
        key = (item.get("effect_name"), item.get("effect_uid"))
        if key in seen_effects:
            continue
        seen_effects.add(key)
        exported_effects.append(
            {
                "effect_name": item.get("effect_name"),
                "effect_uid": item.get("effect_uid"),
                "verified_in_nle": bool(item.get("verified_in_nle")),
            }
        )
    verified_exported = sorted(
        {
            str(effect["effect_name"])
            for effect in exported_effects
            if effect["verified_in_nle"] and effect["effect_name"]
        }
    )
    unverified_exported = sorted(
        {
            str(effect["effect_name"])
            for effect in exported_effects
            if not effect["verified_in_nle"] and effect["effect_name"]
        }
    )
    all_exported_verified = bool(
        native_transitions
        and fmt in ("fcpxml", "edl")
        and exported_effects
        and all(effect["verified_in_nle"] for effect in exported_effects)
    )
    # ``parameter_fidelity`` values that carry no information loss (exact
    # mapping, or fadeblack matching Resolve's default black dip) are not
    # reported as caveats.
    fidelity_without_loss = {"exact", "default_black_matches"}
    nle_import_caveats: list[str] = []
    for item in transition_items:
        fidelity = item.get("parameter_fidelity")
        if (
            fidelity
            and fidelity not in fidelity_without_loss
            and fidelity not in nle_import_caveats
        ):
            nle_import_caveats.append(str(fidelity))
    if not all_exported_verified:
        verification_level = "unverified"
    elif nle_import_caveats:
        verification_level = "with_caveats"
    else:
        verification_level = "exact"
    nle_import_exact = bool(all_exported_verified and not nle_import_caveats)
    verified_with: str | None = None
    if all_exported_verified:
        if fmt == "fcpxml":
            verified_with = RESOLVE_VERIFIED_WITH
        elif fmt == "edl":
            verified_with = RESOLVE_EDL_VERIFIED_WITH
        if verified_with is not None and nle_import_caveats:
            caveat_label = (
                "parameters not encoded"
                if fmt == "fcpxml"
                else "caveats"
            )
            verified_with = (
                f"{verified_with}; {caveat_label}: "
                + ", ".join(nle_import_caveats)
            )
    if native_transitions and fmt == "fcpxml":
        transition_mode = "fcpxml_transition"
        transition_note = (
            "FCPXML transitions export video transitions; audio acrossfades "
            "are not represented (audio is hard-cut). DaVinci Resolve Studio "
            "21.2.0.5 headless imported every mapped effect at the exact "
            "offsets/durations: Cross Dissolve (交叉叠化), Fade To Color "
            "(浸入颜色叠化 / Dip To Color Dissolve) and Wipe (边缘划像 / Edge "
            "Wipe) are verified; Slide is NOT verified because Resolve "
            "substitutes Edge Wipe (边缘划像) instead of a slide. Parameters "
            "not encoded in FCPXML (fadewhite colour, wipe direction/softness, "
            "slide direction) are listed in parameter_fidelity / "
            "nle_import_caveats; Final Cut Pro was not tested."
        )
    elif native_transitions and fmt == "edl":
        transition_mode = "edl_dissolve"
        transition_note = (
            "CMX 3600 EDL dissolve export: incoming clip events use 'D NNN' "
            "with record-in at the transition offset and an EFFECT NAME "
            "comment; audio acrossfades are not represented. DaVinci Resolve "
            "Studio 21.2.0.5 headless imported the two-line dissolve events "
            "as Cross Dissolve (交叉叠化) at the exact transition "
            "offsets/durations and frame count, but centers dissolves (clip "
            "edit points shift by half the dissolve length), leaves clips "
            "offline, defaults to 1920x1080 and has an empty audio track. The "
            "EFFECT NAME DIP TO BLACK/WHITE comment is ignored (plain Cross "
            "Dissolve), so fadeblack/fadewhite stay unverified/approximate. "
            "Final Cut Pro was not tested."
        )
    else:
        transition_mode = "approximate_hard_cut" if has_transitions else "none"
        transition_note = None
    return {
        "timeline": timeline,
        "clip_infos": clip_infos,
        "tracks": tracks,
        "resolved_tracks": resolved_tracks,
        "entries": entries,
        "fps": fps,
        "total_frames": total_frames,
        "total_duration_sec": total_frames / fps if fps else 0.0,
        "effects_not_exported": effects_not_exported,
        "export_layout": export_layout,
        "transitions": transition_items,
        "transition_export": {
            "format": fmt,
            "mode": transition_mode,
            "video_transitions_exported": bool(native_transitions),
            # Verification facts from DaVinci Resolve Studio 21.2.0.5 headless
            # (gpu-host, 2026-12-22; see docs/NLE_IMPORT_VERIFICATION.md):
            # every FCPXML transition type imported at the exact
            # offsets/durations; Cross Dissolve, Dip To Color Dissolve (Fade To
            # Color) and Edge Wipe (Wipe) are verified, while FCP Slide is
            # substituted by Edge Wipe and stays unverified.  EDL dissolves
            # import as Cross Dissolve at the exact offsets/durations but with
            # center-aligned edits / offline clips / default 1920x1080 / no
            # audio track (fadeblack/fadewhite stay unverified).  Final Cut
            # Pro was not exercised.
            # ``nle_import_verified`` is true only when every effect used is
            # verified (see nle_import_verified_effects); ``nle_import_exact``
            # / ``nle_import_verification_level`` distinguish exact
            # verification from verified-with-caveats so callers do not need
            # to inspect ``nle_import_caveats`` manually.
            "nle_import_verified": all_exported_verified,
            "nle_import_exact": nle_import_exact,
            "nle_import_verification_level": verification_level,
            "nle_import_verified_with": verified_with,
            "nle_import_verified_effects": verified_exported,
            "nle_unverified_effects": unverified_exported,
            "nle_import_caveats": nle_import_caveats,
            "count": len(transition_items),
            "audio_crossfades_exported": False,
            "edl_dissolve_exported": bool(native_transitions and fmt == "edl"),
            "edl_standard": "CMX 3600" if fmt == "edl" else None,
            "edl_duration_overflow_frames": edl_duration_overflow,
            "unsupported_types": unsupported_transition_types,
            "mappings": transition_mappings,
            "note": transition_note,
        },
        "width": width,
        "height": height,
        "series": series,
    }


def render_fcpxml(ctx: dict[str, Any], ep_row, cut_row) -> str:
    fps = ctx["fps"]
    total_frames = ctx["total_frames"]
    root = ET.Element("fcpxml", {"version": "1.11"})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": "FFVideoFormatRateUndefined",
            "frameDuration": _frame_duration(fps),
            "width": str(ctx["width"]),
            "height": str(ctx["height"]),
        },
    )
    next_ref = 2
    entry_refs: list[str] = []
    for entry in ctx["entries"]:
        ref = f"r{next_ref}"
        next_ref += 1
        entry_refs.append(ref)
        asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": ref,
                "name": entry["name"],
                "start": "0s",
                "duration": _frames_time(entry["source_duration_frames"], fps),
                "hasVideo": "1",
                "hasAudio": "1" if entry["has_audio"] else "0",
                "format": "r1",
            },
        )
        ET.SubElement(
            asset,
            "media-rep",
            {"kind": "original-media", "src": _file_uri(entry["path"])},
        )
    audio_refs: list[tuple[str, str]] = []
    for track in ctx["resolved_tracks"]:
        ref = f"r{next_ref}"
        next_ref += 1
        name = f"{track['track_type']}:{track['asset_id']}:v{track['version']}"
        audio_refs.append((ref, name))
        asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": ref,
                "name": name,
                "start": "0s",
                "duration": _frames_time(total_frames, fps),
                "hasVideo": "0",
                "hasAudio": "1",
            },
        )
        ET.SubElement(
            asset,
            "media-rep",
            {"kind": "original-media", "src": _file_uri(track["path"])},
        )
    transitions = list(ctx.get("transitions") or [])
    effect_refs: dict[tuple[str, str], str] = {}
    for transition in transitions:
        effect_name = str(transition.get("effect_name") or "")
        effect_uid = str(transition.get("effect_uid") or "")
        key = (effect_name, effect_uid)
        if not effect_name or not effect_uid or key in effect_refs:
            continue
        effect_ref = f"r{next_ref}"
        next_ref += 1
        effect_refs[key] = effect_ref
        ET.SubElement(
            resources,
            "effect",
            {
                "id": effect_ref,
                "name": effect_name,
                "uid": effect_uid,
            },
        )
    transitions_by_boundary: dict[int, dict[str, Any]] = {
        int(item["boundary_index"]): item for item in transitions
    }
    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": safe_segment(ep_row["id"])})
    project = ET.SubElement(
        event,
        "project",
        {"name": f"{safe_segment(ep_row['id'])}_cut_{safe_segment(cut_row['id'])}_v{cut_row['version']}"},
    )
    sequence = ET.SubElement(
        project,
        "sequence",
        {
            "format": "r1",
            "duration": _frames_time(total_frames, fps),
            "tcStart": "0s",
            "tcFormat": "NDF",
            "audioLayout": "stereo",
            "audioRate": "48k",
        },
    )
    spine = ET.SubElement(sequence, "spine")
    first_clip = None
    for entry, ref in zip(ctx["entries"], entry_refs, strict=False):
        element = ET.SubElement(
            spine,
            "asset-clip",
            {
                "ref": ref,
                "offset": _frames_time(entry["offset_frames"], fps),
                "name": entry["name"],
                "start": _frames_time(entry["start_frames"], fps),
                "duration": _frames_time(entry["effective_frames"], fps),
                "tcFormat": "NDF",
            },
        )
        if first_clip is None:
            first_clip = element
        clip_index = entry.get("clip_index")
        transition = (
            transitions_by_boundary.get(int(clip_index))
            if clip_index is not None
            else None
        )
        transition_effect_ref = (
            effect_refs.get(
                (
                    str(transition.get("effect_name") or ""),
                    str(transition.get("effect_uid") or ""),
                )
            )
            if transition is not None
            else None
        )
        if transition is not None and transition_effect_ref is not None:
            transition_el = ET.SubElement(
                spine,
                "transition",
                {
                    "name": transition["effect_name"],
                    "offset": _frames_time(transition["offset_frames"], fps),
                    "duration": _frames_time(transition["duration_frames"], fps),
                },
            )
            ET.SubElement(
                transition_el,
                "filter-video",
                {"ref": transition_effect_ref, "name": transition["effect_name"]},
            )
    parent = first_clip if first_clip is not None else spine
    for ref, name in audio_refs:
        ET.SubElement(
            parent,
            "asset-clip",
            {
                "ref": ref,
                "lane": "-1",
                "offset": "0s",
                "start": "0s",
                "duration": _frames_time(total_frames, fps),
                "name": name,
                "tcFormat": "NDF",
            },
        )
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def validate_fcpxml(text: str, ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, detail: Any = None):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    try:
        root = ET.fromstring(text)
        parsed = True
    except ET.ParseError as exc:
        root = None
        parsed = False
        add("xml_parse", False, str(exc))
    if parsed:
        add("xml_parse", True)
        add("root_fcpxml", root.tag == "fcpxml", root.tag)
        add("version_attribute", bool(root.get("version")), root.get("version"))
        resources = root.find("resources")
        fmt = resources.find("format") if resources is not None else None
        add(
            "resources_format",
            fmt is not None
            and bool(fmt.get("frameDuration"))
            and bool(fmt.get("width"))
            and bool(fmt.get("height")),
            fmt.attrib if fmt is not None else None,
        )
        assets = {
            asset.get("id")
            for asset in (resources.findall("asset") if resources is not None else [])
        }
        sequence = root.find("./library/event/project/sequence")
        add("sequence_present", sequence is not None)
        if sequence is not None:
            expected_duration = _frames_time(ctx["total_frames"], ctx["fps"])
            actual_duration = sequence.get("duration")
            add(
                "sequence_duration_matches",
                actual_duration == expected_duration,
                {"expected": expected_duration, "actual": actual_duration},
            )
            add(
                "sequence_duration_format",
                bool(actual_duration and _FCPXML_TIME_RE.match(actual_duration)),
                actual_duration,
            )
            spine = sequence.find("spine")
            main_clips = spine.findall("asset-clip") if spine is not None else []
            audio_lanes = [
                nested
                for clip in main_clips
                for nested in clip.findall("asset-clip")
                if nested.get("lane") == "-1"
            ]
            expected_names = [entry["name"] for entry in ctx["entries"]]
            actual_names = [clip.get("name") for clip in main_clips]
            add(
                "clip_count_matches",
                len(main_clips) == len(ctx["entries"]),
                {"expected": len(ctx["entries"]), "actual": len(main_clips)},
            )
            add(
                "clip_names_match",
                actual_names == expected_names,
                {"expected": expected_names, "actual": actual_names},
            )
            add(
                "audio_lane_count_matches",
                len(audio_lanes) == len(ctx["resolved_tracks"]),
                {
                    "expected": len(ctx["resolved_tracks"]),
                    "actual": len(audio_lanes),
                },
            )
            refs_ok = all(
                clip.get("ref") in assets for clip in [*main_clips, *audio_lanes]
            )
            add("clip_refs_resolve", refs_ok)
            times = []
            for clip in main_clips:
                times.extend(
                    [clip.get("offset"), clip.get("start"), clip.get("duration")]
                )
            time_ok = all(t and _FCPXML_TIME_RE.match(t) for t in times)
            add("time_values_parse", time_ok)
            media_reps = (
                resources.findall("./asset/media-rep")
                if resources is not None
                else []
            )
            add(
                "media_links_present",
                len(media_reps) >= len(ctx["entries"])
                and all((rep.get("src") or "").startswith("file://") for rep in media_reps),
                len(media_reps),
            )
            expected_transitions = list(ctx.get("transitions") or [])
            if expected_transitions:
                spine_children = list(spine) if spine is not None else []
                transition_els = [
                    child for child in spine_children if child.tag == "transition"
                ]
                add(
                    "transition_count_matches",
                    len(transition_els) == len(expected_transitions),
                    {
                        "expected": len(expected_transitions),
                        "actual": len(transition_els),
                    },
                )
                effect_elements = {
                    eff.get("id"): eff
                    for eff in (
                        resources.findall("effect")
                        if resources is not None
                        else []
                    )
                }
                transition_times_ok = True
                transitions_match = True
                transitions_resolve = True
                effect_uids_match = True
                boundaries_match = True
                handles_ok = True
                by_name = {entry["name"]: entry for entry in ctx["entries"]}
                for element, expected in zip(
                    transition_els, expected_transitions, strict=False
                ):
                    offset = element.get("offset")
                    duration = element.get("duration")
                    if not (
                        offset
                        and duration
                        and _FCPXML_TIME_RE.match(offset)
                        and _FCPXML_TIME_RE.match(duration)
                    ):
                        transition_times_ok = False
                    if (
                        offset != _frames_time(expected["offset_frames"], ctx["fps"])
                        or duration
                        != _frames_time(expected["duration_frames"], ctx["fps"])
                        or element.get("name") != expected["effect_name"]
                    ):
                        transitions_match = False
                    filter_video = element.find("filter-video")
                    effect_el = (
                        effect_elements.get(filter_video.get("ref"))
                        if filter_video is not None
                        else None
                    )
                    if (
                        filter_video is None
                        or effect_el is None
                        or filter_video.get("name") != expected["effect_name"]
                        or effect_el.get("name") != expected["effect_name"]
                    ):
                        transitions_resolve = False
                    expected_uid = expected.get("effect_uid")
                    if (
                        effect_el is None
                        or (expected_uid is not None and effect_el.get("uid") != expected_uid)
                    ):
                        effect_uids_match = False
                    index = spine_children.index(element)
                    previous = (
                        spine_children[index - 1] if index > 0 else None
                    )
                    following = (
                        spine_children[index + 1]
                        if index + 1 < len(spine_children)
                        else None
                    )
                    if (
                        previous is None
                        or following is None
                        or previous.tag != "asset-clip"
                        or following.tag != "asset-clip"
                        or previous.get("name") != expected["after_clip"]
                        or following.get("name") != expected["before_clip"]
                    ):
                        boundaries_match = False
                    outgoing = by_name.get(expected["after_clip"])
                    incoming = by_name.get(expected["before_clip"])
                    if outgoing is None or incoming is None:
                        handles_ok = False
                        continue
                    out_point = (
                        outgoing["start_frames"] + outgoing["effective_frames"]
                    )
                    tail_handle = (
                        outgoing["source_duration_frames"] - out_point
                    )
                    if tail_handle < expected["duration_frames"]:
                        handles_ok = False
                    if (
                        outgoing["offset_frames"] + outgoing["effective_frames"]
                        != expected["offset_frames"]
                        or expected["offset_frames"] != incoming["offset_frames"]
                    ):
                        handles_ok = False
                add("transition_times_parse", transition_times_ok)
                add("transition_fields_match", transitions_match)
                add("transition_effects_resolve", transitions_resolve)
                add("transition_effect_uids_match", effect_uids_match)
                add("transition_boundaries_match", boundaries_match)
                add("transition_handles_fit", handles_ok)
    passed = all(check["passed"] for check in checks)
    return {"passed": passed, "checks": checks, "format": "fcpxml"}


def render_edl(ctx: dict[str, Any], ep_row, cut_row) -> str:
    fps = ctx["fps"]
    header = [
        f"TITLE: {safe_segment(ep_row['id'])}_CUT_{safe_segment(cut_row['id'])}_V{cut_row['version']}",
        "FCM: NON-DROP FRAME",
        f"* TELA EPISODE: {ep_row['id']}",
        f"* TELA CUT ID: {cut_row['id']}",
        f"* TELA CUT VERSION: {cut_row['version']}",
        f"* TELA FPS: {fps}",
        f"* TELA TOTAL FRAMES: {ctx['total_frames']}",
        "",
    ]
    lines = list(header)
    transitions_by_boundary = {
        int(item["boundary_index"]): item
        for item in (ctx.get("transitions") or [])
    }
    entries = list(ctx["entries"])
    previous_entry = None
    for index, entry in enumerate(ctx["entries"], start=1):
        src_in = _edl_tc(entry["start_frames"], fps)
        src_out = _edl_tc(
            entry["start_frames"] + entry["effective_frames"], fps
        )
        rec_in = _edl_tc(entry["offset_frames"], fps)
        rec_out = _edl_tc(entry["offset_frames"] + entry["effective_frames"], fps)
        clip_index = entry.get("clip_index")
        transition = (
            transitions_by_boundary.get(int(clip_index) - 1)
            if clip_index is not None and int(clip_index) > 0
            else None
        )
        if transition is not None:
            duration = int(transition["duration_frames"])
            outgoing = previous_entry or entries[index - 2]
            outgoing_src_out = _edl_tc(
                outgoing["start_frames"] + outgoing["effective_frames"], fps
            )
            cut_tc = rec_in
            # Standard CMX 3600 two-line dissolve: a zero-length cut event for
            # the outgoing clip (same event number), then the incoming D NNN
            # event. Record-in of both lines is the dissolve start (= cut).
            lines.append(
                f"{index:03d}  AX       V     C        "
                f"{outgoing_src_out} {outgoing_src_out} {cut_tc} {cut_tc}"
            )
            lines.append(
                f"{index:03d}  AX       V     D    {duration:03d} "
                f"{src_in} {src_out} {rec_in} {rec_out}"
            )
            lines.append(f"* FROM CLIP NAME: {outgoing['name']}")
            lines.append(f"* TO CLIP NAME: {entry['name']}")
            effect_name = (
                transition.get("edl_effect_name")
                or transition.get("effect_name")
                or "CROSS DISSOLVE"
            )
            lines.append(f"* SOURCE FILE: {outgoing['path']}")
            lines.append(f"* SOURCE FILE: {entry['path']}")
            lines.append(f"* EFFECT NAME: {effect_name}")
            previous_entry = entry
            continue
        else:
            lines.append(
                f"{index:03d}  AX       V     C        {src_in} {src_out} {rec_in} {rec_out}"
            )
            lines.append(f"* FROM CLIP NAME: {entry['name']}")
            lines.append(f"* SOURCE FILE: {entry['path']}")
        previous_entry = entry
    for track in ctx["resolved_tracks"]:
        lines.append(
            f"* AUDIO TRACK: {track['track_type']} asset={track['asset_id']} "
            f"v{track['version']} path={track['path']}"
        )
    return "\n".join(lines) + "\n"


def validate_edl(text: str, ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, detail: Any = None):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    lines = [line.rstrip("\n") for line in text.splitlines()]
    add("title_present", any(line.startswith("TITLE:") for line in lines))
    add(
        "fcm_non_drop_frame",
        any(line.strip() == "FCM: NON-DROP FRAME" for line in lines),
    )
    event_groups: list[dict[str, Any]] = []
    current_group: dict[str, Any] | None = None
    for line in lines:
        match = _EDL_EVENT_RE.match(line.strip())
        if match:
            groups = match.groups()
            number = groups[0]
            if current_group is None or current_group["number"] != number:
                current_group = {
                    "number": number,
                    "lines": [],
                    "from_names": [],
                    "to_names": [],
                    "effect_names": [],
                    "source_files": [],
                }
                event_groups.append(current_group)
            current_group["lines"].append(groups)
        elif current_group is not None and line.startswith("* FROM CLIP NAME:"):
            current_group["from_names"].append(line.split(":", 1)[1].strip())
        elif current_group is not None and line.startswith("* TO CLIP NAME:"):
            current_group["to_names"].append(line.split(":", 1)[1].strip())
        elif current_group is not None and line.startswith("* EFFECT NAME:"):
            current_group["effect_names"].append(line.split(":", 1)[1].strip())
        elif current_group is not None and line.startswith("* SOURCE FILE:"):
            current_group["source_files"].append(line.split(":", 1)[1].strip())
    expected_entries = list(ctx["entries"])
    expected_names = [entry["name"] for entry in expected_entries]
    expected_transitions = list(ctx.get("transitions") or [])
    expected_transition_by_boundary = {
        int(item["boundary_index"]): item for item in expected_transitions
    }
    total_event_lines = sum(len(group["lines"]) for group in event_groups)
    expected_event_lines = len(expected_entries) + len(expected_transitions)
    add(
        "event_count_matches",
        len(event_groups) == len(expected_entries),
        {"expected": len(expected_entries), "actual": len(event_groups)},
    )
    add(
        "event_line_count_matches",
        total_event_lines == expected_event_lines,
        {"expected": expected_event_lines, "actual": total_event_lines},
    )
    expected_name_shape: list[dict[str, Any]] = []
    names_ok = True
    for position, entry in enumerate(expected_entries):
        clip_index = entry.get("clip_index")
        has_incoming = (
            clip_index is not None
            and int(clip_index) > 0
            and (int(clip_index) - 1) in expected_transition_by_boundary
        )
        if position >= len(event_groups):
            names_ok = False
            continue
        group = event_groups[position]
        if has_incoming:
            previous_name = expected_entries[position - 1]["name"]
            expected_shape = {
                "from": previous_name,
                "to": entry["name"],
            }
            if group["from_names"] != [previous_name] or group["to_names"] != [
                entry["name"]
            ]:
                names_ok = False
        else:
            expected_shape = {"from": entry["name"], "to": None}
            if group["from_names"] != [entry["name"]] or group["to_names"]:
                names_ok = False
        expected_name_shape.append(expected_shape)
    add(
        "clip_names_match",
        names_ok,
        {
            "expected": expected_name_shape,
            "actual": [
                {"from": group["from_names"], "to": group["to_names"]}
                for group in event_groups
            ],
        },
    )
    fps = ctx["fps"]
    time_ok = True
    continuity = True
    duration_fields_ok = True
    structure_ok = True
    previous_out = "00:00:00:00"
    for group in event_groups:
        group_lines = group["lines"]
        codes = [item[3] for item in group_lines]
        if codes not in (["C"], ["C", "D"]):
            structure_ok = False
            continue
        for line_index, event in enumerate(group_lines):
            code = event[3]
            duration_field = event[4]
            src_in, src_out, rec_in, rec_out = (
                event[5],
                event[6],
                event[7],
                event[8],
            )
            if code == "C" and duration_field is not None:
                duration_fields_ok = False
            if code == "D" and not (
                duration_field and duration_field.isdigit()
            ):
                duration_fields_ok = False
            if not all(
                _EDL_TC_RE.match(tc)
                for tc in (src_in, src_out, rec_in, rec_out)
            ):
                time_ok = False
            if rec_in != previous_out:
                continuity = False
            if code == "C" and line_index == 0 and codes == ["C", "D"]:
                # Zero-length from line for a two-line CMX 3600 dissolve.
                if rec_out != rec_in or src_out != src_in:
                    structure_ok = False
            previous_out = rec_out
    add("timecodes_parse", time_ok)
    add("record_timecodes_continuous", continuity)
    add("transition_duration_fields_valid", duration_fields_ok)
    add("event_structure_valid", structure_ok)
    expected_end = _edl_tc(ctx["total_frames"], fps)
    add(
        "total_duration_matches",
        previous_out == expected_end,
        {"expected": expected_end, "actual": previous_out},
    )
    audio_comment_count = sum(1 for line in lines if line.startswith("* AUDIO TRACK:"))
    add(
        "audio_track_comments_match",
        audio_comment_count == len(ctx["resolved_tracks"]),
        {
            "expected": len(ctx["resolved_tracks"]),
            "actual": audio_comment_count,
        },
    )
    if expected_transitions:
        dissolves_match = True
        detected_dissolve_groups = [
            group
            for group in event_groups
            if any(item[3] == "D" for item in group["lines"])
        ]
        if len(detected_dissolve_groups) != len(expected_transitions):
            dissolves_match = False
        expected_effect_names = []
        for expected in expected_transitions:
            before_clip = expected["before_clip"]
            group = None
            incoming_entry = None
            for position, entry in enumerate(expected_entries):
                clip_index = entry.get("clip_index")
                if (
                    clip_index is not None
                    and int(clip_index) == int(expected["boundary_index"]) + 1
                    and position < len(event_groups)
                ):
                    incoming_entry = entry
                    group = event_groups[position]
                    break
            if group is None and before_clip in expected_names:
                position = expected_names.index(before_clip)
                group = event_groups[position] if position < len(event_groups) else None
                incoming_entry = expected_entries[position]
            expected_duration = f"{int(expected['duration_frames']):03d}"
            expected_effect_name = (
                expected.get("edl_effect_name")
                or expected.get("effect_name")
                or "CROSS DISSOLVE"
            )
            expected_effect_names.append(expected_effect_name)
            if group is None or incoming_entry is None:
                dissolves_match = False
                continue
            if len(group["lines"]) != 2 or [item[3] for item in group["lines"]] != [
                "C",
                "D",
            ]:
                dissolves_match = False
                continue
            from_line, dissolve_line = group["lines"]
            duration_field = dissolve_line[4]
            src_in, src_out, rec_in, rec_out = (
                dissolve_line[5],
                dissolve_line[6],
                dissolve_line[7],
                dissolve_line[8],
            )
            cut_tc = _edl_tc(expected["offset_frames"], fps)
            if (
                duration_field != expected_duration
                or rec_in != cut_tc
                or from_line[7] != cut_tc
                or from_line[8] != cut_tc
                or dissolve_line[5] != _edl_tc(incoming_entry["start_frames"], fps)
                or dissolve_line[6]
                != _edl_tc(
                    incoming_entry["start_frames"]
                    + incoming_entry["effective_frames"],
                    fps,
                )
                or dissolve_line[8]
                != _edl_tc(
                    incoming_entry["offset_frames"]
                    + incoming_entry["effective_frames"],
                    fps,
                )
                or not _EDL_TC_RE.match(src_in)
                or not _EDL_TC_RE.match(src_out)
                or not _EDL_TC_RE.match(rec_out)
            ):
                dissolves_match = False
            if group["to_names"] != [incoming_entry["name"]]:
                dissolves_match = False
        add(
            "dissolve_events_match",
            dissolves_match,
            {
                "expected": [
                    {
                        "before_clip": item["before_clip"],
                        "duration_frames": item["duration_frames"],
                        "offset_frames": item["offset_frames"],
                    }
                    for item in expected_transitions
                ],
                "actual_dissolve_count": len(detected_dissolve_groups),
            },
        )
        actual_effect_names = [
            name
            for group in detected_dissolve_groups
            for name in group["effect_names"]
        ]
        add(
            "dissolve_effect_names_match",
            actual_effect_names == expected_effect_names,
            {"expected": expected_effect_names, "actual": actual_effect_names},
        )
    elif any(item[3] == "D" for group in event_groups for item in group["lines"]):
        add("dissolve_events_match", False, {"reason": "unexpected_dissolve_event"})
    passed = all(check["passed"] for check in checks)
    return {"passed": passed, "checks": checks, "format": "edl"}


def media_and_checksums(ctx: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    media: list[dict[str, Any]] = []
    checksums: dict[str, str] = {}
    for entry in ctx["entries"]:
        info = file_info(entry["path"])
        media.append(
            {
                "kind": "bookend" if entry["kind"] == "bookend" else "clip",
                "name": entry["name"],
                "render_id": entry["render_id"],
                "path": entry["path"],
                "exists": info["exists"],
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "duration_frames": entry["source_duration_frames"],
                "effective_frames": entry["effective_frames"],
                "relink_required": not info["exists"],
            }
        )
        if info["exists"]:
            checksums[entry["path"]] = info["sha256"]
    for track in ctx["resolved_tracks"]:
        info = file_info(track["path"])
        media.append(
            {
                "kind": "track",
                "track_type": track["track_type"],
                "name": f"{track['track_type']}:{track['asset_id']}:v{track['version']}",
                "asset_id": track["asset_id"],
                "version": track["version"],
                "path": track["path"],
                "exists": info["exists"],
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "relink_required": not info["exists"],
                "path_source": track["path_source"],
            }
        )
        if info["exists"]:
            checksums[track["path"]] = info["sha256"]
    return media, checksums


def verify_media_integrity(
    ctx: dict[str, Any], manifest: dict[str, Any] | None
) -> dict[str, Any]:
    """Re-hash every media file of the cut against the checksum manifest."""

    files = (manifest or {}).get("files") or {}
    checked: list[dict[str, Any]] = []
    drifted: list[dict[str, Any]] = []
    for entry in ctx["entries"]:
        path = entry["path"]
        expected = files.get(path)
        info = file_info(path)
        row = {
            "kind": "clip" if entry.get("render_id") else "bookend",
            "name": entry["name"],
            "path": path,
            "exists": info["exists"],
            "expected_sha256": expected,
            "actual_sha256": info["sha256"],
            "matches": bool(expected) and info["exists"] and info["sha256"] == expected,
        }
        checked.append(row)
        if expected and not row["matches"]:
            drifted.append(row)
    for track in ctx["resolved_tracks"]:
        path = track["path"]
        expected = files.get(path)
        info = file_info(path)
        row = {
            "kind": "track",
            "name": f"{track['track_type']}:{track['asset_id']}:v{track['version']}",
            "path": path,
            "exists": info["exists"],
            "expected_sha256": expected,
            "actual_sha256": info["sha256"],
            "matches": bool(expected) and info["exists"] and info["sha256"] == expected,
        }
        checked.append(row)
        if expected and not row["matches"]:
            drifted.append(row)
    missing_expected = [row for row in checked if not row["expected_sha256"] and row["exists"]]
    return {
        "ok": not drifted and not missing_expected,
        "checked": len(checked),
        "drifted": drifted,
        "unlisted": missing_expected,
        "files": checked,
    }


def _find_cached_export(
    db,
    episode_id: str,
    fmt: str,
    cut_id: str,
    cut_version: int,
    *,
    expected_layout: str | None = None,
):
    for row in list_artifact_rows(db, episode_id, kinds=(fmt,)):
        item = artifact_row_to_dict(row)
        metadata = item.get("metadata") or {}
        if metadata.get("cut_id") != cut_id:
            continue
        if int(metadata.get("cut_version") or 0) != int(cut_version):
            continue
        # Layout changes (for example approximate hard-cut -> native FCPXML
        # transitions) alter clip durations/offsets and total frames; an old
        # cached file must never be validated against the new layout context.
        if expected_layout is not None and metadata.get("export_layout") != expected_layout:
            continue
        cached_layout_version = metadata.get("layout_version")
        if cached_layout_version is not None and int(cached_layout_version) != EXPORT_LAYOUT_VERSION:
            continue
        if item.get("path") and Path(item["path"]).is_file():
            return item
    return None


def _artifact_by_id(db, episode_id: str, artifact_id: str | None):
    if not artifact_id:
        return None
    row = db.execute(
        "SELECT * FROM delivery_artifact WHERE id=? AND episode_id=?",
        (artifact_id, episode_id),
    ).fetchone()
    if row is None or col(row, "deleted_at") is not None:
        return None
    return artifact_row_to_dict(row)


def resolve_export(
    db,
    settings,
    ep_row,
    cut_row,
    fmt: str,
    *,
    force: bool = False,
    user=None,
) -> dict[str, Any]:
    if fmt not in ("fcpxml", "edl"):
        raise Error("invalid_format", 422, format=fmt, allowed=["fcpxml", "edl"])
    status = col(cut_row, "status", "draft") or "draft"
    if status != "frozen":
        raise Error(
            "cut_not_frozen",
            409,
            cut_id=cut_row["id"],
            cut_status=status,
            required_status="frozen",
        )
    stale, stale_reason = cut_stale_state(db, cut_row)
    if stale:
        raise Error(
            "stale_tracks",
            409,
            cut_id=cut_row["id"],
            stale_reason=stale_reason,
            cut_version=int(cut_row["version"] or 1),
        )
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    ctx = build_export_context(db, settings, ep_row, cut_row, fmt=fmt)
    validator = validate_fcpxml if fmt == "fcpxml" else validate_edl
    cached = (
        None
        if force
        else _find_cached_export(
            db,
            episode_id,
            fmt,
            cut_id,
            cut_version,
            expected_layout=ctx["export_layout"],
        )
    )
    if cached is not None:
        export_path = Path(cached["path"])
        text = export_path.read_text(encoding="utf8")
        validation = validator(text, ctx)
        if validation["passed"]:
            metadata = cached.get("metadata") or {}
            relink_artifact = _artifact_by_id(
                db, episode_id, metadata.get("relink_artifact_id")
            )
            checksums_artifact = _artifact_by_id(
                db, episode_id, metadata.get("checksums_artifact_id")
            )
            relink_manifest = None
            checksum_manifest = None
            if relink_artifact and relink_artifact.get("path") and Path(relink_artifact["path"]).is_file():
                relink_manifest = json.loads(Path(relink_artifact["path"]).read_text(encoding="utf8"))
            if checksums_artifact and checksums_artifact.get("path") and Path(checksums_artifact["path"]).is_file():
                checksum_manifest = json.loads(Path(checksums_artifact["path"]).read_text(encoding="utf8"))
            return {
                "episode_id": episode_id,
                "series_id": series_id,
                "cut_id": cut_id,
                "cut_version": cut_version,
                "format": fmt,
                "version": int(cached["version"] or 1),
                "cached": True,
                "path": str(export_path),
                "url": artifact_url(episode_id, cached["id"]),
                "sha256": cached.get("sha256"),
                "size_bytes": cached.get("size_bytes"),
                "content": text,
                "validation": validation,
                "export_layout": ctx["export_layout"],
                "layout_version": EXPORT_LAYOUT_VERSION,
                "effects_not_exported": list(ctx["effects_not_exported"]),
                "warning": _export_warning(ctx),
                "transition_export": ctx["transition_export"],
                "relink": {
                    "artifact_id": relink_artifact["id"] if relink_artifact else None,
                    "url": artifact_url(episode_id, relink_artifact["id"]) if relink_artifact else None,
                    "path": relink_artifact["path"] if relink_artifact else None,
                    "sha256": relink_artifact["sha256"] if relink_artifact else None,
                    "media": (relink_manifest or {}).get("media", []),
                    "missing": (relink_manifest or {}).get("missing", 0),
                },
                "checksum_manifest": {
                    "artifact_id": checksums_artifact["id"] if checksums_artifact else None,
                    "url": artifact_url(episode_id, checksums_artifact["id"]) if checksums_artifact else None,
                    "path": checksums_artifact["path"] if checksums_artifact else None,
                    "sha256": checksums_artifact["sha256"] if checksums_artifact else None,
                    "algorithm": "sha256",
                    "files": (checksum_manifest or {}).get("files", {}),
                },
                "timeline": {
                    "fps": ctx["fps"],
                    "total_frames": ctx["total_frames"],
                    "total_duration_sec": ctx["total_duration_sec"],
                    "export_layout": ctx["export_layout"],
                    "effects_not_exported": list(ctx["effects_not_exported"]),
                    "transitions": list(ctx["transitions"]),
                    "clips": [
                        {
                            "name": entry["name"],
                            "path": entry["path"],
                            "offset_frames": entry["offset_frames"],
                            "effective_frames": entry["effective_frames"],
                        }
                        for entry in ctx["entries"]
                    ],
                    "tracks": [
                        {
                            "track_type": track["track_type"],
                            "asset_id": track["asset_id"],
                            "version": track["version"],
                            "path": track["path"],
                        }
                        for track in ctx["resolved_tracks"]
                    ],
                },
                "media_integrity": verify_media_integrity(ctx, checksum_manifest),
                "resolve_bridge": resolve_bridge_block(
                    settings,
                    db,
                    episode_id,
                    cut_id=cut_id,
                    cut_version=cut_version,
                    fmt=fmt,
                    export_sha256=cached.get("sha256") or sha256_text(text),
                ),
                "generated_at": metadata.get("generated_at"),
            }
        logger.warning(
            "cached %s export %s for cut %s v%s failed validation (%s); regenerating",
            fmt,
            cached.get("id"),
            cut_id,
            cut_version,
            ", ".join(
                check["name"]
                for check in validation["checks"]
                if not check["passed"]
            ),
        )

    export_version = next_artifact_version(db, episode_id, (fmt,))
    export_dir = (
        output_root(settings.data_root, series_id, episode_id) / "resolve"
    ).resolve()
    export_dir.mkdir(parents=True, exist_ok=True)
    ext = "fcpxml" if fmt == "fcpxml" else "edl"
    base_name = f"{safe_segment(episode_id)}_cut_{safe_segment(cut_id)}_v{cut_version}_{fmt}_export{export_version}"
    export_path = (export_dir / f"{base_name}.{ext}").resolve()
    relink_path = (export_dir / f"{base_name}.relink.json").resolve()
    checksums_path = (export_dir / f"{base_name}.checksums.json").resolve()

    text = (
        render_fcpxml(ctx, ep_row, cut_row)
        if fmt == "fcpxml"
        else render_edl(ctx, ep_row, cut_row)
    )
    atomic_write_text(export_path, text)
    readback_text = export_path.read_text(encoding="utf8")
    validation = validator(readback_text, ctx)
    if not validation["passed"]:
        raise Error(
            "export_validation_failed",
            500,
            format=fmt,
            checks=validation["checks"],
        )
    export_sha = sha256_text(readback_text)
    bridge = resolve_bridge_block(
        settings,
        db,
        episode_id,
        cut_id=cut_id,
        cut_version=cut_version,
        fmt=fmt,
        export_sha256=export_sha,
    )
    media, checksum_files = media_and_checksums(ctx)
    checksum_files[str(export_path)] = export_sha
    missing = sum(1 for item in media if item["relink_required"])
    stamp = now_iso()
    relink_manifest = {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "format": fmt,
        "export_version": export_version,
        "generated_at": stamp,
        "media": media,
        "missing": missing,
        "count": len(media),
        "export_layout": ctx["export_layout"],
        "layout_version": EXPORT_LAYOUT_VERSION,
        "effects_not_exported": list(ctx["effects_not_exported"]),
        "transition_export": ctx["transition_export"],
        "note": "relink list for DaVinci Resolve; missing media must be relinked manually",
    }
    relink_text = json.dumps(relink_manifest, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(relink_path, relink_text)
    relink_sha = sha256_text(relink_text)
    checksum_files[str(relink_path)] = relink_sha
    checksum_manifest = {
        "algorithm": "sha256",
        "generated_at": stamp,
        "files": checksum_files,
        "missing_media": missing,
    }
    checksum_text = json.dumps(
        checksum_manifest, ensure_ascii=False, indent=2, sort_keys=True
    )
    atomic_write_text(checksums_path, checksum_text)
    checksum_sha = sha256_text(checksum_text)

    export_artifact_id = new_id("art")
    relink_artifact_id = new_id("art")
    checksums_artifact_id = new_id("art")
    export_info = file_info(export_path)
    relink_info = file_info(relink_path)
    checksums_info = file_info(checksums_path)
    export_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind=fmt,
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(export_path),
        sha256=export_sha,
        size_bytes=export_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "relink_artifact_id": relink_artifact_id,
            "relink_path": str(relink_path),
            "checksums_artifact_id": checksums_artifact_id,
            "checksums_path": str(checksums_path),
            "total_frames": ctx["total_frames"],
            "fps": ctx["fps"],
            "media_count": len(media),
            "missing_media": missing,
            "export_layout": ctx["export_layout"],
            "layout_version": EXPORT_LAYOUT_VERSION,
            "effects_not_exported": list(ctx["effects_not_exported"]),
            "transition_export": ctx["transition_export"],
            "validation_passed": True,
            "resolve_bridge": bridge["status"],
            "generated_at": stamp,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=export_artifact_id,
    )
    relink_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="resolve_relink",
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(relink_path),
        sha256=relink_sha,
        size_bytes=relink_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "export_artifact_id": export_artifact_id,
            "export_path": str(export_path),
            "missing": missing,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=relink_artifact_id,
    )
    checksums_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="resolve_checksums",
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(checksums_path),
        sha256=checksum_sha,
        size_bytes=checksums_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "export_artifact_id": export_artifact_id,
            "export_path": str(export_path),
            "relink_artifact_id": relink_artifact_id,
            "files": checksum_files,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=checksums_artifact_id,
    )
    return {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "format": fmt,
        "version": export_version,
        "cached": False,
        "path": str(export_path),
        "url": artifact_url(episode_id, export_artifact["id"]),
        "sha256": export_sha,
        "size_bytes": export_info["size_bytes"],
        "content": readback_text,
        "validation": validation,
        "export_layout": ctx["export_layout"],
        "layout_version": EXPORT_LAYOUT_VERSION,
        "effects_not_exported": list(ctx["effects_not_exported"]),
        "warning": _export_warning(ctx),
        "transition_export": ctx["transition_export"],
        "relink": {
            "artifact_id": relink_artifact["id"],
            "url": artifact_url(episode_id, relink_artifact["id"]),
            "path": str(relink_path),
            "sha256": relink_sha,
            "media": media,
            "missing": missing,
        },
        "checksum_manifest": {
            "artifact_id": checksums_artifact["id"],
            "url": artifact_url(episode_id, checksums_artifact["id"]),
            "path": str(checksums_path),
            "sha256": checksum_sha,
            "algorithm": "sha256",
            "files": checksum_files,
        },
        "timeline": {
            "fps": ctx["fps"],
            "total_frames": ctx["total_frames"],
            "total_duration_sec": ctx["total_duration_sec"],
            "export_layout": ctx["export_layout"],
            "effects_not_exported": list(ctx["effects_not_exported"]),
            "transitions": list(ctx["transitions"]),
            "clips": [
                {
                    "name": entry["name"],
                    "path": entry["path"],
                    "offset_frames": entry["offset_frames"],
                    "effective_frames": entry["effective_frames"],
                    "video_effects": entry.get("configured_video_effects"),
                    "overlays": entry.get("configured_overlays", []),
                }
                for entry in ctx["entries"]
            ],
            "tracks": [
                {
                    "track_type": track["track_type"],
                    "asset_id": track["asset_id"],
                    "version": track["version"],
                    "path": track["path"],
                }
                for track in ctx["resolved_tracks"]
            ],
        },
        "media_integrity": verify_media_integrity(ctx, checksum_manifest),
        "resolve_bridge": bridge,
        "generated_at": stamp,
    }
