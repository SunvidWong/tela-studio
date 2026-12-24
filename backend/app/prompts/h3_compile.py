"""Deterministic MiniMax H3 prompt compiler, patcher and validator.

The compiler applies Tela's H3 prompt hard structure in Python instead of
leaving every rule to the model: field order and mutual exclusion (six-section
reference format vs three-section integrated format), ``<Subject N>`` /
``(S#)`` / ``(P#)`` identity bindings generated from reference-image slots,
trusted ``<d>`` dialogue rewriting, CJK containment inside ``<d>`` tags,
``[Shot 1]`` normalisation, I2VA/FL2VA/L2VA alignment lines and an explicit
``non_diegetic_music: N/A`` fallback.

The validation rules mirror the checks Tela uses for H3 storyboard prompts
(``h3-storyboard-prompt`` skill: ``check_h3_prompt.py`` / ``lint_h3_risks.py``
semantics) but are expressed independently here.  Design ideas were inspired
by AI-Short-Drama-Studio's ``h3Prompt.ts`` (MIT); no source code or upstream
prompt prose was copied.

Entry points:

* Python: :func:`compile_h3_prompt`, :func:`patch_h3_prompt`,
  :func:`validate_h3_prompt`, :func:`scan_h3_risks`.
* CLI: ``python -m app.prompts.h3_compile compile|validate|risks ...``.
* REST: ``POST /api/v1/prompts/compile`` and ``POST /api/v1/prompts/validate``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants / shared rules
# ---------------------------------------------------------------------------

H3_MODES: tuple[str, ...] = ("T2VA", "I2VA", "FL2VA", "L2VA", "R2VA")
H3_MODE_ALIASES: dict[str, str] = {"REF2VA": "R2VA"}
H3_MODE_CHOICES: tuple[str, ...] = (*H3_MODES, "Ref2VA")
THREE_SECTION_MODES: frozenset[str] = frozenset({"T2VA", "I2VA", "FL2VA", "L2VA"})
SIX_SECTION_FIELDS: tuple[str, ...] = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
THREE_SECTION_FIELDS: tuple[str, ...] = (
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
)
ALL_FIELDS: tuple[str, ...] = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
)

TASK_TYPES: frozenset[str] = frozenset(
    {
        "reference generation",
        "keyframe completion",
        "video editing",
        "video continuation",
        "audio reuse",
        "audio reference",
    }
)
VISUAL_RETENTION_MARKERS: frozenset[str] = frozenset(
    {"fully_preserved", "partially_preserved", "attribute_transfer", "weak_reference"}
)
AUDIO_RETENTION_MARKERS: frozenset[str] = frozenset(
    {"fully_copy", "partially_copy", "reference", "weak_reference"}
)

MIN_DURATION_SEC = 4.0
MAX_DURATION_SEC = 15.0
MAX_PROMPT_CHARS = 7000
WARN_PROMPT_CHARS = 6000
MAX_IMAGE_REFS = 9
MAX_AUDIO_REFS = 3
MAX_VIDEO_REFS = 3
MAX_MIXED_REFS = 12

# Vague/filler terms that do not describe a visible or audible fact.
BLACKLIST_TERMS: tuple[str, ...] = (
    "电影级",
    "震撼",
    "丝滑",
    "爆燃",
    "高级感",
    "氛围感",
    "绝美",
    "极致",
    "瞳孔微亮",
    "如鹰隼般",
    "喉结滚动",
    "指节发白",
    "瞬间",
    "黑影",
)

DEFAULT_SOUNDSCAPE = (
    "Natural room tone, footsteps and soft cloth movement, synchronized with the action."
)
MISSING_REFERENCED_SUBJECT = "No reference subject is defined; generate from the written shot only."

CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]+")
CJK_PUNCT_RE = re.compile(r"[，。！？、；：（）「」『』【】《》〈〉“”‘’…—]")

_D_TAG_RE = re.compile(r"<d>\s*(?:\[([^\]]*)\])?\s*([\s\S]*?)</d>", re.IGNORECASE)
_D_TAG_FULL_RE = re.compile(r"<d>[\s\S]*?</d>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<(Subject|Picture|Video|Audio)\s+(\d+)>", re.IGNORECASE)
_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?(?P<name>"
    + "|".join(ALL_FIELDS)
    + r")(?:\*\*)?\s*:\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_SHOT_MARKER_RE = re.compile(r"\[Shot\s+(\d+)\](\s*At\s+(\d{2}):(\d{2}(?:\.\d+)?))?", re.IGNORECASE)
_UNOFFICIAL_BEAT_RE = re.compile(
    r"\bFrom\s+\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?)?\s+to\s+"
    r"\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?)?\s*[:\-–—]\s*",
    re.IGNORECASE,
)
_ALIGNMENT_LINE_RE = re.compile(
    r"^\s*(?:For the target video, at 0\.00 seconds into the target video|"
    r"How the reference pictures align with the target video)[^\n]*\n?",
    re.IGNORECASE | re.MULTILINE,
)
_PLACEHOLDER_SPEECH_RE = re.compile(
    r"^(?:无|無|没有|沒有|暂无|暫無|空|无对白|无台词|无口播|不说话|"
    r"没有台词|没有对白|none|n/a|na|null|nil|-|—|–|/|／)$",
    re.IGNORECASE,
)
_STAGE_LABEL_RE = re.compile(
    r"^(?:场景|场景|音效|镜头|景别|时长|画风|站位|地点|道具|场记|画面|动作|运镜|机位|"
    r"构图|环境|光影|备注|说明|台词|对白|口播|旁白)$",
    re.IGNORECASE,
)
_DIRECTION_KEYWORDS_RE = re.compile(
    r"景别|镜头|站位|中景|近景|特写|全景|远景|推近|拉远|横摇|运镜|机位|构图|画面|"
    r"分镜|过肩|正反打|视线|承接|画风|质感|噪点|场记|时长|参考图|人设|首帧|摄像机|"
    r"镜头语言|integrated_multimodal|overall_soundscape|non_diegetic|"
    r"Camera language|Performance direction",
    re.IGNORECASE,
)
_PERF_HINT_RE = re.compile(
    r"哭腔|哽咽|抽泣|颤抖|低声|轻声|小声|大声|喊道|怒吼|冷冷|喘|气音|破音|沙哑|咬牙|"
    r"画外|旁白|哭着|笑着|泣|压低|OS|VO",
    re.IGNORECASE,
)
_PERF_PREFIX_RE = re.compile(
    r"^(?:带着[^：:\n]{1,8}|哭着|笑着|低声|轻声|小声|大声|哽咽|颤抖|喘着气|"
    r"冷冷地|平静地|泣声)[地的]?\s*[：:]\s*"
)
_NEG_CONTEXT_RE = re.compile(
    r"(?:无|沒有|没有|没|不|禁|非|零|勿|別|别|避免|去除|消除|免除|不含|不要|不得|"
    r"不能|禁止|禁止出现|不出现|没有任何)[^，,。！？!?\n]{0,8}$"
)
_NEG_CONTEXT_EN_RE = re.compile(
    r"\b(?:no|not|never|without|avoid|forbid|forbidden|don't|do not|cannot|can't)\b"
    r"[^,.;\n]{0,30}$",
    re.IGNORECASE,
)
_ALIGNMENT_LEAD_RE = re.compile(
    r"^\s*(?:For the target video, at 0\.00 seconds into the target video|"
    r"How the reference pictures align with the target video)",
    re.IGNORECASE,
)

RISK_RULES: tuple[tuple[str, str, str, str], ...] = (
    (
        "A",
        "readable_onscreen_text",
        r"招牌|价签|手机屏幕|屏幕上|信纸|书页|字幕|标语|横幅|海报|按钮文案|门牌|标牌|屏幕上的字",
        "replace readable on-screen text with unmarked shapes and add text in post",
    ),
    (
        "A",
        "celebrity_brand_ip",
        r"明星|名人代言|某品牌|iphone|耐克|nike|迪士尼|漫威|哈利波特|奥特曼",
        "use generic descriptions without brands or copyrighted characters",
    ),
    (
        "B",
        "large_pose_change",
        r"(?:躺|坐起|起身|站起|跪下|蹲下|爬起|翻身).{0,8}(?:猛地|立即|瞬间|迅速|突然)|"
        r"(?:猛地|立即|瞬间|迅速|突然).{0,8}(?:躺|坐起|起身|站起|跪下|蹲下|爬起)",
        "split a large pose change into its own 3-4s medium shot with a slow build and settle",
    ),
    (
        "B",
        "crowd_complex_action",
        r"(?:群演|人群|众人|所有人|一群).{0,8}(?:同时|一起)|"
        r"(?:同时|一起).{0,8}(?:群演|人群|众人|所有人|一群)|多人同时|同时多人",
        "keep one main action per shot and leave the crowd as soft background",
    ),
    (
        "B",
        "hand_fine_motor",
        r"(?:特写|近景).{0,10}(?:系扣|系鞋带|点烟|写字|拆信|拧开|穿针|换手|拨弄).{0,6}(?:手|指)|"
        r"(?:手指|双手).{0,10}(?:系扣|系鞋带|点烟|写字|拆信|拧开|穿针)",
        "use a medium shot or keep a single simple hand action",
    ),
    (
        "B",
        "mirror_glass_transition",
        r"镜中|镜子里的|玻璃反射|玻璃上映出|车窗外|车窗内|车内外|从窗内|从窗外|"
        r"窗内到窗外|窗外到窗内|柜台内外|门里门外的倒影",
        "split into single-side shots and state what the reflection shows",
    ),
    (
        "B",
        "complex_camera",
        r"子弹时间|穿越镜头|一镜到底穿过|多段变焦|连续环绕|快速环绕|横穿多个空间",
        "use one camera move per shot; describe an arc as a truck plus pan",
    ),
    (
        "B",
        "slow_motion",
        r"慢动作|慢镜头|升格|子弹时间",
        "keep slow motion under 0.6s total and only when the story needs it",
    ),
    (
        "B",
        "gore_weapons",
        r"断肢|断面|血肉|尸|爆头|割喉|枪口特写|儿童持枪|血腥",
        "stage violence off-screen with reaction and sound",
    ),
    (
        "C",
        "one_take",
        r"一镜到底",
        "write the one-take explicitly, drop [Shot N] markers and keep the total under 15s",
    ),
    (
        "C",
        "first_frame_with_reference",
        r"首帧.{0,12}参考|参考.{0,12}首帧|reference_\w+.{0,40}(?:first_frame|last_frame)|"
        r"(?:first_frame|last_frame).{0,40}reference_\w+",
        "reference mode and first/last frame are mutually exclusive; pick one",
    ),
    (
        "C",
        "film_grade_cliches",
        r"电影级|震撼|丝滑|爆燃|高级感|氛围感|绝美|极致",
        "replace vague praise words with concrete camera, light, material and action",
    ),
)


class H3CompileError(ValueError):
    """Raised when a compile/patch request cannot produce a valid prompt."""

    def __init__(self, message: str, *, code: str = "h3_compile_error"):
        self.code = code
        super().__init__(message)


# ---------------------------------------------------------------------------
# Input/result data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ImageSlot:
    """One reference image slot as submitted by the caller."""

    kind: str
    name: str | None = None
    name_en: str | None = None
    lighting: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class NormalizedSlot:
    """Slot with assigned picture/subject/speaker/prop identifiers."""

    index: int
    kind: str
    label: str
    source_name: str | None = None
    lighting: str | None = None
    subject: int | None = None
    speaker: str | None = None
    prop: str | None = None


@dataclass(frozen=True)
class DialogueLine:
    text: str
    speaker: str | None = None
    voiceover: bool = False
    shot: int | None = None


@dataclass(frozen=True)
class ShotSpec:
    text: str
    at_seconds: float | None = None


@dataclass(frozen=True)
class H3PromptInput:
    """Compile/patch input.  Mirrors the REST request body."""

    mode: str | None = None
    duration: float = 5.0
    aesthetic: str | None = None
    references: tuple[ImageSlot, ...] = ()
    shots: tuple[ShotSpec, ...] | None = None
    description: str | None = None
    prompt: str | None = None
    dialogue: tuple[DialogueLine, ...] | None = None
    soundscape: str | None = None
    music: str | None = None
    task_types: tuple[str, ...] | None = None


@dataclass
class H3CompileResult:
    prompt: str
    mode: str
    sections: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "prompt": self.prompt,
            "sections": dict(self.sections),
            "issues": list(self.issues),
            "warnings": list(self.warnings),
            "metadata": dict(self.metadata),
        }


@dataclass
class H3Validation:
    mode: str | None
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "issues": list(self.issues),
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Input coercion
# ---------------------------------------------------------------------------


def _normalize_slot_kind(kind: str) -> str:
    key = str(kind or "").strip().casefold().replace("-", "_").replace(" ", "_")
    mapping = {
        "character": "character",
        "person": "character",
        "char": "character",
        "scene": "scene",
        "location": "scene",
        "place": "scene",
        "set": "scene",
        "prop": "prop",
        "object": "prop",
        "item": "prop",
        "board": "board",
        "storyboard": "board",
        "keyframe": "keyframe",
        "keyframe_sheet": "keyframe",
        "four_panel": "keyframe",
        "extra": "extra",
        "reference": "extra",
        "first_frame": "start_frame",
        "start_frame": "start_frame",
        "last_frame": "end_frame",
        "end_frame": "end_frame",
    }
    if key not in mapping:
        raise H3CompileError(
            f"unknown reference slot kind {kind!r}; expected character, scene, prop, board, "
            "keyframe, extra, start_frame or end_frame",
            code="invalid_reference_kind",
        )
    return mapping[key]


def _coerce_slot(raw: Any) -> ImageSlot:
    if isinstance(raw, ImageSlot):
        return ImageSlot(
            kind=_normalize_slot_kind(raw.kind),
            name=raw.name,
            name_en=raw.name_en,
            lighting=raw.lighting,
            description=raw.description,
        )
    if isinstance(raw, Mapping):
        kind = _normalize_slot_kind(str(raw.get("kind") or ""))
        return ImageSlot(
            kind=kind,
            name=str(raw["name"]) if raw.get("name") is not None else None,
            name_en=str(raw["name_en"]) if raw.get("name_en") is not None else None,
            lighting=str(raw["lighting"]) if raw.get("lighting") is not None else None,
            description=str(raw["description"]) if raw.get("description") is not None else None,
        )
    if isinstance(raw, str):
        return ImageSlot(kind=_normalize_slot_kind(raw))
    raise H3CompileError(f"unsupported reference slot: {type(raw).__name__}", code="invalid_reference")


def _coerce_dialogue_item(raw: Any) -> list[DialogueLine]:
    if isinstance(raw, DialogueLine):
        return [raw]
    if isinstance(raw, Mapping):
        text = raw.get("text")
        if text is None:
            text = raw.get("line")
        shot = raw.get("shot")
        return [
            DialogueLine(
                text=str(text or ""),
                speaker=str(raw["speaker"]) if raw.get("speaker") is not None else None,
                voiceover=bool(raw.get("voiceover")),
                shot=int(shot) if isinstance(shot, int) and not isinstance(shot, bool) and shot >= 1 else None,
            )
        ]
    if isinstance(raw, str):
        out: list[DialogueLine] = []
        for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = line.strip()
            if not line:
                continue
            match = re.match(r"^([^：:\n]{1,16})[：:]\s*(.+)$", line)
            if match:
                label = match.group(1).strip()
                bare = re.sub(r"[（(][^）)]{0,16}[）)]", "", label).strip()
                if bare and not _STAGE_LABEL_RE.match(bare):
                    out.append(DialogueLine(text=match.group(2).strip(), speaker=label))
                    continue
            out.append(DialogueLine(text=line))
        return out
    raise H3CompileError(
        f"unsupported dialogue entry: {type(raw).__name__}", code="invalid_dialogue"
    )


def _coerce_shot(raw: Any) -> ShotSpec:
    if isinstance(raw, ShotSpec):
        return raw
    if isinstance(raw, Mapping):
        at = raw.get("at_seconds", raw.get("at"))
        return ShotSpec(
            text=str(raw.get("text") or raw.get("description") or ""),
            at_seconds=float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
        )
    if isinstance(raw, str):
        return ShotSpec(text=raw)
    raise H3CompileError(f"unsupported shot entry: {type(raw).__name__}", code="invalid_shot")


def coerce_input(value: Any) -> H3PromptInput:
    """Convert a mapping/dataclass into :class:`H3PromptInput`."""

    if isinstance(value, H3PromptInput):
        return value
    if not isinstance(value, Mapping):
        raise H3CompileError("input must be a mapping or H3PromptInput", code="invalid_input")
    data = dict(value)
    mode_raw = data.get("mode")
    mode = normalize_mode_name(mode_raw) if mode_raw is not None and str(mode_raw).strip() else None
    duration_raw = data.get("duration", 5.0)
    if isinstance(duration_raw, bool) or not isinstance(duration_raw, (int, float)):
        raise H3CompileError("duration must be a number", code="invalid_duration")
    references_raw = data.get("references") or data.get("image_slots") or data.get("images") or ()
    if not isinstance(references_raw, (list, tuple)):
        raise H3CompileError("references must be a list", code="invalid_reference")
    shots_raw = data.get("shots")
    shots: tuple[ShotSpec, ...] | None = None
    if shots_raw is not None:
        if not isinstance(shots_raw, (list, tuple)):
            raise H3CompileError("shots must be a list", code="invalid_shot")
        shots = tuple(_coerce_shot(item) for item in shots_raw)
    dialogue_raw = data.get("dialogue")
    dialogue: tuple[DialogueLine, ...] | None = None
    if dialogue_raw is not None:
        if isinstance(dialogue_raw, (str, Mapping, DialogueLine)):
            dialogue_raw = [dialogue_raw]
        if not isinstance(dialogue_raw, (list, tuple)):
            raise H3CompileError("dialogue must be a list", code="invalid_dialogue")
        lines: list[DialogueLine] = []
        for item in dialogue_raw:
            lines.extend(_coerce_dialogue_item(item))
        dialogue = tuple(lines)
    task_types_raw = data.get("task_types")
    task_types = None
    if task_types_raw is not None:
        if isinstance(task_types_raw, str):
            task_types_raw = [task_types_raw]
        if not isinstance(task_types_raw, (list, tuple)):
            raise H3CompileError("task_types must be a list", code="invalid_task_types")
        task_types = tuple(str(item).strip() for item in task_types_raw if str(item).strip())
    return H3PromptInput(
        mode=mode,
        duration=float(duration_raw),
        aesthetic=str(data["aesthetic"]) if data.get("aesthetic") is not None else None,
        references=tuple(_coerce_slot(item) for item in references_raw),
        shots=shots,
        description=str(data["description"]) if data.get("description") is not None else None,
        prompt=str(data["prompt"]) if data.get("prompt") is not None else None,
        dialogue=dialogue,
        soundscape=str(data["soundscape"]) if data.get("soundscape") is not None else None,
        music=str(data["music"]) if data.get("music") is not None else None,
        task_types=task_types,
    )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def detect_dialogue_language(text: str) -> str:
    value = str(text or "")
    if re.search(r"[\u3040-\u30ff]", value):
        return "Japanese"
    if re.search(r"[\uac00-\ud7af]", value):
        return "Korean"
    if CJK_RE.search(value):
        return "Chinese"
    return "English"


def format_h3_timestamp(seconds: float) -> str:
    total_ms = max(0, round(float(seconds) * 1000))
    minutes = total_ms // 60000
    rest = total_ms % 60000
    secs = rest // 1000
    millis = rest % 1000
    return f"{minutes:02d}:{secs:02d}.{millis:03d}"


def duration_text(seconds: float) -> str:
    return f"{max(MIN_DURATION_SEC, min(MAX_DURATION_SEC, float(seconds or 5.0))):.2f}"


def style_lead(aesthetic: str | None) -> str:
    value = str(aesthetic or "")
    if re.search(r"动漫|二次元|动画|anime|2d", value, re.IGNORECASE):
        return "2D-animated, cinematic"
    if re.search(r"\b3d\b|三维|三維|cg", value, re.IGNORECASE):
        return "3D CG, cinematic"
    if re.search(r"水彩|watercolou?r", value, re.IGNORECASE):
        return "watercolor, cinematic"
    if re.search(r"黏土|粘土|claymation|\bclay\b", value, re.IGNORECASE):
        return "claymation, cinematic"
    if re.search(r"复古|復古|\bvintage\b|\bretro\b", value, re.IGNORECASE):
        return "vintage film, cinematic"
    return "Live-action, cinematic"


_STYLE_TOKEN_RE = re.compile(
    r"\b(?:cinematic|live-action|live action|2d-animated|3d cg|watercolor|claymation|vintage film)\b",
    re.IGNORECASE,
)


def has_style_token(text: str) -> bool:
    return bool(_STYLE_TOKEN_RE.search(str(text or "")))


def _has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def normalize_mode_name(value: Any) -> str | None:
    """Canonicalize H3 mode names and accept official aliases (``Ref2VA``)."""

    if value is None:
        return None
    key = str(value).strip().upper()
    if not key:
        return None
    return H3_MODE_ALIASES.get(key, key)


def _has_cjk_outside_spoken_tags(text: str) -> bool:
    return bool(CJK_RE.search(_D_TAG_FULL_RE.sub("", str(text or ""))))


def _clean_label(raw: str | None, fallback: str) -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not text or _has_cjk(text):
        return fallback
    return text


def _collapse(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_code_fences(text: str) -> str:
    lines = [line for line in str(text or "").splitlines() if not line.strip().startswith("```")]
    return "\n".join(lines).strip()


def internal_shot_plan(duration: float, spoken_count: int = 0) -> list[dict[str, Any]]:
    """Suggest 1-3 internal ``[Shot N]`` beats for one H3 generation unit."""

    total = max(5.0, min(10.0, float(duration or 5.0)))
    if spoken_count >= 3:
        want = 3
    elif spoken_count == 2:
        want = 2
    elif total >= 8:
        want = 3
    elif total >= 6:
        want = 2
    else:
        want = 1
    count = min(3, max(1, want))
    if count == 1:
        return [{"index": 1, "at": None, "beat": f"{total:.2f}"}]
    if count == 2:
        cut = min(3.0, max(2.0, round(total / 2)))
        return [
            {"index": 1, "at": None, "beat": f"{cut:.2f}"},
            {"index": 2, "at": format_h3_timestamp(cut), "beat": f"{total - cut:.2f}"},
        ]
    return [
        {"index": 1, "at": None, "beat": "3.00"},
        {"index": 2, "at": format_h3_timestamp(3.0), "beat": "3.00"},
        {"index": 3, "at": format_h3_timestamp(6.0), "beat": f"{max(1.0, total - 6.0):.2f}"},
    ]


def describe_internal_shot_plan(duration: float, spoken_count: int = 0) -> str:
    plan = internal_shot_plan(duration, spoken_count)
    lines: list[str] = []
    for index, item in enumerate(plan):
        last = index == len(plan) - 1
        tail = (
            " End the final beat with a sentence saying the action develops continuously "
            f"and finishes naturally within {item['beat']} seconds."
            if last
            else ""
        )
        if item["index"] == 1:
            lines.append(f"[Shot 1] no timestamp; about {item['beat']}s.{tail}")
        else:
            lines.append(f"[Shot {item['index']}] At {item['at']}, ...; about {item['beat']}s.{tail}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Reference slots
# ---------------------------------------------------------------------------


def normalize_slots(references: Sequence[ImageSlot] | Sequence[Mapping[str, Any]]) -> list[NormalizedSlot]:
    slots: list[NormalizedSlot] = []
    subject = 0
    speaker = 0
    extra_count = 0
    for position, raw in enumerate(references, start=1):
        slot = _coerce_slot(raw)
        kind = slot.kind
        source_name = (slot.name or "").strip() or None
        fallback_en = slot.name_en.strip() if slot.name_en else ""
        if kind == "character":
            subject += 1
            speaker += 1
            label = _clean_label(
                fallback_en or slot.name,
                f"Person {position}",
            )
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                    subject=subject,
                    speaker=f"S{speaker}",
                )
            )
        elif kind == "scene":
            subject += 1
            label = _clean_label(fallback_en or slot.name, f"Place {position}")
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                    lighting=_clean_label(slot.lighting, "") or None,
                    subject=subject,
                )
            )
        elif kind == "prop":
            label = _clean_label(fallback_en or slot.name, f"Prop {position}")
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                    prop=f"P{position}",
                )
            )
        elif kind in ("board", "keyframe"):
            label = "storyboard plan" if kind == "board" else "four-panel keyframe plan"
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                )
            )
        elif kind == "extra":
            extra_count += 1
            label = _clean_label(fallback_en or slot.name, f"user reference {extra_count}")
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                )
            )
        else:  # start_frame / end_frame
            label = "first frame" if kind == "start_frame" else "last frame"
            slots.append(
                NormalizedSlot(
                    index=position,
                    kind=kind,
                    label=label,
                    source_name=source_name,
                )
            )
    return slots


def _characters(slots: Sequence[NormalizedSlot]) -> list[NormalizedSlot]:
    return [slot for slot in slots if slot.kind == "character"]


def is_reference_mode_slots(slots: Sequence[NormalizedSlot]) -> bool:
    return any(slot.kind not in ("start_frame", "end_frame") for slot in slots)


def resolve_mode(
    mode: str | None,
    slots: Sequence[NormalizedSlot],
    prompt_text: str | None = None,
) -> str:
    if mode is not None and str(mode).strip():
        key = normalize_mode_name(mode)
        if key not in H3_MODES:
            raise H3CompileError(
                f"unknown H3 mode {mode!r}; expected one of {', '.join(H3_MODE_CHOICES)}",
                code="invalid_mode",
            )
        return key
    if prompt_text:
        detected = detect_prompt_mode(prompt_text)
        if detected:
            return detected
    if is_reference_mode_slots(slots):
        return "R2VA"
    kinds = {slot.kind for slot in slots}
    if "start_frame" in kinds and "end_frame" in kinds:
        return "FL2VA"
    if "start_frame" in kinds:
        return "I2VA"
    if "end_frame" in kinds:
        return "L2VA"
    return "T2VA"


def _summary_task_prefix(spec: H3PromptInput) -> str:
    types = list(spec.task_types or ("reference generation",))
    for item in types:
        if item not in TASK_TYPES:
            raise H3CompileError(
                f"task type {item!r} is not one of: {', '.join(sorted(TASK_TYPES))}",
                code="invalid_task_type",
            )
    return "[" + " + ".join(types) + "]"


def subject_definitions_block(slots: Sequence[NormalizedSlot]) -> str:
    lines: list[str] = []
    for slot in slots:
        picture = f"<Picture {slot.index}>"
        if slot.kind == "board":
            lines.append(
                f"{picture} is a storyboard reference for [Shot 1], defining viewpoint, "
                "blocking and shot order."
            )
        elif slot.kind == "keyframe":
            lines.append(
                f"{picture} is a 2x2 four-panel keyframe plan for [Shot 1]; it carries action order only."
            )
        elif slot.kind == "prop":
            lines.append(
                f"{picture} is the recurring prop {slot.label} ({slot.prop}). Keep its shape, "
                "material, colour and wear fixed. Multi-angle reference only, not the first frame."
            )
        elif slot.kind == "extra":
            lines.append(
                f"{picture} is an additional user reference. Match the people, clothing, props, "
                "setting or style from it; do not use it as a first frame or as a grid."
            )
        elif slot.kind == "scene":
            lighting = f" with {slot.lighting}" if slot.lighting else ""
            lines.append(
                f"<Subject {slot.subject}> is {slot.label} in {picture}, one continuous "
                f"location{lighting}. Keep the space, materials, weather and light fixed."
            )
        elif slot.kind == "character":
            lines.append(
                f"<Subject {slot.subject}> is {slot.label} ({slot.speaker}) in {picture}. "
                "Keep the face, hair, body, age and outfit fixed. Identity reference only, "
                "not the first frame."
            )
        elif slot.kind == "start_frame":
            lines.append(f"{picture} is the actual first frame for [Shot 1].")
        elif slot.kind == "end_frame":
            lines.append(f"{picture} is the target last frame for the final [Shot].")
    return "\n".join(lines)


def summary_block(spec: H3PromptInput, slots: Sequence[NormalizedSlot]) -> str:
    people = _characters(slots)
    place = next((slot for slot in slots if slot.kind == "scene"), None)
    board = next((slot for slot in slots if slot.kind in ("board", "keyframe")), None)
    props = [slot for slot in slots if slot.kind == "prop"]
    extras = [slot for slot in slots if slot.kind == "extra"]
    who = " and ".join(f"<Subject {slot.subject}>" for slot in people) or "the referenced people"
    where = f"<Subject {place.subject}>" if place else "the referenced location"
    parts = [
        f"{_summary_task_prefix(spec)} The target video is one continuous [Shot 1] of "
        f"{who} in {where}."
    ]
    if board is not None:
        parts.append(f"<Picture {board.index}> is a reference plan for [Shot 1] only.")
    if props:
        pictures = ", ".join(f"<Picture {slot.index}>" for slot in props)
        parts.append(f"Recurring props stay on {pictures}.")
    if extras:
        plural = "images" if len(extras) > 1 else "image"
        parts.append(f"Also lock {len(extras)} additional user reference {plural}.")
    parts.append(
        "Character sheets lock identity only. Prop sheets lock the object only. "
        "The location plate locks space and light only. The storyboard plan never appears on screen."
    )
    return " ".join(parts)


def retention_analysis_block(slots: Sequence[NormalizedSlot]) -> str:
    lines: list[str] = []
    for slot in slots:
        if slot.kind == "board":
            lines.append(
                f"<Picture {slot.index}> (storyboard for [Shot 1]): weak_reference - viewpoint, "
                "blocking and order only; the panel grid never appears on screen."
            )
        elif slot.kind == "keyframe":
            lines.append(
                f"<Picture {slot.index}> (keyframe plan for [Shot 1]): weak_reference - action "
                "order only; the panel grid never appears on screen."
            )
        elif slot.kind == "prop":
            lines.append(
                f"<Picture {slot.index}> ({slot.prop}): fully_preserved - shape, material, "
                "colour and wear from this multi-angle reference."
            )
        elif slot.kind == "extra":
            lines.append(
                f"<Picture {slot.index}> (additional reference): fully_preserved - people, "
                "clothing, props, setting or style from this image."
            )
        elif slot.kind == "scene":
            lines.append(
                f"<Subject {slot.subject}> (appears in [Shot 1]): fully_preserved - space, "
                "materials, weather and light from the location plate."
            )
        elif slot.kind == "character":
            lines.append(
                f"<Subject {slot.subject}> (appears in [Shot 1]): fully_preserved - face, "
                "hair, body, age and outfit from the character sheet."
            )
        elif slot.kind == "start_frame":
            lines.append(
                f"<Picture {slot.index}> (first frame for [Shot 1]): fully_preserved - opening "
                "pose, wardrobe, light and set."
            )
        elif slot.kind == "end_frame":
            lines.append(
                f"<Picture {slot.index}> (last frame): fully_preserved - closing pose, wardrobe, "
                "light and set."
            )
    return "\n".join(lines)


def identity_block(
    slots: Sequence[NormalizedSlot],
    *,
    duration: float = 5.0,
    mode: str | None = None,
) -> str:
    if not slots:
        return ""
    end = duration_text(duration)
    canonical_mode = normalize_mode_name(mode)
    first_picture = 1 if canonical_mode in ("I2VA", "FL2VA") else None
    last_picture = (
        2 if canonical_mode == "FL2VA" else 1 if canonical_mode == "L2VA" else None
    )
    lines = ["Picture identity labels:"]
    for slot in slots:
        picture = f"<Picture {slot.index}>"
        is_first_frame = slot.index == first_picture
        is_last_frame = slot.index == last_picture
        frame_note = ""
        if is_first_frame:
            frame_note = (
                " This picture is the actual first frame at 0.00 seconds; continue from its "
                "pose, wardrobe, light and set."
            )
        elif is_last_frame:
            frame_note = (
                f" This picture is the target last frame at {end} seconds; land on its pose, "
                "wardrobe, light and set."
            )
        if slot.kind == "prop":
            base = (
                f"({slot.prop}) is {slot.label} / {picture}. Keep shape, material, colour and "
                "wear fixed."
            )
            if frame_note:
                lines.append(base + frame_note)
            else:
                lines.append(base + " Multi-angle reference only, not the first frame.")
        elif slot.kind == "character":
            base = (
                f"({slot.speaker}) is {slot.label} / {picture}. Keep face, hair, body, age and "
                "outfit fixed."
            )
            if frame_note:
                lines.append(base + frame_note)
            else:
                lines.append(base + " Identity reference only, not the first frame.")
        elif slot.kind == "scene":
            base = (
                f"{picture} is the location {slot.label}. Keep space, materials, weather and "
                "light fixed. One unified place."
            )
            lines.append(base + frame_note if frame_note else base)
        elif slot.kind == "board":
            lines.append(
                f"{picture} is a storyboard reference for blocking and order only. Never show "
                "the grid, panels or labels on screen."
            )
        elif slot.kind == "keyframe":
            lines.append(
                f"{picture} is a four-panel keyframe reference for action order only. Never "
                "show the grid, panels or labels on screen."
            )
        elif slot.kind == "extra":
            base = (
                f"{picture} is an additional reference ({slot.label}). Match people, clothing, "
                "props, setting or style from it."
            )
            if frame_note:
                lines.append(base + frame_note)
            else:
                lines.append(base + " It is not a first frame.")
        elif slot.kind == "start_frame":
            lines.append(
                f"{picture} is the actual first frame at 0.00 seconds. Continue from its pose, "
                "wardrobe, light and set."
            )
        elif slot.kind == "end_frame":
            lines.append(
                f"{picture} is the target last frame at {end} seconds. Land "
                "on its pose, wardrobe, light and set."
            )
    if len(_characters(slots)) >= 2:
        lines.append(
            "Only one speaker talks at a time; every other on-screen character keeps their "
            "lips completely closed and makes no sound."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Dialogue sanitising and trusted <d> rewriting
# ---------------------------------------------------------------------------


def is_placeholder_spoken_line(text: str) -> bool:
    cleaned = re.sub(r"</?d>", "", str(text or ""), flags=re.IGNORECASE)
    cleaned = re.sub(r"\[(?:Chinese|English|Japanese|Korean)\]", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[“”「」『』'\"。.!！？?\s]", "", cleaned)
    return not cleaned or bool(_PLACEHOLDER_SPEECH_RE.match(cleaned))


def looks_like_shot_direction(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if re.match(r"^图\s*\d+\s*[/：:=是]|^<Picture\s*\d+>", value, re.IGNORECASE):
        return True
    if re.search(r"Reference pictures", value, re.IGNORECASE):
        return True
    if re.search(r"\[\d{2}:\d{2}\.\d{3}|\[Shot\s*\d+\]", value, re.IGNORECASE):
        return True
    if re.search(r"\d+\s*[-–~到至]\s*\d+\s*秒|^\d+[s秒]\s*[：:]", value):
        return True
    if re.match(
        r"^(?:镜头|景别|地点|场景|音效|出场|站位|视线|动作承接|可见画面|道具|现场声|"
        r"画风|时长|场记)\s*[：:]",
        value,
    ):
        return True
    if (
        re.search(r"这一镜怎么演|连续\s*\d+\s*秒|情感镜头|武侠|雨夜打斗|合围|推近|缓推", value)
        and not re.search(r"[“「]", value)
    ):
        return True
    if len(value) > 40 and not re.search(r"[。！？!?]", value) and _has_cjk(value):
        return True
    if len(value) > 12 and _DIRECTION_KEYWORDS_RE.search(value) and not re.search(r"[“「]", value):
        return True
    if _DIRECTION_KEYWORDS_RE.search(value) and re.search(r"[；;]", value):
        return True
    return False


def strip_spoken_stage_direction(text: str) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    value = re.sub(r"^(?:[（(【\[][^）)】\]]{1,24}[）)】\]]\s*[：:]?\s*)+", "", value)
    value = re.sub(
        r"[（(【\[][^）)】\]]{1,24}[）)】\]]",
        lambda match: "" if _PERF_HINT_RE.search(match.group(0)) else match.group(0),
        value,
    )
    value = _PERF_PREFIX_RE.sub("", value)
    value = re.sub(r"^[“”「」『』'\"]+|[“”「」『』'\"]+$", "", value)
    value = re.sub(r"[“”「」『』]", "", value)
    value = re.sub(r"^[：:\s]+|[：:\s]+$", "", value)
    return re.sub(r"\s+", " ", value).strip()


def sanitize_spoken_line(text: str) -> str:
    value = _D_TAG_FULL_RE.sub("", str(text or ""))
    value = re.sub(r"\[(?:Chinese|English|Japanese|Korean)\]\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\[[^\]]{0,120}\]", "", value)
    value = re.sub(r"^\s*\[[^\]]{0,120}\]\s*", "", value)
    value = strip_spoken_stage_direction(value)
    value = value.replace("</d>", "").replace("<d>", "")
    value = re.sub(r"\s+", " ", value).strip()
    if not value or is_placeholder_spoken_line(value) or looks_like_shot_direction(value):
        return ""
    return value


def h3_spoken_tag(text: str) -> str:
    line = sanitize_spoken_line(text)
    if not line:
        return ""
    return f"<d>[{detect_dialogue_language(line)}] {line}</d>"


def sanitize_d_tag_contents(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        line = sanitize_spoken_line(match.group(2) or "")
        if not line:
            return ""
        meta = str(match.group(1) or "").strip()
        language = detect_dialogue_language(line)
        if meta and "," in meta and meta.split(",", 1)[0].strip() in {
            "Chinese",
            "English",
            "Japanese",
            "Korean",
        }:
            return f"<d>[{meta}] {line}</d>"
        return f"<d>[{language}] {line}</d>"

    cleaned = _D_TAG_RE.sub(replace, str(text or ""))
    cleaned = re.sub(
        r"(?m)^[ \t]*(?:\(S\d+\)\s*says(?: in an off-screen voiceover)?:|Says:)[ \t]*$\n?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    return _collapse(cleaned)


def _strip_silent_speech_priming(text: str) -> str:
    value = _D_TAG_FULL_RE.sub("", str(text or ""))
    patterns = (
        r"No dialogue\.?\s*(?:No lips moving\.?)?",
        r"No one speaks in this range\.?\s*(?:Mouths stay closed\.?)?",
        r"Each spoken line belongs to exactly one \(S#\) and one time range\.?\s*",
        r"Listeners keep their lips closed\.?\s*",
        r"One person speaks at a time\.?\s*",
        r"No voices and no music\.?",
        r"Every on-screen person keeps the mouth completely closed\.?",
        r"On-screen lips remain completely closed\.?",
    )
    for pattern in patterns:
        value = re.sub(pattern, "", value, flags=re.IGNORECASE)
    return _collapse(value)


def strip_spoken_leaks_outside_tags(text: str, lines: Sequence[str]) -> str:
    held: list[str] = []

    def mask(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"__H3D{len(held) - 1}__"

    masked = _D_TAG_FULL_RE.sub(mask, str(text or ""))
    for line in lines:
        line = sanitize_spoken_line(line)
        if not line:
            continue
        if len(line) >= (4 if _has_cjk(line) else 10):
            masked = masked.replace(line, "")
        for quote_pattern in (r"[“「][^”」]*[”」]", r'"(?:[^"\\]|\\.)*"'):
            def strip_quote(match: re.Match[str], wanted: str = line) -> str:
                inner = match.group(0)[1:-1]
                if inner and (inner in wanted or wanted in inner):
                    return ""
                return match.group(0)

            masked = re.sub(quote_pattern, strip_quote, masked)
    masked = re.sub(
        r"(?:台词|对白|旁白|口播)\s*[：:]\s*[^：:\n]{0,16}\s*[：:]\s*(?=\n|$)",
        "",
        masked,
    )
    return re.sub(r"__H3D(\d+)__", lambda m: held[int(m.group(1))], masked)


def strip_silent_priming_for_dialogue(text: str) -> str:
    value = str(text or "")
    for pattern in (
        r"No dialogue\.?\s*(?:No lips moving\.?)?",
        r"No one speaks in this range\.?\s*(?:Mouths stay closed\.?)?",
        r"No voices and no music\.?",
    ):
        value = re.sub(pattern, "", value, flags=re.IGNORECASE)
    return value


def strip_cjk_outside_spoken_tags(text: str) -> str:
    """Keep CJK only inside ``<d>...</d>`` tags (all other script is stripped)."""

    held: list[str] = []

    def mask(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"__H3KEEP{len(held) - 1}__"

    masked = _D_TAG_FULL_RE.sub(mask, str(text or ""))
    cleaned = CJK_RUN_RE.sub("", masked)
    cleaned = CJK_PUNCT_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[「」『』]", "", cleaned)
    cleaned = re.sub(r"This shot is titled\s*\.", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"This shot is\s*\.", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    # Remove punctuation debris left behind by clause-level CJK removal, e.g.
    # ``alley, 她很悲伤, neon`` -> ``alley,, neon`` -> ``alley, neon``.
    for _ in range(3):
        cleaned = re.sub(r",\s*,+", ",", cleaned)
        cleaned = re.sub(r",\s*\.", ".", cleaned)
        cleaned = re.sub(r"\.\s*,", ".", cleaned)
        cleaned = re.sub(r";\s*;+", ";", cleaned)
        cleaned = re.sub(r":\s*:+", ":", cleaned)
        cleaned = re.sub(r"([.;:])\s*[,]+", r"\1", cleaned)
        cleaned = re.sub(r"\.\s*\.+", ".", cleaned)
        cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = cleaned.strip()
    return re.sub(r"__H3KEEP(\d+)__", lambda m: held[int(m.group(1))], cleaned)


def strip_unofficial_beat_headings(text: str) -> str:
    cleaned = _UNOFFICIAL_BEAT_RE.sub("", str(text or ""))
    return _collapse(cleaned)


def _match_speaker_code(slots: Sequence[NormalizedSlot], speaker: str | None) -> str | None:
    if not speaker:
        return None
    wanted = re.sub(r"[（(][^）)]{0,16}[）)]", "", str(speaker)).strip().strip("「」\"'")
    if not wanted:
        return None
    for slot in _characters(slots):
        candidates = [slot.source_name or "", slot.label]
        for candidate in candidates:
            candidate = candidate.strip()
            if not candidate:
                continue
            if wanted == candidate or candidate in wanted or wanted in candidate:
                return slot.speaker
    return None


def _bare_speaker_name(raw: str | None) -> str:
    return re.sub(r"[（(][^）)]{0,16}[）)]", "", str(raw or "")).strip().strip("「」\"'")


def _speaker_codes(
    slots: Sequence[NormalizedSlot],
    lines: Sequence[tuple[DialogueLine, str]],
    warnings: list[str] | None = None,
) -> list[str]:
    """Bind every trusted dialogue line to a stable ``(S#)`` speaker label.

    * Existing character slots keep their ``S#`` (matched by source name or label).
    * A single character reference binds unmatched speakers to that character.
    * Additional / unreferenced speakers get deterministic synthetic labels
      ``S<n>`` in first-appearance order (a stable voice tag without a subject).
    * A line without a speaker defaults to the first character (or ``S1`` when
      there are no character references, e.g. T2VA).
    """

    characters = _characters(slots)
    used_numbers = [
        int(slot.speaker[1:])
        for slot in characters
        if slot.speaker and slot.speaker[1:].isdigit()
    ]
    next_number = max(used_numbers, default=0) + 1
    synthetic: dict[str, str] = {}
    codes: list[str] = []
    for item, _cleaned in lines:
        if item.speaker:
            matched = _match_speaker_code(slots, item.speaker)
            if matched:
                codes.append(matched)
                continue
            if len(characters) == 1:
                codes.append(characters[0].speaker or "S1")
                continue
            key = _bare_speaker_name(item.speaker) or str(item.speaker).strip()
            if key not in synthetic:
                synthetic[key] = f"S{next_number}"
                next_number += 1
                if warnings is not None and characters:
                    warnings.append(
                        f"dialogue speaker {item.speaker!r} has no matching character "
                        f"reference; assigned speaker label ({synthetic[key]})"
                    )
            codes.append(synthetic[key])
        elif len(characters) == 1:
            codes.append(characters[0].speaker or "S1")
        elif characters:
            if warnings is not None:
                warnings.append("dialogue line without a speaker was bound to (S1)")
            codes.append(characters[0].speaker or "S1")
        else:
            codes.append("S1")
    return codes


_QUIET_CLAUSE_RE = re.compile(
    r"\n{0,2}Only one speaker talks at a time;[^\n]*(?:makes no sound|completely closed)\.?",
    re.IGNORECASE,
)


def _strip_dialogue_blocks(text: str) -> str:
    """Remove old ``<d>`` blocks including generated speaker leads and quiet clause."""

    value = str(text or "")
    value = re.sub(
        r"\(S\d+\)\s*says(?: in an off-screen voiceover)?:\s*<d>[\s\S]*?</d>",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"(?m)(?:^|\n)[ \t]*Says:\s*<d>[\s\S]*?</d>",
        "\n",
        value,
        flags=re.IGNORECASE,
    )
    value = _D_TAG_FULL_RE.sub("", value)
    # Remove orphan/empty speaker lines left by earlier buggy compiles.
    value = re.sub(
        r"(?m)^[ \t]*(?:\(S\d+\)\s*says(?: in an off-screen voiceover)?:|Says:)[ \t]*$\n?",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\(S\d+\)\s*says(?: in an off-screen voiceover)?:\s*(?=\n|$)",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = _QUIET_CLAUSE_RE.sub("", value)
    return _collapse(value)


def _dialogue_blocks(
    slots: Sequence[NormalizedSlot],
    lines: Sequence[tuple[DialogueLine, str, str]],
) -> str:
    characters = _characters(slots)
    blocks: list[str] = []
    codes: list[str] = []
    for item, cleaned, code in lines:
        tag = h3_spoken_tag(cleaned)
        if not tag:
            continue
        codes.append(code)
        if item.voiceover:
            blocks.append(f"({code}) says in an off-screen voiceover: {tag}")
        else:
            blocks.append(f"({code}) says: {tag}")
    if blocks and (len(characters) >= 2 or len(set(codes)) >= 2):
        blocks.append(
            "Only one speaker talks at a time; every other on-screen character keeps their "
            "lips completely closed and makes no sound."
        )
    return "\n\n".join(blocks)


def _split_shot_chunks(body: str) -> list[tuple[int | None, str]]:
    held: list[str] = []

    def mask(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"__H3DG{len(held) - 1}__"

    masked = _D_TAG_FULL_RE.sub(mask, body)
    markers = list(re.finditer(r"\[Shot\s+(\d+)\]", masked))
    if not markers:
        restored = re.sub(r"__H3DG(\d+)__", lambda m: held[int(m.group(1))], masked)
        return [(None, restored)]
    chunks: list[tuple[int | None, str]] = []
    if markers[0].start() > 0:
        prefix = masked[: markers[0].start()]
        chunks.append(
            (None, re.sub(r"__H3DG(\d+)__", lambda m: held[int(m.group(1))], prefix))
        )
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(masked)
        chunk = masked[marker.start() : end]
        chunks.append(
            (
                int(marker.group(1)),
                re.sub(r"__H3DG(\d+)__", lambda m: held[int(m.group(1))], chunk),
            )
        )
    return chunks


def rewrite_spoken_tags(
    text: str,
    dialogue: Sequence[DialogueLine] | None,
    *,
    slots: Sequence[NormalizedSlot] = (),
    warnings: list[str] | None = None,
) -> str:
    """Rewrite ``<d>`` tags from a trusted dialogue list (or keep sanitised)."""

    if dialogue is None:
        return sanitize_d_tag_contents(text)

    items: list[tuple[DialogueLine, str]] = []
    for item in dialogue:
        cleaned = sanitize_spoken_line(item.text)
        if not cleaned:
            if warnings is not None and str(item.text).strip():
                warnings.append(f"dialogue line dropped as placeholder or stage direction: {item.text!r}")
            continue
        items.append((item, cleaned))

    if not items:
        cleaned = _strip_dialogue_blocks(text)
        return _strip_silent_speech_priming(cleaned)

    codes = _speaker_codes(slots, items, warnings)
    prepared: list[tuple[DialogueLine, str, str]] = [
        (item, cleaned, code)
        for (item, cleaned), code in zip(items, codes, strict=True)
    ]
    existing = [
        sanitize_spoken_line(match.group(2) or "")
        for match in _D_TAG_RE.finditer(str(text or ""))
    ]
    wanted = [line for _item, line, _code in prepared]
    required_codes = {code for _item, _line, code in prepared if code}
    existing_codes_ok = all(
        re.search(rf"\({code}\)", str(text or "")) for code in required_codes
    )
    if existing == wanted and existing_codes_ok:
        return sanitize_d_tag_contents(text)

    body = _strip_dialogue_blocks(text)
    body = strip_silent_priming_for_dialogue(body)
    body = strip_spoken_leaks_outside_tags(body, wanted)

    chunks = _split_shot_chunks(body)
    shot_numbers = [number for number, _ in chunks if number is not None]
    fallback_shot = shot_numbers[0] if shot_numbers else None
    grouped: dict[int | None, list[tuple[DialogueLine, str, str]]] = {}
    for item, cleaned, code in prepared:
        target: int | None
        if item.shot is not None and shot_numbers and item.shot in shot_numbers:
            target = item.shot
        elif fallback_shot is not None:
            target = fallback_shot
        else:
            target = None
        grouped.setdefault(target, []).append((item, cleaned, code))

    output: list[str] = []
    for number, chunk in chunks:
        block = _dialogue_blocks(slots, grouped.get(number, []))
        if block:
            text_chunk = chunk.rstrip()
            if number is None and output and text_chunk:
                chunk = f"{text_chunk}\n\n{block}"
            elif text_chunk:
                chunk = f"{text_chunk}\n\n{block}"
            else:
                chunk = block
        output.append(chunk.strip())
    result = "\n\n".join(part for part in output if part)
    return sanitize_d_tag_contents(result)


# ---------------------------------------------------------------------------
# Body normalisation
# ---------------------------------------------------------------------------


def _strip_alignment_lines(text: str) -> str:
    return _ALIGNMENT_LINE_RE.sub("", str(text or "")).strip()


def ensure_official_body(
    text: str,
    *,
    aesthetic: str | None = None,
    duration: float = 5.0,
) -> str:
    del duration
    cleaned = strip_unofficial_beat_headings(strip_code_fences(text or ""))
    cleaned = _strip_alignment_lines(cleaned)
    lead = style_lead(aesthetic)
    if not cleaned:
        return f"[Shot 1] {lead}, the shot begins."
    match = re.search(r"\[Shot\s+1\]", cleaned, flags=re.IGNORECASE)
    if match:
        prefix = cleaned[: match.start()].strip()
        rest = cleaned[match.end() :]
        rest = re.sub(
            r"^\s*At\s+\d{2}:\d{2}(?:\.\d+)?\s*[,.]?\s*",
            "",
            rest,
            flags=re.IGNORECASE,
        )
        merged = f"{prefix} {rest.strip()}".strip() if prefix else rest.strip()
        if not has_style_token(merged):
            merged = f"{lead}, {merged}".strip()
        return f"[Shot 1] {merged}".strip()
    if re.search(r"\[Shot\s+\d+\]", cleaned, flags=re.IGNORECASE):
        head = (
            f"[Shot 1] {lead}, the shot opens."
            if not has_style_token(cleaned)
            else "[Shot 1] The opening beat begins."
        )
        return f"{head}\n\n{cleaned}"
    body = cleaned
    if not has_style_token(body):
        body = f"{lead}, {body}".strip()
    return f"[Shot 1] {body}".strip()


def build_shots_body(
    shots: Sequence[ShotSpec],
    *,
    aesthetic: str | None,
    duration: float,
    warnings: list[str] | None = None,
) -> str:
    if not shots:
        raise H3CompileError("shots must not be empty", code="empty_shots")
    lead = style_lead(aesthetic)
    blocks: list[str] = []
    previous_at = 0.0
    for index, shot in enumerate(shots, start=1):
        text = strip_code_fences(shot.text or "").strip()
        text = re.sub(r"^\s*\[Shot\s+\d+\]\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\s*At\s+\d{2}:\d{2}(?:\.\d+)?\s*[,.]?\s*", "", text, flags=re.IGNORECASE)
        if not text:
            raise H3CompileError(f"shots[{index - 1}].text must not be empty", code="empty_shot")
        if index == 1:
            if shot.at_seconds is not None and shot.at_seconds > 0.01 and warnings is not None:
                warnings.append("Shot 1 must not carry a timestamp; the timestamp was dropped")
            body = text
            if not has_style_token(body):
                body = f"{lead}, {body}".strip()
            blocks.append(f"[Shot 1] {body}")
            continue
        at = shot.at_seconds
        if at is None:
            raise H3CompileError(
                f"shots[{index - 1}].at_seconds is required for shots after Shot 1",
                code="missing_shot_timestamp",
            )
        if at <= previous_at + 1e-6:
            raise H3CompileError(
                f"shots[{index - 1}].at_seconds must increase strictly",
                code="shot_timestamp_order",
            )
        if at >= duration:
            raise H3CompileError(
                f"shots[{index - 1}].at_seconds must be earlier than duration {duration:g}s",
                code="shot_timestamp_range",
            )
        previous_at = at
        blocks.append(f"[Shot {index}] At {format_h3_timestamp(at)}, {text}")
    return "\n\n".join(blocks)


def _split_identity_prefix(text: str, *, duration: float = 5.0) -> tuple[str, str]:
    match = re.search(r"\[Shot\s+1\]", text, flags=re.IGNORECASE)
    if not match:
        return "", text
    prefix = text[: match.start()].strip()
    if not prefix:
        return "", text
    looks_like_identity = bool(
        re.search(
            r"Picture identity labels:|Speaker lock|Reference pictures|"
            r"(?:^|\n)\s*\((?:S|P)\d+\)\s+is\b|"
            r"(?:^|\n)\s*<Picture\s+\d+>\s+is\s+the\s+(?:location|actual first frame|target last frame)",
            prefix,
            re.IGNORECASE,
        )
    )
    if not looks_like_identity:
        return "", text
    return prefix, text[match.start() :].strip()


def _strip_identity_prefix(text: str) -> str:
    prefix, rest = _split_identity_prefix(text)
    return rest if prefix else text


# ---------------------------------------------------------------------------
# Sections: parse / detect / render
# ---------------------------------------------------------------------------


def parse_sections(text: str) -> dict[str, Any]:
    sections: dict[str, str] = {}
    order: list[str] = []
    preamble: list[str] = []
    current: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        nonlocal current, buffer
        if current is not None:
            sections[current] = "\n".join(buffer).strip()
        buffer = []

    for line in strip_code_fences(text).splitlines():
        match = _HEADING_RE.match(line)
        if match:
            flush()
            current = match.group("name").lower()
            order.append(current)
            rest = match.group("rest").strip()
            buffer = [rest] if rest else []
            continue
        if current is None:
            preamble.append(line)
        else:
            buffer.append(line)
    flush()
    return {"sections": sections, "order": order, "preamble": "\n".join(preamble).strip()}


def detect_prompt_mode(text: str) -> str | None:
    parsed = parse_sections(text)
    sections = parsed["sections"]
    has_six = any(name in sections for name in ("subject_definitions", "detailed_description", "retention_analysis"))
    has_three = "integrated_multimodal_description" in sections
    if has_six and has_three:
        if "detailed_description" in sections and "subject_definitions" in sections:
            return "R2VA"
        return None
    if has_six:
        return "R2VA"
    if has_three:
        if re.search(r"aligns with the 0\.00-second mark", text, re.IGNORECASE) and re.search(
            r"Picture 2", text, re.IGNORECASE
        ):
            return "FL2VA"
        if re.search(
            r"<Picture\s+1>\s*\(from\s+\[?Shot\s+\d+\]?\)\s*aligns with the\s+\d+(?:\.\d+)?-second mark",
            text,
            re.IGNORECASE,
        ):
            return "L2VA"
        if re.search(r"at 0\.00 seconds into the target video", text, re.IGNORECASE):
            return "I2VA"
        return "T2VA"
    return None


def _max_shot_number(body: str) -> int:
    numbers = [int(match.group(1)) for match in re.finditer(r"\[Shot\s+(\d+)\]", body, re.IGNORECASE)]
    return max(numbers) if numbers else 1


def _alignment_line(mode: str, duration: float, body: str) -> str:
    end = f"{max(1.0, float(duration or 5.0)):.2f}"
    last = _max_shot_number(body)
    if mode == "I2VA":
        return (
            "For the target video, at 0.00 seconds into the target video, "
            "<Picture 1> (from [Shot 1]) is fully referenced."
        )
    if mode == "FL2VA":
        return (
            "How the reference pictures align with the target video — "
            f"Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
            f"Picture 2 (from Shot {last}) aligns with the {end}-second mark of the target video."
        )
    if mode == "L2VA":
        return (
            "How the reference pictures align with the target video — "
            f"<Picture 1> (from [Shot {last}]) aligns with the {end}-second mark of the target video."
        )
    return ""


def _render_sections(
    *,
    mode: str,
    body: str,
    blocks: str,
    definitions: str,
    summary: str,
    retention: str,
    soundscape: str,
    music: str,
    duration: float,
) -> tuple[str, dict[str, str]]:
    if mode == "R2VA":
        sections = {
            "subject_definitions": definitions or MISSING_REFERENCED_SUBJECT,
            "summary": summary,
            "retention_analysis": retention,
            "detailed_description": body,
            "overall_soundscape": soundscape,
            "non_diegetic_music": music,
        }
        rendered = "\n\n".join(f"{name}:\n{sections[name]}" for name in SIX_SECTION_FIELDS)
        return rendered.strip() + "\n", sections
    body_with_blocks = f"{blocks}\n\n{body}".strip() if blocks else body
    sections = {
        "integrated_multimodal_description": body_with_blocks,
        "overall_soundscape": soundscape,
        "non_diegetic_music": music,
    }
    alignment = _alignment_line(mode, duration, body_with_blocks)
    rendered_sections = "\n\n".join(
        f"{name}:\n{sections[name]}" for name in THREE_SECTION_FIELDS
    )
    rendered = f"{alignment}\n\n{rendered_sections}" if alignment else rendered_sections
    return rendered.strip() + "\n", sections


# ---------------------------------------------------------------------------
# Compile / patch
# ---------------------------------------------------------------------------


def _normalize_audio_values(
    soundscape: str | None,
    music: str | None,
    *,
    warnings: list[str],
) -> tuple[str, str]:
    sound = strip_cjk_outside_spoken_tags(str(soundscape or "").strip())
    if soundscape and not sound:
        warnings.append("overall_soundscape contained only CJK text and fell back to the default")
    sound = sound or DEFAULT_SOUNDSCAPE
    raw_music = str(music or "").strip()
    music_clean = strip_cjk_outside_spoken_tags(raw_music)
    if raw_music and not music_clean:
        warnings.append("non_diegetic_music contained only CJK text and was set to N/A")
    if not music_clean or music_clean.casefold() in {
        "none",
        "no music",
        "no bgm",
        "n/a",
        "na",
        "off",
    }:
        music_clean = "N/A"
    return sound, music_clean


def _validate_duration(duration: float) -> None:
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise H3CompileError("duration must be a number", code="invalid_duration")
    if not (MIN_DURATION_SEC - 1e-6 <= float(duration) <= MAX_DURATION_SEC + 1e-6):
        raise H3CompileError(
            f"duration must be between {MIN_DURATION_SEC:g} and {MAX_DURATION_SEC:g} seconds",
            code="invalid_duration",
        )


def _metadata_for(
    slots: Sequence[NormalizedSlot],
    spec: H3PromptInput,
    dialogue: Sequence[DialogueLine] | None,
) -> dict[str, Any]:
    lines = list(dialogue or ())
    return {
        "reference_count": len(slots),
        "character_count": len(_characters(slots)),
        "prop_count": sum(1 for slot in slots if slot.kind == "prop"),
        "scene_count": sum(1 for slot in slots if slot.kind == "scene"),
        "dialogue_count": len(lines),
        "spoken_count": len(lines),
        "duration_seconds": float(spec.duration),
        "internal_shot_plan": internal_shot_plan(spec.duration, len(lines)),
    }


def compile_h3_prompt(value: Any) -> H3CompileResult:
    """Compile a fresh official H3 prompt from structured input."""

    spec = coerce_input(value)
    _validate_duration(spec.duration)
    warnings: list[str] = []
    slots = normalize_slots(spec.references)
    mode = resolve_mode(spec.mode, slots)
    if mode == "R2VA" and not slots:
        raise H3CompileError(
            "R2VA reference mode requires at least one reference slot",
            code="missing_references",
        )
    if spec.prompt is not None and spec.description is None and not spec.shots:
        return patch_h3_prompt(spec)
    if spec.prompt is not None and (spec.description is not None or spec.shots):
        raise H3CompileError(
            "provide either prompt (to patch) or description/shots (to compile), not both",
            code="ambiguous_input",
        )
    def _check_english_prose(raw_text: str) -> None:
        prose = _D_TAG_FULL_RE.sub("", strip_code_fences(raw_text or ""))
        if not re.search(r"[A-Za-z]{2,}", prose):
            raise H3CompileError(
                "shot body must contain English prose; CJK text is only allowed inside <d> dialogue tags",
                code="body_not_english",
            )
        if CJK_RE.search(prose):
            raise H3CompileError(
                "shot body contains CJK text outside <d> tags; translate the prose to English "
                "and keep only spoken lines inside <d>...</d>",
                code="body_not_english",
            )

    if spec.shots:
        for shot in spec.shots:
            _check_english_prose(shot.text)
        body = build_shots_body(
            spec.shots, aesthetic=spec.aesthetic, duration=spec.duration, warnings=warnings
        )
    elif spec.description is not None:
        _check_english_prose(spec.description)
        body = ensure_official_body(
            spec.description, aesthetic=spec.aesthetic, duration=spec.duration
        )
    else:
        raise H3CompileError(
            "compile requires description or shots", code="missing_description"
        )
    body = strip_code_fences(body)
    body = strip_cjk_outside_spoken_tags(body)
    if not re.search(r"[A-Za-z]{2,}", _D_TAG_FULL_RE.sub("", body)):
        raise H3CompileError(
            "shot body must contain English prose; CJK text is only allowed inside <d> dialogue tags",
            code="body_not_english",
        )
    body = rewrite_spoken_tags(body, spec.dialogue, slots=slots, warnings=warnings)
    body = strip_cjk_outside_spoken_tags(body)
    body = ensure_official_body(body, aesthetic=spec.aesthetic, duration=spec.duration)
    body = rewrite_spoken_tags(body, spec.dialogue, slots=slots, warnings=warnings)
    soundscape, music = _normalize_audio_values(spec.soundscape, spec.music, warnings=warnings)
    definitions = subject_definitions_block(slots) if mode == "R2VA" else ""
    summary = summary_block(spec, slots) if mode == "R2VA" else ""
    retention = retention_analysis_block(slots) if mode == "R2VA" else ""
    blocks = identity_block(slots, duration=spec.duration, mode=mode) if mode != "R2VA" else ""
    prompt_text, sections = _render_sections(
        mode=mode,
        body=body,
        blocks=blocks,
        definitions=definitions,
        summary=summary,
        retention=retention,
        soundscape=soundscape,
        music=music,
        duration=spec.duration,
    )
    validation = validate_h3_prompt(
        prompt_text,
        mode=mode,
        duration=spec.duration,
        dialogue=[item.text for item in spec.dialogue] if spec.dialogue is not None else None,
        images=len(slots) if slots else None,
    )
    return H3CompileResult(
        prompt=prompt_text,
        mode=mode,
        sections=sections,
        issues=validation.issues,
        warnings=list(dict.fromkeys([*warnings, *validation.warnings])),
        metadata=_metadata_for(slots, spec, spec.dialogue),
    )


def _inherit_identity_block(body: str) -> tuple[str, str]:
    return _split_identity_prefix(body)


def patch_h3_prompt(value: Any) -> H3CompileResult:
    """Repair an existing prompt so it satisfies Tela's H3 hard structure."""

    spec = coerce_input(value)
    _validate_duration(spec.duration)
    if spec.prompt is None:
        return compile_h3_prompt(spec)
    source = strip_code_fences(spec.prompt)
    if not source.strip():
        raise H3CompileError("prompt must not be empty", code="empty_prompt")
    warnings: list[str] = []
    slots = normalize_slots(spec.references)
    explicit_mode = normalize_mode_name(spec.mode) if spec.mode else None
    detected = detect_prompt_mode(source)
    target_mode = resolve_mode(explicit_mode, slots, source)
    parsed = parse_sections(source)
    sections = parsed["sections"]
    has_three = "integrated_multimodal_description" in sections
    has_six = any(
        name in sections for name in ("subject_definitions", "summary", "retention_analysis", "detailed_description")
    )
    if has_three and has_six:
        warnings.append("six-section and three-section fields were mixed; the target mode was kept")
    if detected and explicit_mode and detected != explicit_mode:
        if detected in THREE_SECTION_MODES and explicit_mode in THREE_SECTION_MODES:
            pass
        else:
            warnings.append(
                f"prompt format was converted from {detected} to {explicit_mode}"
            )
    if target_mode == "R2VA":
        raw_body = sections.get("detailed_description") or sections.get(
            "integrated_multimodal_description"
        ) or source
        existing_identity, body = _inherit_identity_block(raw_body)
        existing_defs = sections.get("subject_definitions", "")
        existing_summary = sections.get("summary", "")
        existing_retention = sections.get("retention_analysis", "")
        sound_raw = sections.get("overall_soundscape")
        music_raw = sections.get("non_diegetic_music")
    else:
        raw_body = sections.get("integrated_multimodal_description") or sections.get(
            "detailed_description"
        ) or source
        existing_identity, body = _inherit_identity_block(raw_body)
        existing_defs = ""
        existing_summary = ""
        existing_retention = ""
        sound_raw = sections.get("overall_soundscape")
        music_raw = sections.get("non_diegetic_music")
    cjk_outside_body = _has_cjk_outside_spoken_tags(body)
    cjk_outside_identity = _has_cjk_outside_spoken_tags(existing_identity)
    body = ensure_official_body(body, aesthetic=spec.aesthetic, duration=spec.duration)
    cjk_outside_body = cjk_outside_body or _has_cjk_outside_spoken_tags(body)
    body = strip_cjk_outside_spoken_tags(body)
    if cjk_outside_body or cjk_outside_identity:
        warnings.append(
            "CJK text outside <d> tags was stripped; only <d> dialogue may contain Chinese"
        )
    body = rewrite_spoken_tags(body, spec.dialogue, slots=slots, warnings=warnings)
    if spec.dialogue is None and not re.search(r"[A-Za-z]{2,}", _D_TAG_FULL_RE.sub("", body)):
        warnings.append("shot body has very little English prose after CJK cleanup")
    soundscape, music = _normalize_audio_values(
        spec.soundscape if spec.soundscape is not None else sound_raw,
        spec.music if spec.music is not None else music_raw,
        warnings=warnings,
    )
    if target_mode == "R2VA":
        if slots:
            definitions = subject_definitions_block(slots)
            summary_spec = spec
            if spec.task_types is None:
                preserved_types = _existing_task_types(existing_summary)
                if preserved_types:
                    summary_spec = replace(spec, task_types=preserved_types)
            summary = summary_block(summary_spec, slots)
            retention = retention_analysis_block(slots)
        else:
            definitions = existing_defs.strip() or MISSING_REFERENCED_SUBJECT
            summary = existing_summary.strip() or (
                f"{_summary_task_prefix(spec)} The target video follows the written shot."
            )
            retention = existing_retention.strip()
        summary = _ensure_summary_prefix(summary)
        blocks = ""
    else:
        definitions = ""
        summary = ""
        retention = ""
        if slots:
            blocks = identity_block(slots, duration=spec.duration, mode=target_mode)
        else:
            blocks = existing_identity.strip()
        blocks = strip_cjk_outside_spoken_tags(blocks)
        summary = ""
    prompt_text, result_sections = _render_sections(
        mode=target_mode,
        body=body,
        blocks=blocks,
        definitions=definitions,
        summary=summary,
        retention=retention,
        soundscape=soundscape,
        music=music,
        duration=spec.duration,
    )
    validation = validate_h3_prompt(
        prompt_text,
        mode=target_mode,
        duration=spec.duration,
        dialogue=[item.text for item in spec.dialogue] if spec.dialogue is not None else None,
        images=len(slots) if slots else None,
    )
    return H3CompileResult(
        prompt=prompt_text,
        mode=target_mode,
        sections=result_sections,
        issues=validation.issues,
        warnings=list(dict.fromkeys([*warnings, *validation.warnings])),
        metadata=_metadata_for(slots, spec, spec.dialogue),
    )


def _ensure_summary_prefix(summary: str) -> str:
    text = str(summary or "").strip()
    if not text:
        return "[reference generation] The target video follows the written shot."
    match = re.match(r"^\[([^\]]+)\]\s*(.*)$", text, flags=re.DOTALL)
    if match:
        parts = [part.strip() for part in match.group(1).split("+") if part.strip()]
        if parts and all(part in TASK_TYPES for part in parts):
            return text
        return f"[reference generation] {match.group(2).strip()}".strip()
    return f"[reference generation] {text}".strip()


def _existing_task_types(summary: str) -> tuple[str, ...] | None:
    match = re.match(r"^\[([^\]]+)\]", str(summary or "").strip())
    if not match:
        return None
    parts = tuple(part.strip() for part in match.group(1).split("+") if part.strip())
    if parts and all(part in TASK_TYPES for part in parts):
        return parts
    return None


def compile_or_patch(value: Any) -> H3CompileResult:
    """API/CLI convenience: patch when ``prompt`` is supplied, else compile."""

    spec = coerce_input(value)
    if spec.prompt is not None and spec.description is None and not spec.shots:
        return patch_h3_prompt(spec)
    return compile_h3_prompt(spec)


# ---------------------------------------------------------------------------
# Validation / risk lint
# ---------------------------------------------------------------------------


def _extract_defined_tags(definitions: str) -> set[str]:
    defined: set[str] = set()
    for line in str(definitions or "").splitlines():
        match = re.match(r"\s*<(\w+)\s+(\d+)>", line)
        if match:
            defined.add(f"{match.group(1)} {match.group(2)}")
    return defined


def _check_shots(
    body: str,
    issues: list[str],
    warnings: list[str],
    *,
    duration: float | None = None,
) -> None:
    masked = _D_TAG_FULL_RE.sub("__D__", body)
    matches = list(_SHOT_MARKER_RE.finditer(masked))
    if not matches:
        issues.append("missing [Shot 1] marker")
        return
    prev_n = 0
    prev_t = -1.0
    times = [0.0]
    for match in matches:
        number = int(match.group(1))
        if number == 1:
            if match.group(2):
                issues.append("[Shot 1] must not carry a timestamp")
        else:
            if number != prev_n + 1:
                warnings.append(f"[Shot {number}] numbering is not consecutive (previous {prev_n})")
            if not match.group(2):
                issues.append(f'[Shot {number}] is missing its "At MM:SS.mmm" cut timestamp')
            else:
                seconds = int(match.group(3)) * 60 + float(match.group(4))
                if seconds <= prev_t:
                    issues.append(
                        f"[Shot {number}] timestamp {seconds:.3f}s is not strictly increasing"
                    )
                prev_t = seconds
                if seconds > MAX_DURATION_SEC + 0.001:
                    issues.append(
                        f"[Shot {number}] timestamp {seconds:.3f}s exceeds {MAX_DURATION_SEC:g}s"
                    )
                if duration is not None and seconds >= float(duration) - 1e-6:
                    issues.append(
                        f"[Shot {number}] timestamp {seconds:.3f}s is not earlier than duration {duration:g}s"
                    )
                times.append(seconds)
        prev_n = number
    if matches and int(matches[0].group(1)) != 1:
        issues.append("[Shot 1] must be the first shot marker")
    for index in range(1, len(times)):
        gap = times[index] - times[index - 1]
        if 1e-6 < gap < 1.5 - 1e-6:
            warnings.append(
                f"shot {index} is only {gap:.2f}s long; check that it holds at most one action and one small change"
            )


def validate_h3_prompt(
    prompt: str,
    *,
    mode: str | None = None,
    duration: float | None = None,
    dialogue: Sequence[str] | None = None,
    images: int | None = None,
    audios: int | None = None,
    videos: int | None = None,
    files: int | None = None,
) -> H3Validation:
    """Validate hard structure, tags, dialogue and material limits."""

    text = strip_code_fences(str(prompt or ""))
    issues: list[str] = []
    warnings: list[str] = []
    if not text.strip():
        return H3Validation(mode=mode, issues=["prompt is empty"])
    parsed = parse_sections(text)
    sections = parsed["sections"]
    detected = detect_prompt_mode(text)
    expected_mode = normalize_mode_name(mode) if mode else detected
    if mode is not None:
        expected_mode = normalize_mode_name(mode)
        if expected_mode not in H3_MODES:
            issues.append(f"unknown H3 mode {mode!r}")
        elif detected and detected != expected_mode:
            if not (
                detected in THREE_SECTION_MODES
                and expected_mode in THREE_SECTION_MODES
                and detected == expected_mode
            ):
                issues.append(
                    f"prompt format does not match mode {expected_mode} (detected {detected})"
                )
    if expected_mode is None:
        issues.append(
            "cannot identify prompt format: expected integrated_multimodal_description "
            "or subject_definitions/detailed_description"
        )
        return H3Validation(mode=None, issues=issues, warnings=warnings)

    six_exclusive = (
        "subject_definitions",
        "summary",
        "retention_analysis",
        "detailed_description",
    )
    has_six = any(name in sections for name in six_exclusive)
    has_three = "integrated_multimodal_description" in sections
    if has_six and has_three:
        issues.append(
            "six-section and three-section fields are mutually exclusive; do not mix them"
        )
    if expected_mode == "R2VA":
        missing = [name for name in SIX_SECTION_FIELDS if name not in sections]
        if missing:
            issues.append(f"missing six-section field(s): {', '.join(missing)}")
        present_six = [name for name in SIX_SECTION_FIELDS if name in sections]
        ordered_six = [
            name
            for name in dict.fromkeys(parsed["order"])
            if name in SIX_SECTION_FIELDS
        ]
        if ordered_six != present_six:
            issues.append(
                "six-section order must be: " + " -> ".join(SIX_SECTION_FIELDS)
            )
        for name in SIX_SECTION_FIELDS:
            if name in sections and not sections[name].strip():
                issues.append(f"field {name} is empty")
            elif name not in sections:
                pass
        if "integrated_multimodal_description" in sections:
            issues.append("R2VA must not contain integrated_multimodal_description")
        definitions = sections.get("subject_definitions", "")
        defined = _extract_defined_tags(definitions)
        tags_in_defs = {f"{m.group(1)} {m.group(2)}" for m in _ANY_TAG_RE.finditer(definitions)}
        if not tags_in_defs:
            issues.append(
                "subject_definitions does not define any <Subject>/<Picture>/<Video>/<Audio> tag"
            )
        all_defined = defined | tags_in_defs
        rest = text.replace(definitions, "")
        used = {f"{m.group(1)} {m.group(2)}" for m in _ANY_TAG_RE.finditer(rest)}
        undefined = sorted(used - all_defined)
        if undefined:
            issues.append(f"tags used but not defined in subject_definitions: {', '.join(undefined)}")
        summary = sections.get("summary", "")
        prefix_match = re.match(r"^\[([^\]]+)\]", summary.strip())
        if not prefix_match:
            issues.append("summary must start with a [task type] prefix")
        else:
            parts = [part.strip() for part in prefix_match.group(1).split("+") if part.strip()]
            bad = [part for part in parts if part not in TASK_TYPES]
            if bad:
                issues.append(f"summary has invalid task type(s): {', '.join(bad)}")
            elif len(parts) != len(set(parts)):
                warnings.append("summary task types contain duplicates")
        retention = sections.get("retention_analysis", "")
        if re.search(r"\(S\d+\)", retention):
            issues.append("retention_analysis must not contain (S#) speaker labels")
        for line in retention.splitlines():
            line = line.strip()
            if not line:
                continue
            match = re.match(
                r"^<(\w+)\s+(\d+)>\s*(?:\([^()]*\))?\s*:\s*([A-Za-z_]+)", line
            )
            if not match:
                if line.startswith("<"):
                    warnings.append(f"malformed retention_analysis line: {line[:60]}")
                continue
            kind, number, marker = match.group(1), match.group(2), match.group(3)
            marker_set = AUDIO_RETENTION_MARKERS if kind.casefold() == "audio" else VISUAL_RETENTION_MARKERS
            if marker not in marker_set:
                issues.append(
                    f"<{kind} {number}> uses invalid retention marker {marker!r}"
                )
        ret_defined = {
            f"{kind} {number}"
            for kind, number in re.findall(r"^<(\w+)\s+(\d+)>", retention, flags=re.MULTILINE)
        }
        missing_ret = sorted(defined - ret_defined)
        if missing_ret:
            warnings.append(
                f"retention_analysis has no entry for: {', '.join(missing_ret)}"
            )
        if not sections.get("detailed_description", "").strip():
            issues.append("detailed_description is empty")
        detail_body = sections.get("detailed_description", "") or text
        _check_shots(detail_body, issues, warnings, duration=duration)
    else:
        missing = [name for name in THREE_SECTION_FIELDS if name not in sections]
        if missing:
            issues.append(f"missing three-section field(s): {', '.join(missing)}")
        for name in THREE_SECTION_FIELDS:
            if name in sections and not sections[name].strip():
                issues.append(f"field {name} is empty")
        if "detailed_description" in sections or "subject_definitions" in sections:
            issues.append(
                f"{expected_mode} must not contain six-section fields "
                "(subject_definitions/detailed_description/retention_analysis)"
            )
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if expected_mode in ("I2VA", "FL2VA", "L2VA"):
            if not _ALIGNMENT_LEAD_RE.match(first_line):
                issues.append(
                    f"{expected_mode} must start with its reference alignment line"
                )
            if expected_mode == "I2VA" and not re.search(
                r"at 0\.00 seconds into the target video", text, re.IGNORECASE
            ):
                issues.append("I2VA is missing the 0.00-second first-frame alignment sentence")
            if expected_mode == "FL2VA" and not (
                re.search(r"aligns with the 0\.00-second mark", text, re.IGNORECASE)
                and re.search(r"Picture 2", text, re.IGNORECASE)
            ):
                issues.append("FL2VA is missing the first/last-frame alignment sentence")
            if expected_mode == "L2VA" and not re.search(
                r"<Picture\s+1>\s*\(from\s+\[?Shot\s+\d+\]?\)\s*aligns with the\s+\d+(?:\.\d+)?-second mark",
                text,
                re.IGNORECASE,
            ):
                issues.append("L2VA is missing the last-frame alignment sentence")
        elif expected_mode == "T2VA":
            if first_line and not first_line.startswith("integrated_multimodal_description"):
                warnings.append(
                    "T2VA prompt should begin with integrated_multimodal_description:"
                )
            if re.search(r"<Picture\s+1>", sections.get("integrated_multimodal_description", "")):
                warnings.append(
                    "prompt references <Picture 1> without an I2VA/FL2VA/L2VA alignment sentence"
                )
        body = sections.get("integrated_multimodal_description", "") or text
        if expected_mode == "I2VA" and re.search(r"<Picture\s*1>", body):
            if not re.search(r"at 0\.00 seconds into the target video", text, re.IGNORECASE):
                issues.append(
                    "I2VA is missing the 0.00-second first-frame alignment sentence"
                )
        _check_shots(body, issues, warnings, duration=duration)

    # Common rules ---------------------------------------------------------
    if _UNOFFICIAL_BEAT_RE.search(text):
        issues.append("remove unofficial beat headings like 'From 0.00s to 1.50s:'")
    outside = _D_TAG_FULL_RE.sub("", text)
    if CJK_RE.search(outside):
        issues.append("Chinese text is only allowed inside <d> dialogue tags")
    previous_d_end = 0
    for index, match in enumerate(_D_TAG_RE.finditer(text), start=1):
        meta = (match.group(1) or "").strip()
        inner = (match.group(2) or "").strip()
        lead = text[max(previous_d_end, match.start() - 260) : match.start()]
        if not re.search(r"\(S\d+\)", lead):
            issues.append(
                f"<d> tag #{index} has no speaker binding (S#) before the dialogue tag"
            )
        previous_d_end = match.end()
        if not meta:
            issues.append(f"<d> tag #{index} is missing a language tag such as [Chinese]")
        elif meta.split(",", 1)[0].strip() not in {"Chinese", "English", "Japanese", "Korean"}:
            warnings.append(f"<d> tag #{index} uses a non-standard language tag [{meta}]")
        cleaned = sanitize_spoken_line(inner)
        if not cleaned:
            issues.append(f"<d> tag #{index} is empty, a placeholder or a stage direction")
        elif cleaned != re.sub(r"\s+", " ", inner).strip():
            warnings.append(f"<d> tag #{index} contains stage directions or extra formatting")
    empty_speaker_lines = re.findall(
        r"(?mi)^[ \t]*(?:\(S\d+\)\s*says(?: in an off-screen voiceover)?:|Says:)[ \t]*$",
        text,
    )
    if empty_speaker_lines:
        issues.append(
            "empty speaker line found "
            f"({len(empty_speaker_lines)} occurrence(s); says:/Says: without a <d> tag or duplicate lines)"
        )

    if expected_mode in ("I2VA", "FL2VA"):
        for line in text.splitlines():
            if "<Picture 1>" in line and "not the first frame" in line:
                warnings.append(
                    "first-frame picture <Picture 1> is described as 'not the first frame'"
                )
                break
    tagged = [sanitize_spoken_line(match.group(2) or "") for match in _D_TAG_RE.finditer(text)]
    if dialogue is not None:
        wanted = [sanitize_spoken_line(line) for line in dialogue]
        wanted = [line for line in wanted if line]
        if tagged != wanted:
            issues.append(
                "spoken <d> tags must match the trusted dialogue list exactly and in order"
            )
            if any(line and line not in tagged for line in wanted):
                issues.append("trusted dialogue line is missing from <d> tags")
            if any(line and line not in wanted for line in tagged):
                issues.append("<d> tags contain lines that are not in the trusted dialogue list")
    elif tagged:
        pass
    sound = "overall_soundscape" in sections
    music_field = "non_diegetic_music" in sections
    if not sound:
        issues.append("missing field overall_soundscape")
    if not music_field:
        issues.append("missing field non_diegetic_music")
    if music_field:
        music_value = sections.get("non_diegetic_music", "").strip()
        if not music_value:
            issues.append("field non_diegetic_music is empty (use N/A when there is no music)")
        elif not re.match(r"^N/?A\b", music_value, re.IGNORECASE) and re.search(
            r"无背景音乐|不要背景音乐|无配乐|没有音乐|不要音乐|no music",
            outside,
            re.IGNORECASE,
        ):
            warnings.append(
                "prompt says there is no music but non_diegetic_music is not N/A"
            )
    if not music_field and re.search(r"无背景音乐|不要背景音乐|no music", outside, re.IGNORECASE):
        warnings.append("prompt says no music but non_diegetic_music: N/A is missing")

    core_chars = len(re.sub(r"\s+", "", text))
    if core_chars > MAX_PROMPT_CHARS:
        issues.append(f"prompt has {core_chars} non-space characters (hard limit {MAX_PROMPT_CHARS})")
    elif core_chars > WARN_PROMPT_CHARS:
        warnings.append(f"prompt has {core_chars} non-space characters; consider trimming near the limit")

    picture_numbers = {int(m.group(1)) for m in re.finditer(r"<Picture\s+(\d+)>", text)}
    audio_numbers = {int(m.group(1)) for m in re.finditer(r"<Audio\s+(\d+)>", text)}
    video_numbers = {int(m.group(1)) for m in re.finditer(r"<Video\s+(\d+)>", text)}
    if picture_numbers:
        maximum = max(picture_numbers)
        if images is not None and maximum > images:
            issues.append(
                f"<Picture {maximum}> exceeds the provided image count {images}; renumber per request"
            )
        elif maximum > MAX_IMAGE_REFS:
            issues.append(f"<Picture {maximum}> exceeds the H3 limit of {MAX_IMAGE_REFS} images")
        if sorted(picture_numbers) != list(range(1, maximum + 1)):
            warnings.append(
                f"<Picture N> numbering is not continuous from 1: {sorted(picture_numbers)}"
            )
    if images is not None and images > MAX_IMAGE_REFS:
        issues.append(f"{images} images exceed the H3 limit of {MAX_IMAGE_REFS}")
    if audios is not None and audios > MAX_AUDIO_REFS:
        issues.append(f"{audios} audio references exceed the H3 limit of {MAX_AUDIO_REFS}")
    if videos is not None and videos > MAX_VIDEO_REFS:
        issues.append(f"{videos} video references exceed the H3 limit of {MAX_VIDEO_REFS}")
    total_files = (
        files
        if files is not None
        else (images if images is not None else len(picture_numbers))
        + (audios if audios is not None else len(audio_numbers))
        + (videos if videos is not None else len(video_numbers))
    )
    if total_files > MAX_MIXED_REFS:
        issues.append(f"{total_files} mixed reference files exceed the H3 limit of {MAX_MIXED_REFS}")
    if re.search(r"one-take|一镜到底", text, re.IGNORECASE) and re.search(r"\[Shot\s+\d+\]", text):
        warnings.append("one-take prompt should not keep [Shot N] markers")
    blacklist_hits = [term for term in BLACKLIST_TERMS if term in outside]
    if blacklist_hits:
        warnings.append(f"vague/filler terms found: {', '.join(blacklist_hits)}")
    if outside.count("This shot is .") or re.search(r"\bThis shot is\s*\.", outside):
        issues.append("dangling sentence 'This shot is.' found in the prompt")
    if re.search(r"\bLocation facts\s*:", outside, re.IGNORECASE):
        warnings.append("scene facts were appended as 'Location facts:'")
    if re.search(r"【[^】]+】", outside):
        warnings.append("in-story screen text markers 【...】 are not allowed outside <d> tags")
    return H3Validation(mode=expected_mode, issues=list(dict.fromkeys(issues)), warnings=list(dict.fromkeys(warnings)))


def _has_affirmative_match(pattern: str, line: str) -> bool:
    for match in re.finditer(pattern, line, flags=re.IGNORECASE):
        prefix = line[max(0, match.start() - 16) : match.start()]
        if _NEG_CONTEXT_RE.search(prefix) or _NEG_CONTEXT_EN_RE.search(prefix):
            continue
        return True
    return False


def scan_h3_risks(text: str) -> list[dict[str, Any]]:
    """Scan a storyboard/prompt for H3 producibility risks (A/B/C levels)."""

    findings: list[dict[str, Any]] = []
    for line_number, line in enumerate(str(text or "").splitlines(), start=1):
        for level, rule, pattern, suggestion in RISK_RULES:
            if _has_affirmative_match(pattern, line):
                findings.append(
                    {
                        "line": line_number,
                        "level": level,
                        "rule": rule,
                        "suggestion": suggestion,
                        "excerpt": line.strip()[:90],
                    }
                )
    return findings


def is_complete_ref2va(text: str) -> bool:
    sections = parse_sections(text)["sections"]
    return all(name in sections and sections[name].strip() for name in SIX_SECTION_FIELDS)


def is_official_h3_prompt(text: str) -> bool:
    sections = parse_sections(text)["sections"]
    has_audio = "overall_soundscape" in sections and "non_diegetic_music" in sections
    has_base = "integrated_multimodal_description" in sections
    has_ref = (
        "subject_definitions" in sections and "detailed_description" in sections
    )
    if not (has_audio and (has_base or has_ref)):
        return False
    if has_base and has_ref:
        return False
    return not _has_cjk(_D_TAG_FULL_RE.sub("", text))


def is_messy_h3_prompt(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if re.search(r"Play the following director notes", value, re.IGNORECASE):
        return True
    if re.search(r"subject_definitions\s*:", value, re.IGNORECASE) and not is_complete_ref2va(value):
        return True
    if re.search(r"the place named in the director notes", value, re.IGNORECASE):
        return True
    outside = _D_TAG_FULL_RE.sub("", value)
    return bool(CJK_RE.search(outside))


def is_h3_fill_template(text: str) -> bool:
    value = str(text or "")
    markers = (
        r"hands, clothing and the air in the place start to move",
        r"brows, eyes and mouth show a specific emotion, not a blank stare",
        r"the core action completes, residual breath and eye motion remain",
        r"Play the following director notes",
    )
    return any(re.search(marker, value, re.IGNORECASE) for marker in markers)


def is_lifeless_h3_prompt(text: str) -> bool:
    value = str(text or "")
    if not value.strip():
        return True
    if is_h3_fill_template(value):
        return True
    repeated_static = len(re.findall(r"camera holds a static shot", value, re.IGNORECASE)) >= 2
    generic_timeline = bool(
        re.search(
            r"Begin with the opening frame[\s\S]*Faces show a specific reaction[\s\S]*"
            r"Hold the last expression and let the frame breathe",
            value,
            re.IGNORECASE,
        )
    )
    restrained_conflict = bool(
        re.search(r"no pan, tilt, or zoom", value, re.IGNORECASE)
        and re.search(
            r"restrained camera move|push-in|pull-out|pan right|tilt up|arc around",
            value,
            re.IGNORECASE,
        )
    )
    return (repeated_static and generic_timeline) or restrained_conflict


def compiled_h3_prompt_needs_rebuild(text: str | None) -> bool:
    value = str(text or "").strip()
    if not value:
        return True
    if is_lifeless_h3_prompt(value):
        return True
    if re.search(
        r"<d>\s*\[(?:Chinese|English|Japanese|Korean)\]\s*(?:无|没有|无对白|无台词|none|N/A)\s*</d>",
        value,
        re.IGNORECASE,
    ):
        return True
    if re.search(r"integrated_multimodal_description\s*:", value, re.IGNORECASE) and not re.search(
        r"\[Shot\s+1\]", value, re.IGNORECASE
    ):
        return True
    if re.search(r"subject_definitions\s*:", value, re.IGNORECASE) and not re.search(
        r"\[Shot\s+1\]", value, re.IGNORECASE
    ):
        return True
    if re.search(r"is this person's character design", value, re.IGNORECASE) and not re.search(
        r"\(S\d+\)\s+is\b", value
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8")


def _read_json(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tela-h3-compile",
        description="Compile, patch and validate MiniMax H3 prompts (deterministic).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    compile_parser = sub.add_parser("compile", help="compile or patch a prompt from JSON input")
    compile_parser.add_argument("--input", "-i", required=True, help="JSON input file or - for stdin")
    compile_parser.add_argument("--json", action="store_true", help="print the full JSON result")
    compile_parser.add_argument("--out", "-o", help="write the prompt (or JSON) to this file")

    validate_parser = sub.add_parser("validate", help="validate an existing prompt")
    validate_parser.add_argument("--prompt-file", "-p", required=True, help="prompt file or - for stdin")
    validate_parser.add_argument("--mode", choices=H3_MODE_CHOICES)
    validate_parser.add_argument("--duration", type=float)
    validate_parser.add_argument("--dialogue-file", help="JSON list of trusted dialogue lines")
    validate_parser.add_argument("--images", type=int)
    validate_parser.add_argument("--audios", type=int)
    validate_parser.add_argument("--videos", type=int)
    validate_parser.add_argument("--files", type=int)
    validate_parser.add_argument("--json", action="store_true")

    risks_parser = sub.add_parser("risks", help="scan a prompt/storyboard for H3 risks")
    risks_parser.add_argument("file")
    risks_parser.add_argument("--json", action="store_true")
    risks_parser.add_argument("--strict", action="store_true", help="exit 1 on any level-A finding")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "compile":
            data = _read_json(args.input)
            result = compile_or_patch(data)
            output = (
                json.dumps(result.to_dict(), ensure_ascii=False, indent=2)
                if args.json
                else result.prompt
            )
            if args.out:
                Path(args.out).write_text(output, encoding="utf-8")
            else:
                print(output)
            if result.warnings and not args.json:
                print("\n".join(f"[warn] {item}" for item in result.warnings), file=sys.stderr)
            return 0 if result.ok else 1
        if args.command == "validate":
            text = _read_text(args.prompt_file)
            dialogue = None
            if args.dialogue_file:
                dialogue = _read_json(args.dialogue_file)
            validation = validate_h3_prompt(
                text,
                mode=args.mode,
                duration=args.duration,
                dialogue=dialogue,
                images=args.images,
                audios=args.audios,
                videos=args.videos,
                files=args.files,
            )
            if args.json:
                output = json.dumps(validation.to_dict(), ensure_ascii=False, indent=2)
            else:
                lines = [f"mode: {validation.mode or 'unknown'}"]
                lines.extend(f"[FAIL] {item}" for item in validation.issues)
                lines.extend(f"[WARN] {item}" for item in validation.warnings)
                lines.append(
                    "result: " + ("PASS" if validation.ok else f"{len(validation.issues)} issue(s)")
                )
                output = "\n".join(lines)
            print(output)
            return 0 if validation.ok else 1
        if args.command == "risks":
            text = _read_text(args.file)
            findings = scan_h3_risks(text)
            if args.json:
                print(json.dumps(findings, ensure_ascii=False, indent=2))
            elif not findings:
                print("no keyword risks found")
            else:
                for item in findings:
                    print(f"{item['line']:>4} [{item['level']}] {item['rule']}: {item['suggestion']}")
                    print(f"      > {item['excerpt']}")
            if args.strict and any(item["level"] == "A" for item in findings):
                return 1
            return 0
    except H3CompileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


__all__ = [
    "ALL_FIELDS",
    "AUDIO_RETENTION_MARKERS",
    "BLACKLIST_TERMS",
    "H3_MODE_ALIASES",
    "H3_MODE_CHOICES",
    "RISK_RULES",
    "SIX_SECTION_FIELDS",
    "TASK_TYPES",
    "THREE_SECTION_FIELDS",
    "THREE_SECTION_MODES",
    "VISUAL_RETENTION_MARKERS",
    "DialogueLine",
    "H3CompileError",
    "H3CompileResult",
    "H3PromptInput",
    "H3Validation",
    "ImageSlot",
    "NormalizedSlot",
    "coerce_input",
    "compile_h3_prompt",
    "compile_or_patch",
    "compiled_h3_prompt_needs_rebuild",
    "describe_internal_shot_plan",
    "detect_dialogue_language",
    "detect_prompt_mode",
    "ensure_official_body",
    "format_h3_timestamp",
    "h3_spoken_tag",
    "identity_block",
    "internal_shot_plan",
    "is_complete_ref2va",
    "is_messy_h3_prompt",
    "is_official_h3_prompt",
    "normalize_mode_name",
    "normalize_slots",
    "parse_sections",
    "patch_h3_prompt",
    "resolve_mode",
    "retention_analysis_block",
    "rewrite_spoken_tags",
    "sanitize_d_tag_contents",
    "sanitize_spoken_line",
    "scan_h3_risks",
    "strip_cjk_outside_spoken_tags",
    "strip_unofficial_beat_headings",
    "style_lead",
    "subject_definitions_block",
    "summary_block",
    "validate_h3_prompt",
]


if __name__ == "__main__":
    raise SystemExit(main())
