"""Long-video window planning + prompt splitting for tela's 17n+5 windows.

Independent implementation written from the documented tela engine facts
(FPS 24, legal frame counts ``17n+5``, default window/overlap relationship and
last-window-flush placement).  It intentionally does not copy any upstream
source code or wording.

Two layers live here:

* **Window plan** (:func:`plan_windows`, :class:`WindowPlan`) — pure geometry
  over frame indices: window clips, their overlap/continuation head, the
  *new content* range that the merged video keeps, and audio/silence hints for
  the delivery merge step (:func:`merge_keeps_plan`).
* **Prompt rewriting** (:func:`split_prompt_windows`,
  :func:`split_storyboard_windows`, :func:`contract_checks`,
  :func:`build_window_rewrite_template`) — splits a full H3 prompt (six-section
  or the local three-field pipeline format, or a custom section schema) into
  one complete prompt per window.  Every ``[Shot n]`` is assigned to exactly
  one window: the window whose *new content* range contains the shot's start
  time.  Windows 2+ open with a synthetic ``[Shot 0]`` continuation line.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

DEFAULT_FPS = 24.0
FRAME_QUANTUM = 17
FRAME_OFFSET = 5
MIN_VALID_FRAMES = FRAME_QUANTUM + FRAME_OFFSET  # 22
DEFAULT_OVERLAP_FRAMES = 39
WINDOW_PRESETS: tuple[int, ...] = (141, 243, 362, 481)
SEGMENT_SEPARATOR = "||"
SUMMARY_SECTION_MARKERS = ("本段僅呈現", "Shot", "鏡頭")


class PromptFormatError(ValueError):
    """Structured prompt-format problem (``code`` + ``details``)."""

    def __init__(self, code: str, message: str | None = None, **details: Any):
        self.code = code
        self.details = details
        super().__init__(message or code)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": dict(self.details)}


# ---------------------------------------------------------------------------
# Window geometry
# ---------------------------------------------------------------------------


def is_valid_frame_count(frames: Any) -> bool:
    """Return True when *frames* is a legal tela frame count (``17n+5``)."""

    return (
        isinstance(frames, int)
        and not isinstance(frames, bool)
        and frames >= MIN_VALID_FRAMES
        and (frames - FRAME_OFFSET) % FRAME_QUANTUM == 0
    )


def _require_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def _require_valid_frames(value: Any, name: str) -> int:
    if not is_valid_frame_count(value):
        raise ValueError(
            f"{name} must be a legal frame count 17n+5 (>= {MIN_VALID_FRAMES}), got {value!r}"
        )
    return int(value)


def _require_fps(fps: Any) -> float:
    value = float(fps)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"fps must be a positive finite number, got {fps!r}")
    return value


@dataclass(frozen=True)
class WindowPlan:
    """One generation window on the global output timeline.

    Frame ranges are half-open ``[start, end)`` in the *merged output* frame
    timeline.  ``effective_start_frame``/``effective_end_frame`` describe the
    **new content** this window contributes to the merged video: window 1
    contributes its whole span, later windows contribute everything after the
    previous window's end (the leading overlap is a continuation of the
    previous clip and is dropped at merge time).
    """

    index: int
    start_frame: int
    end_frame: int
    effective_start_frame: int
    effective_end_frame: int
    fps: float = DEFAULT_FPS
    overlap_frames: int = DEFAULT_OVERLAP_FRAMES

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def effective_frames(self) -> int:
        return self.effective_end_frame - self.effective_start_frame

    @property
    def start_sec(self) -> float:
        return self.start_frame / self.fps

    @property
    def end_sec(self) -> float:
        return self.end_frame / self.fps

    @property
    def duration_sec(self) -> float:
        return self.frames / self.fps

    @property
    def effective_start_sec(self) -> float:
        return self.effective_start_frame / self.fps

    @property
    def effective_end_sec(self) -> float:
        return self.effective_end_frame / self.fps

    @property
    def effective_duration_sec(self) -> float:
        return self.effective_frames / self.fps

    @property
    def effective_start_local_frame(self) -> int:
        return self.effective_start_frame - self.start_frame

    @property
    def effective_start_local_sec(self) -> float:
        return self.effective_start_local_frame / self.fps

    @property
    def continuation_head_frames(self) -> int:
        """Leading frames of this clip that replay the previous window's end."""

        return self.effective_start_local_frame

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "frames": self.frames,
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "duration_sec": round(self.duration_sec, 4),
            "effective_start_frame": self.effective_start_frame,
            "effective_end_frame": self.effective_end_frame,
            "effective_frames": self.effective_frames,
            "effective_start_sec": round(self.effective_start_sec, 4),
            "effective_end_sec": round(self.effective_end_sec, 4),
            "effective_duration_sec": round(self.effective_duration_sec, 4),
            "fps": self.fps,
            "overlap_frames": self.overlap_frames,
        }


def plan_windows(
    total_frames: int,
    window_frames: int,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    fps: float = DEFAULT_FPS,
) -> tuple[WindowPlan, ...]:
    """Plan generation windows for a merged output of *total_frames*.

    Rules (from REPORT.md P1-1/P1-2 facts):

    * ``window_frames`` and ``overlap`` are both legal ``17n+5`` counts;
    * the step is ``(window_frames - overlap)`` floored to a multiple of 17;
    * the last window is flushed to the end of the timeline (``total - window``)
      instead of starting at the next regular step;
    * when ``total_frames <= window_frames`` a single window covers
      ``[0, total_frames)``.

    The returned tuple is ordered by :attr:`WindowPlan.index` (1-based).
    """

    total = _require_int(total_frames, "total_frames", minimum=1)
    window = _require_valid_frames(window_frames, "window_frames")
    ov = _require_valid_frames(overlap, "overlap")
    if window <= ov:
        raise ValueError(f"window_frames ({window}) must be greater than overlap ({ov})")
    rate = _require_fps(fps)
    step = ((window - ov) // FRAME_QUANTUM) * FRAME_QUANTUM
    if step <= 0:
        raise ValueError("window step (window - overlap floored to 17) must be positive")

    if total <= window:
        spans: list[tuple[int, int]] = [(0, total)]
    else:
        starts = [0]
        while True:
            current = starts[-1]
            if current + window >= total:
                break
            next_start = current + step
            if next_start + window >= total:
                last_start = total - window
                if last_start > current:
                    starts.append(last_start)
                break
            starts.append(next_start)
            if len(starts) > 100_000:  # pragma: no cover - defensive guard
                raise ValueError("window plan did not converge")
        spans = [(start, start + window) for start in starts]

    plans: list[WindowPlan] = []
    previous_end = 0
    for idx, (start, end) in enumerate(spans, start=1):
        plans.append(
            WindowPlan(
                index=idx,
                start_frame=start,
                end_frame=end,
                effective_start_frame=previous_end if idx > 1 else 0,
                effective_end_frame=end,
                fps=rate,
                overlap_frames=ov,
            )
        )
        previous_end = end
    return tuple(plans)


# Friendly alias: callers sometimes refer to the plan builder by its noun.
window_plan = plan_windows


def _resolve_windows(
    windows: Any,
    total_frames: int | None = None,
    *,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    fps: float = DEFAULT_FPS,
) -> tuple[WindowPlan, ...]:
    """Normalise the flexible ``windows`` argument to a tuple of plans."""

    result: tuple[WindowPlan, ...]
    if isinstance(windows, WindowPlan):
        result = (windows,)
    elif isinstance(windows, int) and not isinstance(windows, bool):
        if total_frames is None:
            raise ValueError("total_frames is required when windows is a frame count")
        result = plan_windows(total_frames, windows, overlap, fps)
    elif isinstance(windows, Sequence) and not isinstance(windows, (str, bytes)):
        items = list(windows)
        if not items:
            raise ValueError("windows must not be empty")
        if all(isinstance(item, WindowPlan) for item in items):
            result = tuple(items)  # type: ignore[arg-type]
        elif all(isinstance(item, int) and not isinstance(item, bool) for item in items):
            if total_frames is None:
                raise ValueError("total_frames is required when windows is a frame count sequence")
            first = int(items[0])
            if any(int(item) != first for item in items):
                raise ValueError(
                    "window frame count sequence must be uniform; pass WindowPlan objects for mixed plans"
                )
            result = plan_windows(total_frames, first, overlap, fps)
        else:
            raise TypeError("windows must be a frame count, WindowPlan or sequence of WindowPlan")
    else:
        raise TypeError("windows must be a frame count, WindowPlan or sequence of WindowPlan")
    _validate_plan_sequence(result, total_frames)
    return result


def _validate_plan_sequence(
    windows: Sequence[WindowPlan], total_frames: int | None = None
) -> None:
    if not windows:
        raise ValueError("windows must not be empty")
    previous_end = 0
    for expected_index, window in enumerate(windows, start=1):
        if not isinstance(window, WindowPlan):
            raise TypeError("windows must contain WindowPlan objects")
        if window.index != expected_index:
            raise ValueError(
                f"window index mismatch: expected {expected_index}, got {window.index}"
            )
        if window.frames <= 0:
            raise ValueError(f"window {window.index} has no frames")
        if window.effective_frames <= 0:
            raise ValueError(f"window {window.index} has empty effective range")
        if window.start_frame >= window.end_frame:
            raise ValueError(f"window {window.index} has invalid start/end")
        if window.effective_start_frame != previous_end:
            raise ValueError(
                f"window {window.index} effective range is not contiguous with the previous window"
            )
        if window.effective_end_frame != window.end_frame:
            raise ValueError(f"window {window.index} effective range must end at window end")
        previous_end = window.end_frame
    if total_frames is not None and windows[-1].end_frame != total_frames:
        raise ValueError(
            f"window plan ends at frame {windows[-1].end_frame}, expected total_frames={total_frames}"
        )


# ---------------------------------------------------------------------------
# Prompt sections
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SectionSpec:
    """One prompt section accepted by the splitter's schema."""

    name: str
    aliases: tuple[str, ...] = ()
    required: bool = True

    def labels(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


@dataclass(frozen=True)
class PromptSchema:
    """Ordered section schema for a prompt dialect."""

    name: str
    sections: tuple[SectionSpec, ...]
    shot_section: str
    summary_section: str | None = None

    @property
    def section_names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.sections)

    @property
    def required_names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.sections if spec.required)


H3_SECTION_SPECS: tuple[SectionSpec, ...] = (
    SectionSpec("subject_definitions"),
    SectionSpec("summary"),
    SectionSpec("retention_analysis"),
    SectionSpec("detailed_description"),
    SectionSpec("overall_soundscape"),
    SectionSpec("non_diegetic_music"),
)
H3_SCHEMA = PromptSchema(
    name="h3_six_section",
    sections=H3_SECTION_SPECS,
    shot_section="detailed_description",
    summary_section="summary",
)

PIPELINE_SECTION_SPECS: tuple[SectionSpec, ...] = (
    SectionSpec("integrated_multimodal_description"),
    SectionSpec("overall_soundscape"),
    SectionSpec("non_diegetic_music"),
)
PIPELINE_SCHEMA = PromptSchema(
    name="pipeline_three_field",
    sections=PIPELINE_SECTION_SPECS,
    shot_section="integrated_multimodal_description",
    summary_section=None,
)

_KNOWN_SCHEMAS: dict[str, PromptSchema] = {
    "h3": H3_SCHEMA,
    "h3_six_section": H3_SCHEMA,
    "six_section": H3_SCHEMA,
    "pipeline": PIPELINE_SCHEMA,
    "pipeline_three_field": PIPELINE_SCHEMA,
    "three_field": PIPELINE_SCHEMA,
}


def _normalize_label(label: str) -> str:
    return re.sub(r"[\s\-]+", "_", label.strip().casefold()).strip("_")


def _schema_from_specs(section_specs: Sequence[SectionSpec]) -> PromptSchema:
    specs = tuple(section_specs)
    if not specs:
        raise ValueError("section_specs must not be empty")
    names = [spec.name for spec in specs]
    shot_section = ""
    for candidate in (
        "detailed_description",
        "integrated_multimodal_description",
        "shots",
        "shot",
        "description",
    ):
        if candidate in names:
            shot_section = candidate
            break
    if not shot_section:
        for spec in specs:
            if "detail" in spec.name or "shot" in spec.name or "description" in spec.name:
                shot_section = spec.name
                break
    if not shot_section:
        shot_section = names[-1]
    summary_section = "summary" if "summary" in names else None
    return PromptSchema(
        name="custom",
        sections=specs,
        shot_section=shot_section,
        summary_section=summary_section,
    )


def _schema_alias_map(schema: PromptSchema) -> dict[str, str]:
    alias_map: dict[str, str] = {}
    for spec in schema.sections:
        for label in spec.labels():
            alias_map[_normalize_label(label)] = spec.name
        alias_map[_normalize_label(spec.name)] = spec.name
    return alias_map


_HEADING_COLON_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*(?P<label>[A-Za-z][A-Za-z0-9_ \-]{0,48}?)\s*(?:\*\*)?\s*[:：]\s*(?P<rest>.*)$"
)
_BARE_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_ \-]{0,48}$")


def _strip_markdown(line: str) -> str:
    text = line.strip()
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = text.strip().strip("*").strip()
    return text


def _match_heading(line: str, alias_map: Mapping[str, str]) -> tuple[str, str, str] | None:
    """Return ``(canonical_name, original_label, inline_rest)`` for a heading."""

    match = _HEADING_COLON_RE.match(line)
    if match:
        raw_label = match.group("label").strip()
        normalized = _normalize_label(raw_label)
        if normalized in alias_map:
            return alias_map[normalized], raw_label, match.group("rest").strip()
    bare = _strip_markdown(line)
    if bare and _BARE_LABEL_RE.match(bare):
        normalized = _normalize_label(bare)
        if normalized in alias_map:
            return alias_map[normalized], bare, ""
    return None


def _detect_known_schema(prompt_text: str) -> PromptSchema | None:
    if not prompt_text or not prompt_text.strip():
        return None
    h3_map = _schema_alias_map(H3_SCHEMA)
    pipe_map = _schema_alias_map(PIPELINE_SCHEMA)
    h3_names: set[str] = set()
    pipe_names: set[str] = set()
    for line in prompt_text.splitlines():
        h3_match = _match_heading(line, h3_map)
        if h3_match:
            h3_names.add(h3_match[0])
        pipe_match = _match_heading(line, pipe_map)
        if pipe_match:
            pipe_names.add(pipe_match[0])
    h3_only = {"subject_definitions", "retention_analysis", "detailed_description"}
    if h3_names & h3_only:
        return H3_SCHEMA
    if "integrated_multimodal_description" in pipe_names:
        return PIPELINE_SCHEMA
    if h3_names:
        return H3_SCHEMA
    if pipe_names:
        return PIPELINE_SCHEMA
    return None


def _resolve_schema(
    schema: PromptSchema | str | None,
    prompt_text: str,
    section_specs: Sequence[SectionSpec] | None,
) -> PromptSchema:
    if section_specs is not None:
        return _schema_from_specs(section_specs)
    if isinstance(schema, PromptSchema):
        return schema
    if isinstance(schema, str):
        key = _normalize_label(schema)
        if key not in _KNOWN_SCHEMAS:
            raise ValueError(
                f"unknown schema {schema!r}; expected one of {sorted(_KNOWN_SCHEMAS)}"
            )
        return _KNOWN_SCHEMAS[key]
    detected = _detect_known_schema(prompt_text)
    if detected is None:
        raise PromptFormatError(
            "unrecognized_prompt_format",
            "no known prompt section headings found; pass schema/section_specs explicitly",
        )
    return detected


@dataclass(frozen=True)
class PromptSection:
    name: str
    label: str
    body: str


@dataclass(frozen=True)
class ParsedPrompt:
    schema: PromptSchema
    sections: tuple[PromptSection, ...]
    preamble: str = ""

    def section(self, name: str) -> PromptSection | None:
        for item in self.sections:
            if item.name == name:
                return item
        return None

    def body(self, name: str) -> str:
        item = self.section(name)
        return item.body if item is not None else ""


def parse_prompt_sections(
    prompt_text: str,
    schema: PromptSchema | str | None = None,
    *,
    section_specs: Sequence[SectionSpec] | None = None,
) -> ParsedPrompt:
    """Parse a prompt into ordered sections for *schema* (auto-detected)."""

    if not isinstance(prompt_text, str) or not prompt_text.strip():
        raise PromptFormatError("empty_prompt", "prompt is empty")
    resolved = _resolve_schema(schema, prompt_text, section_specs)
    alias_map = _schema_alias_map(resolved)
    sections: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    preamble_lines: list[str] = []
    current: dict[str, Any] | None = None
    for raw_line in prompt_text.splitlines():
        heading = _match_heading(raw_line, alias_map)
        if heading is not None:
            canonical, label, rest = heading
            if canonical in seen:
                raise PromptFormatError(
                    "duplicate_section",
                    f"section {canonical!r} appears more than once",
                    section=canonical,
                    first_line=seen[canonical],
                )
            seen[canonical] = len(sections) + 1
            current = {"name": canonical, "label": label, "lines": [rest] if rest else []}
            sections.append(current)
            continue
        if current is None:
            preamble_lines.append(raw_line)
        else:
            current["lines"].append(raw_line)
    if not sections:
        raise PromptFormatError(
            "no_sections",
            f"no sections matched schema {resolved.name}",
        )
    parsed_sections = tuple(
        PromptSection(
            name=str(item["name"]),
            label=str(item["label"]),
            body="\n".join(item["lines"]).strip(),
        )
        for item in sections
    )
    return ParsedPrompt(
        schema=resolved,
        sections=parsed_sections,
        preamble="\n".join(preamble_lines).strip(),
    )


def section_problems(parsed: ParsedPrompt) -> list[str]:
    """Completeness problems for required sections (empty list = complete)."""

    problems: list[str] = []
    present = {section.name for section in parsed.sections}
    for spec in parsed.schema.sections:
        if spec.required and spec.name not in present:
            problems.append(f"missing required section: {spec.name}")
    for section in parsed.sections:
        spec = next((s for s in parsed.schema.sections if s.name == section.name), None)
        if spec is not None and spec.required and not section.body.strip():
            problems.append(f"required section is empty: {section.name}")
    return problems


# ---------------------------------------------------------------------------
# Shot parsing
# ---------------------------------------------------------------------------

SHOT_HEADER_RE = re.compile(r"\[Shot\s+(\d+)\]", re.IGNORECASE)
SHOT_RANGE_RE = re.compile(
    r"^\s*[:：\-–—]*\s*"
    r"(?P<start>\d+(?:\.\d+)?)\s*(?:秒|sec(?:onds?)?|s(?![A-Za-z]))?\s*"
    r"(?:[-–—~至]|to)\s*"
    r"(?P<end>\d+(?:\.\d+)?)\s*(?:秒|sec(?:onds?)?|s(?![A-Za-z]))?"
)
SHOT_CLOCK_RE = re.compile(
    r"^\s*[:：\-–—]*\s*(?:at\s+)?(?P<minute>\d{1,2}):(?P<second>\d{2})(?:\.(?P<frac>\d+))?",
    re.IGNORECASE,
)
DEFAULT_DIALOGUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<d>(.*?)</d>", re.IGNORECASE | re.DOTALL),
    re.compile(r"「([^」]{1,300})」"),
    re.compile(r"“([^”]{1,300})”"),
    re.compile(r'says\s+"([^"]{1,300})"', re.IGNORECASE),
)
_WS_RE = re.compile(r"\s+")


def _coerce_patterns(
    patterns: Sequence[re.Pattern[str] | str] | None,
    defaults: tuple[re.Pattern[str], ...],
) -> tuple[re.Pattern[str], ...]:
    if patterns is None:
        return defaults
    compiled: list[re.Pattern[str]] = []
    for item in patterns:
        compiled.append(item if isinstance(item, re.Pattern) else re.compile(item))
    return tuple(compiled)


def _clean_dialogue(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def extract_dialogue_lines(
    text: str,
    patterns: Sequence[re.Pattern[str]] | None = None,
) -> tuple[str, ...]:
    """Extract normalised dialogue strings from *text* (may return duplicates)."""

    compiled = tuple(patterns) if patterns is not None else DEFAULT_DIALOGUE_PATTERNS
    found: list[str] = []
    for pattern in compiled:
        for match in pattern.finditer(text):
            value = _clean_dialogue(match.group(1) if match.groups() else match.group(0))
            if value:
                found.append(value)
    return tuple(found)


@dataclass(frozen=True)
class ShotSpec:
    """One ``[Shot n]`` with resolved global timing and cleaned body."""

    index: int
    order: int
    start_sec: float
    end_sec: float
    start_frame: int
    end_frame: int
    body: str
    dialogues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "order": self.order,
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "body": self.body,
            "dialogues": list(self.dialogues),
        }


@dataclass
class _RawShot:
    index: int
    order: int
    start: float | None
    end: float | None
    body: str


def _split_shot_blocks(
    text: str, header_re: re.Pattern[str]
) -> tuple[str, list[tuple[int, str]]]:
    """Return ``(intro_text, [(shot_index, raw_block), ...])``."""

    matches = list(header_re.finditer(text))
    if not matches:
        return text.strip(), []
    intro = text[: matches[0].start()].strip()
    blocks: list[tuple[int, str]] = []
    for pos, match in enumerate(matches):
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(text)
        blocks.append((int(match.group(1)), text[match.end() : end].strip()))
    return intro, blocks


def _parse_shot_time(body: str) -> tuple[float | None, float | None, str]:
    range_match = SHOT_RANGE_RE.match(body)
    if range_match:
        start = float(range_match.group("start"))
        end = float(range_match.group("end"))
        rest = body[range_match.end() :].lstrip(" \t:：-–—\n").strip()
        return start, end, rest
    clock_match = SHOT_CLOCK_RE.match(body)
    if clock_match:
        minutes = int(clock_match.group("minute"))
        seconds = int(clock_match.group("second"))
        frac = clock_match.group("frac") or ""
        start = minutes * 60 + seconds + (float(f"0.{frac}") if frac else 0.0)
        rest = body[clock_match.end() :].lstrip(" \t:：-–—\n").strip()
        return start, None, rest
    return None, None, body.strip()


def parse_shots(
    shot_section_body: str,
    total_frames: int,
    fps: float = DEFAULT_FPS,
    *,
    header_re: re.Pattern[str] | str | None = None,
    dialogue_patterns: Sequence[re.Pattern[str] | str] | None = None,
) -> tuple[str, tuple[ShotSpec, ...]]:
    """Parse ``[Shot n]`` blocks and resolve their global timing.

    Supported time spellings at the start of a shot block:

    * range: ``3.00–4.50 秒`` / ``0-4s`` / ``3.0 to 4.5 seconds`` (start + end);
    * clock: ``At 00:04.200`` or ``00:04.200`` (start only; end derives from the
      next shot's start, or the timeline end);
    * no time at all: shots are spread evenly across the timeline in document
      order (``i * total_sec / n`` .. ``(i+1) * total_sec / n``).

    Returns ``(intro_text, shots)``.  ``[Shot 0]`` is reserved for the
    continuation marker and rejected in source prompts.
    """

    total = _require_int(total_frames, "total_frames", minimum=1)
    rate = _require_fps(fps)
    total_sec = total / rate
    compiled_header = (
        header_re if isinstance(header_re, re.Pattern) else re.compile(header_re or SHOT_HEADER_RE.pattern, re.IGNORECASE)
    )
    compiled_dialogue = _coerce_patterns(dialogue_patterns, DEFAULT_DIALOGUE_PATTERNS)
    intro, blocks = _split_shot_blocks(shot_section_body, compiled_header)
    if not blocks:
        return intro, ()

    seen: set[int] = set()
    raw_shots: list[_RawShot] = []
    for order, (index, raw_body) in enumerate(blocks):
        if index == 0:
            raise PromptFormatError(
                "reserved_shot_zero",
                "[Shot 0] is reserved for the continuation marker of window 2+",
            )
        if index in seen:
            raise PromptFormatError(
                "duplicate_shot",
                f"duplicate shot index [Shot {index}]",
                shot=index,
            )
        seen.add(index)
        start, end, body = _parse_shot_time(raw_body)
        raw_shots.append(_RawShot(index=index, order=order, start=start, end=end, body=body))

    count = len(raw_shots)
    even_slot = total_sec / count if count else total_sec
    for order, shot in enumerate(raw_shots):
        if shot.start is None:
            shot.start = order * even_slot
            if shot.end is None:
                shot.end = (order + 1) * even_slot
    eps = 1e-6
    for order, shot in enumerate(raw_shots):
        assert shot.start is not None
        if shot.start < -eps or shot.start > total_sec + eps:
            raise PromptFormatError(
                "shot_start_out_of_range",
                f"[Shot {shot.index}] starts at {shot.start:.3f}s outside timeline 0-{total_sec:.3f}s",
                shot=shot.index,
                start_sec=shot.start,
                total_sec=total_sec,
            )
        shot.start = max(0.0, min(shot.start, total_sec))
        if shot.end is not None:
            if shot.end < shot.start - eps:
                raise PromptFormatError(
                    "invalid_shot_range",
                    f"[Shot {shot.index}] ends before it starts",
                    shot=shot.index,
                )
            if shot.end > total_sec + 0.01:
                raise PromptFormatError(
                    "shot_end_out_of_range",
                    f"[Shot {shot.index}] ends at {shot.end:.3f}s beyond timeline {total_sec:.3f}s",
                    shot=shot.index,
                )
            if abs(shot.end - shot.start) <= eps:
                raise PromptFormatError(
                    "invalid_shot_range",
                    f"[Shot {shot.index}] has zero duration",
                    shot=shot.index,
                )
        if shot.end is None:
            derived: float | None = None
            for later in raw_shots[order + 1 :]:
                if later.start is not None and later.start > shot.start + eps:
                    derived = later.start
                    break
            if derived is None:
                derived = min(total_sec, shot.start + even_slot)
            if derived <= shot.start + eps:
                derived = min(total_sec, shot.start + max(1.0 / rate, even_slot))
            shot.end = max(shot.start, min(derived, total_sec))
            if shot.end <= shot.start + eps:
                shot.end = min(total_sec, shot.start + 1.0 / rate)
        shot.end = max(shot.start, min(shot.end, total_sec))

    shots: list[ShotSpec] = []
    for shot in raw_shots:
        assert shot.start is not None and shot.end is not None
        start_frame = min(total - 1, max(0, round(shot.start * rate)))
        end_frame = min(total, max(start_frame + 1, round(shot.end * rate)))
        dialogues = extract_dialogue_lines(shot.body, compiled_dialogue)
        shots.append(
            ShotSpec(
                index=shot.index,
                order=shot.order,
                start_sec=shot.start,
                end_sec=shot.end,
                start_frame=start_frame,
                end_frame=end_frame,
                body=shot.body,
                dialogues=dialogues,
            )
        )
    return intro, tuple(shots)


def shots_from_parsed(
    parsed: ParsedPrompt,
    total_frames: int,
    fps: float = DEFAULT_FPS,
    *,
    shot_header_re: re.Pattern[str] | str | None = None,
    dialogue_patterns: Sequence[re.Pattern[str] | str] | None = None,
) -> tuple[str, tuple[ShotSpec, ...]]:
    body = parsed.body(parsed.schema.shot_section)
    return parse_shots(
        body,
        total_frames,
        fps,
        header_re=shot_header_re,
        dialogue_patterns=dialogue_patterns,
    )


# ---------------------------------------------------------------------------
# Prompt splitting
# ---------------------------------------------------------------------------


def continuation_line(
    duration_sec: float, *, phase: int = 1, style: str = "zh"
) -> str:
    """Return our fixed opening line for windows 2+ (equivalent to upstream)."""

    if style == "en":
        return (
            f"[Shot 0] 0.00–{duration_sec:.2f} sec: carry straight on from the last frame "
            "of the previous segment as the same shot; add no new action and nobody speaks here."
        )
    del phase
    return (
        f"[Shot 0] 0.00–{duration_sec:.2f} 秒：承接上一段結尾的同一鏡頭直接延續，"
        "開頭不新增動作，也沒有人說話。"
    )


def no_new_shot_line(*, first_segment: bool) -> str:
    if first_segment:
        return "本段沒有可呈現的新鏡頭；請維持目前畫面，不要新增動作或台詞。"
    return "本段沒有新鏡頭；整段維持當前鏡頭與畫面，不要切換鏡頭，也不要新增動作或台詞。"


def _segment_text(parsed: ParsedPrompt, bodies: Mapping[str, str]) -> str:
    chunks: list[str] = []
    for spec in parsed.schema.sections:
        section = parsed.section(spec.name)
        label = section.label if section is not None else spec.name
        body = bodies.get(spec.name, "")
        if "\n" in body:
            chunks.append(f"{label}:\n{body}")
        else:
            chunks.append(f"{label}: {body}")
    return "\n\n".join(chunks).strip() + "\n"


def _summary_annotation(
    window: WindowPlan,
    windows_total: int,
    shots: Sequence[ShotSpec],
) -> str:
    if shots:
        shot_list = "、".join(f"Shot {shot.index}" for shot in shots)
        return (
            f"本段僅呈現鏡頭 {shot_list}（窗口 {window.index}/{windows_total}，"
            f"成片全域 {window.effective_start_sec:.2f}–{window.effective_end_sec:.2f} 秒）。"
        )
    if window.index == 1:
        return f"本段沒有新鏡頭（窗口 1/{windows_total}）。"
    return f"本段沒有新鏡頭，只延續上一段畫面（窗口 {window.index}/{windows_total}）。"


def _format_shot_block(shot: ShotSpec, window: WindowPlan) -> str:
    duration = window.duration_sec
    local_start = max(0.0, (shot.start_frame - window.start_frame) / window.fps)
    local_end = (shot.end_frame - window.start_frame) / window.fps
    local_start = min(local_start, duration)
    local_end = min(max(local_end, local_start), duration)
    if local_end <= local_start:
        local_end = duration
    header = f"[Shot {shot.index}] {local_start:.2f}–{local_end:.2f} 秒"
    if shot.body:
        return f"{header}\n{shot.body}"
    return header


def split_prompt_windows(
    prompt_text: str,
    total_frames: int,
    windows: int | WindowPlan | Sequence[WindowPlan],
    fps: float = DEFAULT_FPS,
    *,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    schema: PromptSchema | str | None = None,
    section_specs: Sequence[SectionSpec] | None = None,
    shot_header_re: re.Pattern[str] | str | None = None,
    dialogue_patterns: Sequence[re.Pattern[str] | str] | None = None,
    continuation_style: str = "zh",
) -> list[str]:
    """Split *prompt_text* into one complete prompt per generation window.

    * every ``[Shot n]`` is placed in the window whose effective (new content)
      range contains its **start** time; shots starting inside the overlap
      belong to the earlier window and are not replayed;
    * each returned segment is a complete prompt in the same schema/order;
    * shot time ranges are rewritten to **window-local seconds** starting at
      ``0.00`` and never exceeding the window duration;
    * windows 2+ open the shot section with :func:`continuation_line`;
    * windows with no new shot get :func:`no_new_shot_line`;
    * when the schema has a ``summary`` section, it is annotated with the
      shots assigned to this window (original summary text is preserved after
      the annotation);
    * static sections (characters, retention, sound, music) are copied as-is.
    """

    total = _require_int(total_frames, "total_frames", minimum=1)
    plans = _resolve_windows(windows, total, overlap=overlap, fps=fps)
    parsed = parse_prompt_sections(prompt_text, schema, section_specs=section_specs)
    problems = section_problems(parsed)
    if problems:
        raise PromptFormatError(
            "incomplete_prompt", "; ".join(problems), problems=problems
        )
    intro, shots = shots_from_parsed(
        parsed,
        total,
        fps,
        shot_header_re=shot_header_re,
        dialogue_patterns=dialogue_patterns,
    )
    if not shots:
        raise PromptFormatError(
            "no_shots",
            f"no [Shot n] blocks found in section {parsed.schema.shot_section!r}",
        )

    assigned: list[list[ShotSpec]] = [[] for _ in plans]
    for shot in shots:
        target: int | None = None
        for idx, plan in enumerate(plans):
            if plan.effective_start_frame <= shot.start_frame < plan.effective_end_frame:
                target = idx
                break
        if target is None:  # pragma: no cover - plan coverage validated
            raise PromptFormatError(
                "shot_not_in_plan",
                f"[Shot {shot.index}] start frame {shot.start_frame} is outside every window's effective range",
                shot=shot.index,
            )
        assigned[target].append(shot)

    static_bodies: dict[str, str] = {}
    for section in parsed.sections:
        if section.name in (parsed.schema.shot_section, parsed.schema.summary_section):
            continue
        static_bodies[section.name] = section.body

    segments: list[str] = []
    windows_total = len(plans)
    for idx, plan in enumerate(plans):
        window_shots = sorted(assigned[idx], key=lambda item: (item.start_sec, item.order))
        bodies = dict(static_bodies)
        summary_name = parsed.schema.summary_section
        if summary_name:
            original_summary = parsed.body(summary_name).strip()
            annotation = _summary_annotation(plan, windows_total, window_shots)
            bodies[summary_name] = (
                f"{annotation}\n{original_summary}" if original_summary else annotation
            )
        shot_lines: list[str] = []
        if idx == 0:
            if intro:
                shot_lines.append(intro)
            if not window_shots:
                shot_lines.append(no_new_shot_line(first_segment=True))
        else:
            shot_lines.append(
                continuation_line(plan.duration_sec, phase=plan.index, style=continuation_style)
            )
            if not window_shots:
                shot_lines.append(no_new_shot_line(first_segment=False))
        for shot in window_shots:
            shot_lines.append(_format_shot_block(shot, plan))
        bodies[parsed.schema.shot_section] = "\n".join(shot_lines).strip()
        segments.append(_segment_text(parsed, bodies))
    return segments


def join_prompt_segments(segments: Sequence[str]) -> str:
    """Join window prompts with the conventional ``||`` separator line."""

    return f"\n{SEGMENT_SEPARATOR}\n".join(segment.strip() for segment in segments) + "\n"


def split_prompt_segments(text: str) -> list[str]:
    """Split an external LLM answer that uses ``||`` into segments."""

    stripped = (text or "").strip()
    if not stripped:
        return []
    return [part.strip() for part in re.split(r"^\s*\|\|\s*$|\s*\|\|\s*", stripped, flags=re.MULTILINE)]


def validate_segments_count(
    segments: str | Sequence[str],
    windows: int | WindowPlan | Sequence[WindowPlan],
) -> list[str]:
    """Validate that the number of prompt segments equals the window count."""

    parts = split_prompt_segments(segments) if isinstance(segments, str) else list(segments)
    expected = windows if isinstance(windows, int) and not isinstance(windows, bool) else len(windows)
    problems: list[str] = []
    if len(parts) != expected:
        problems.append(f"segment count {len(parts)} != window count {expected}")
    for idx, part in enumerate(parts, start=1):
        if not isinstance(part, str) or not part.strip():
            problems.append(f"segment {idx} is empty")
    return problems


# ---------------------------------------------------------------------------
# Storyboard input adapter
# ---------------------------------------------------------------------------


def _beat_get(beat: Any, key: str, default: Any = None) -> Any:
    if isinstance(beat, Mapping):
        return beat.get(key, default)
    return getattr(beat, key, default)


@dataclass(frozen=True)
class StoryboardBeat:
    order: int
    start_frame: int
    end_frame: int
    action: str = ""
    dialogue: str = ""
    speaker: str | None = None
    translation: str = ""
    characters: tuple[str, ...] = ()


def _coerce_beat(beat: Any, fallback_order: int) -> StoryboardBeat:
    start = int(_beat_get(beat, "start_frame", 0) or 0)
    end = int(_beat_get(beat, "end_frame", start) or start)
    order = int(_beat_get(beat, "order", fallback_order) or fallback_order)
    action = str(_beat_get(beat, "action_camera_zh", None) or _beat_get(beat, "action", "") or "").strip()
    dialogue = str(_beat_get(beat, "dialogue_en", None) or _beat_get(beat, "dialogue", "") or "").strip()
    speaker_raw = _beat_get(beat, "speaker", None)
    speaker = str(speaker_raw).strip() if speaker_raw else None
    translation = str(_beat_get(beat, "translation_zh", None) or _beat_get(beat, "translation", "") or "").strip()
    raw_chars = _beat_get(beat, "characters", ()) or ()
    characters = tuple(str(item).strip() for item in raw_chars if str(item).strip())
    if end <= start:
        raise ValueError(f"beat {order} has end_frame <= start_frame ({start}..{end})")
    return StoryboardBeat(
        order=order,
        start_frame=start,
        end_frame=end,
        action=action,
        dialogue=dialogue,
        speaker=speaker,
        translation=translation,
        characters=characters,
    )


def storyboard_prompt(
    beats: Sequence[Any],
    total_frames: int,
    *,
    fps: float = DEFAULT_FPS,
    subject_definitions: str | None = None,
    summary: str | None = None,
    retention_analysis: str | None = None,
    overall_soundscape: str | None = None,
    non_diegetic_music: str | None = None,
) -> str:
    """Render pipeline beats into a complete six-section H3 prompt.

    The output is deterministic and uses only the beat data (action, speaker,
    English dialogue, Traditional Chinese translation, characters), so
    :func:`split_storyboard_windows` can share the same contract as
    :func:`split_prompt_windows`.
    """

    total = _require_int(total_frames, "total_frames", minimum=1)
    rate = _require_fps(fps)
    items = sorted(
        (_coerce_beat(beat, idx + 1) for idx, beat in enumerate(beats)),
        key=lambda item: (item.start_frame, item.order),
    )
    if not items:
        raise ValueError("beats must not be empty")
    characters: list[str] = []
    for item in items:
        for char in item.characters:
            if char not in characters:
                characters.append(char)
    shot_lines: list[str] = []
    for item in items:
        start_sec = item.start_frame / rate
        end_sec = min(total / rate, item.end_frame / rate)
        line = f"[Shot {item.order}] {start_sec:.2f}–{end_sec:.2f} 秒"
        body_parts: list[str] = []
        if item.action:
            body_parts.append(item.action)
        if item.dialogue:
            who = item.speaker or (item.characters[0] if item.characters else "角色")
            body_parts.append(f"<d>{who}: {item.dialogue}</d>")
        if item.translation:
            body_parts.append(f"（繁中釋義：{item.translation}）")
        if item.characters:
            body_parts.append("在場角色：" + "、".join(item.characters) + "。")
        if body_parts:
            line += "\n" + "\n".join(body_parts)
        shot_lines.append(line)
    sections = {
        "subject_definitions": subject_definitions
        or ("角色定義：" + "、".join(characters) + "。" if characters else "角色定義：沿用分鏡設定。"),
        "summary": summary or f"分鏡共 {len(items)} 個節拍，依時間順序演出。",
        "retention_analysis": retention_analysis or "每個節拍只在其開始時間所屬的片段演出一次，不重播。",
        "detailed_description": "\n".join(shot_lines),
        "overall_soundscape": overall_soundscape or "自然環境音與角色動作聲，與畫面同步。",
        "non_diegetic_music": non_diegetic_music or "依音訊政策決定是否加入配樂。",
    }
    return "\n\n".join(f"{name}:\n{sections[name]}" for name in H3_SCHEMA.section_names).strip() + "\n"


def split_storyboard_windows(
    beats: Sequence[Any],
    windows: int | WindowPlan | Sequence[WindowPlan],
    *,
    total_frames: int | None = None,
    fps: float = DEFAULT_FPS,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    **prompt_kwargs: Any,
) -> list[str]:
    """Split pipeline beats/shots directly into per-window H3 prompts.

    ``total_frames`` defaults to the largest ``end_frame`` across *beats*.
    Extra keyword arguments are forwarded to :func:`storyboard_prompt`
    (``subject_definitions``, ``summary``, ``retention_analysis``,
    ``overall_soundscape``, ``non_diegetic_music``).
    """

    items = [_coerce_beat(beat, idx + 1) for idx, beat in enumerate(beats)]
    if not items:
        raise ValueError("beats must not be empty")
    total = total_frames if total_frames is not None else max(item.end_frame for item in items)
    prompt = storyboard_prompt(items, total, fps=fps, **prompt_kwargs)
    return split_prompt_windows(
        prompt,
        total,
        windows,
        fps,
        overlap=overlap,
        schema=H3_SCHEMA,
    )


# ---------------------------------------------------------------------------
# Contract checks
# ---------------------------------------------------------------------------


@dataclass
class ContractReport:
    ok: bool
    problems: list[str] = field(default_factory=list)
    segment_count: int = 0
    window_count: int = 0
    shot_segments: dict[int, list[int]] = field(default_factory=dict)
    dialogue_segments: dict[str, list[int]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "problems": list(self.problems),
            "segment_count": self.segment_count,
            "window_count": self.window_count,
            "shot_segments": {str(k): v for k, v in self.shot_segments.items()},
            "dialogue_segments": self.dialogue_segments,
        }


def _parse_local_shot_blocks(
    body: str,
    *,
    header_re: re.Pattern[str] | str | None = None,
    dialogue_patterns: Sequence[re.Pattern[str] | str] | None = None,
) -> list[dict[str, Any]]:
    compiled_header = (
        header_re
        if isinstance(header_re, re.Pattern)
        else re.compile(header_re or SHOT_HEADER_RE.pattern, re.IGNORECASE)
    )
    compiled_dialogue = _coerce_patterns(dialogue_patterns, DEFAULT_DIALOGUE_PATTERNS)
    _intro, blocks = _split_shot_blocks(body, compiled_header)
    entries: list[dict[str, Any]] = []
    for index, raw_body in blocks:
        start, end, rest = _parse_shot_time(raw_body)
        entries.append(
            {
                "index": index,
                "start": start,
                "end": end,
                "body": rest,
                "dialogues": extract_dialogue_lines(raw_body, compiled_dialogue),
            }
        )
    return entries


def contract_checks(
    prompt_segments: str | Sequence[str],
    windows: int | WindowPlan | Sequence[WindowPlan],
    *,
    fps: float = DEFAULT_FPS,
    schema: PromptSchema | str | None = None,
    section_specs: Sequence[SectionSpec] | None = None,
    source_prompt: str | None = None,
    total_frames: int | None = None,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    shot_header_re: re.Pattern[str] | str | None = None,
    dialogue_patterns: Sequence[re.Pattern[str] | str] | None = None,
    continuation_style: str = "zh",
) -> ContractReport:
    """Validate split window prompts against the windowing contract.

    Checks: segment count == window count; every segment parses with a
    complete schema; each ``[Shot n]`` (n >= 1) appears in exactly one segment;
    windows 2+ start their shot section with ``[Shot 0]`` and window 1 has
    none; local shot times are ascending and inside the window duration;
    dialogues appear exactly once across all segments; summaries mention
    shots; and, when *source_prompt* is supplied, no source shot is missing or
    extra and each shot sits in the window that owns its start time.
    """

    plans = _resolve_windows(windows, total_frames, overlap=overlap, fps=fps)
    parts = split_prompt_segments(prompt_segments) if isinstance(prompt_segments, str) else list(prompt_segments)
    report = ContractReport(
        ok=True,
        segment_count=len(parts),
        window_count=len(plans),
    )
    problems = report.problems
    if len(parts) != len(plans):
        problems.append(f"segment count {len(parts)} != window count {len(plans)}")

    resolved_schema: PromptSchema | None = None
    segment_shots: list[dict[int, tuple[float, float]]] = []
    all_dialogues: dict[str, list[int]] = {}
    for seg_idx, segment in enumerate(parts, start=1):
        if not isinstance(segment, str) or not segment.strip():
            problems.append(f"segment {seg_idx}: empty segment")
            segment_shots.append({})
            continue
        try:
            parsed = parse_prompt_sections(segment, schema, section_specs=section_specs)
        except PromptFormatError as exc:
            problems.append(f"segment {seg_idx}: {exc.code}: {exc}")
            segment_shots.append({})
            continue
        if resolved_schema is None:
            resolved_schema = parsed.schema
        elif parsed.schema.name != resolved_schema.name:
            problems.append(
                f"segment {seg_idx}: schema mismatch ({parsed.schema.name} != {resolved_schema.name})"
            )
        for issue in section_problems(parsed):
            problems.append(f"segment {seg_idx}: {issue}")
        summary_name = parsed.schema.summary_section
        if summary_name:
            summary_body = parsed.body(summary_name)
            if summary_body and not any(marker in summary_body for marker in SUMMARY_SECTION_MARKERS):
                problems.append(f"segment {seg_idx}: summary does not mention Shot/鏡頭")
        window = plans[seg_idx - 1] if seg_idx <= len(plans) else None
        body = parsed.body(parsed.schema.shot_section)
        entries = _parse_local_shot_blocks(
            body,
            header_re=shot_header_re,
            dialogue_patterns=dialogue_patterns,
        )
        shot_map: dict[int, tuple[float, float]] = {}
        if seg_idx == 1:
            if any(entry["index"] == 0 for entry in entries):
                problems.append("segment 1: must not contain a [Shot 0] continuation line")
        else:
            first_nonempty = next((line.strip() for line in body.splitlines() if line.strip()), "")
            expected_header = (
                f"[Shot 0] 0.00–{window.duration_sec:.2f} sec"
                if continuation_style == "en" and window is not None
                else (
                    f"[Shot 0] 0.00–{window.duration_sec:.2f} 秒"
                    if window is not None
                    else "[Shot 0]"
                )
            )
            if not first_nonempty.startswith("[Shot 0]"):
                problems.append(
                    f"segment {seg_idx}: shot section must open with [Shot 0] continuation line"
                )
            elif window is not None and not first_nonempty.startswith(expected_header):
                problems.append(
                    f"segment {seg_idx}: continuation line must start with {expected_header!r}"
                )
            zero_entries = [entry for entry in entries if entry["index"] == 0]
            if len(zero_entries) > 1:
                problems.append(f"segment {seg_idx}: multiple [Shot 0] continuation lines")
            for entry in zero_entries:
                if entry["start"] is not None and entry["start"] > 1e-6:
                    problems.append(f"segment {seg_idx}: [Shot 0] must start at 0.00")
        previous_start = -1.0
        for entry in entries:
            index = entry["index"]
            if index == 0:
                continue
            if index in shot_map:
                problems.append(f"segment {seg_idx}: duplicate [Shot {index}] within segment")
                continue
            start = entry["start"]
            end = entry["end"]
            if start is None or end is None:
                problems.append(f"segment {seg_idx}: [Shot {index}] is missing a local time range")
                shot_map[index] = (-1.0, -1.0)
                continue
            if end <= start:
                problems.append(f"segment {seg_idx}: [Shot {index}] has end <= start")
            if start < previous_start - 1e-6:
                problems.append(f"segment {seg_idx}: [Shot {index}] local times are not ascending")
            previous_start = start
            if window is not None:
                duration = window.duration_sec
                if start < -1e-6 or end > duration + 0.011:
                    problems.append(
                        f"segment {seg_idx}: [Shot {index}] {start:.2f}–{end:.2f}s exceeds "
                        f"window duration {duration:.2f}s"
                    )
            shot_map[index] = (start, end)
            report.shot_segments.setdefault(index, []).append(seg_idx)
            for dialogue in entry["dialogues"]:
                all_dialogues.setdefault(dialogue, []).append(seg_idx)
        segment_shots.append(shot_map)

    by_segment: dict[int, list[int]] = {}
    for index, seg_list in report.shot_segments.items():
        if len(seg_list) > 1:
            problems.append(f"shot {index} appears in multiple segments: {seg_list}")
        by_segment.setdefault(seg_list[0], []).append(index)
    report.dialogue_segments = all_dialogues
    for dialogue, seg_list in all_dialogues.items():
        if len(seg_list) > 1:
            problems.append(f"dialogue appears {len(seg_list)} times: {dialogue!r}")
    # Duplicate dialogue inside the same segment must also be counted per
    # occurrence, not only per segment, so re-count occurrences explicitly.
    for seg_idx, segment in enumerate(parts, start=1):
        if not isinstance(segment, str) or not segment.strip():
            continue
        try:
            parsed = parse_prompt_sections(segment, schema or resolved_schema, section_specs=section_specs)
        except PromptFormatError:
            continue
        entries = _parse_local_shot_blocks(
            parsed.body(parsed.schema.shot_section),
            header_re=shot_header_re,
            dialogue_patterns=dialogue_patterns,
        )
        counts: dict[str, int] = {}
        for entry in entries:
            for dialogue in entry["dialogues"]:
                counts[dialogue] = counts.get(dialogue, 0) + 1
        for dialogue, count in counts.items():
            if count > 1:
                problems.append(
                    f"segment {seg_idx}: dialogue repeated {count} times: {dialogue!r}"
                )

    if source_prompt:
        if resolved_schema is None:
            resolved_schema = _resolve_schema(schema, source_prompt, section_specs)
        total = total_frames if total_frames is not None else plans[-1].end_frame
        try:
            source_parsed = parse_prompt_sections(
                source_prompt, resolved_schema, section_specs=section_specs
            )
            _intro, source_shots = shots_from_parsed(
                source_parsed,
                total,
                fps,
                shot_header_re=shot_header_re,
                dialogue_patterns=dialogue_patterns,
            )
        except PromptFormatError as exc:
            problems.append(f"source_prompt: {exc.code}: {exc}")
        else:
            source_ids = {shot.index for shot in source_shots}
            output_ids = set(report.shot_segments)
            missing = sorted(source_ids - output_ids)
            extra = sorted(output_ids - source_ids)
            if missing:
                problems.append(f"missing shots from source: {missing}")
            if extra:
                problems.append(f"unexpected shots not in source: {extra}")
            for shot in source_shots:
                actual = report.shot_segments.get(shot.index)
                if not actual:
                    continue
                expected_seg = None
                for idx, plan in enumerate(plans, start=1):
                    if plan.effective_start_frame <= shot.start_frame < plan.effective_end_frame:
                        expected_seg = idx
                        break
                if expected_seg is not None and actual[0] != expected_seg:
                    problems.append(
                        f"shot {shot.index} starts in window {expected_seg} but was placed in segment {actual[0]}"
                    )
            source_dialogues = [dialogue for shot in source_shots for dialogue in shot.dialogues]
            for dialogue in source_dialogues:
                seg_list = all_dialogues.get(dialogue, [])
                if not seg_list:
                    problems.append(f"source dialogue missing: {dialogue!r}")
                elif len(seg_list) != 1:
                    problems.append(
                        f"source dialogue appears {len(seg_list)} times: {dialogue!r}"
                    )
    report.ok = not problems
    return report


# ---------------------------------------------------------------------------
# External LLM rewrite template
# ---------------------------------------------------------------------------


def _format_seconds(value: float) -> str:
    return f"{value:.2f}"


def build_window_rewrite_template(
    total_frames: int,
    windows: int | WindowPlan | Sequence[WindowPlan],
    *,
    fps: float = DEFAULT_FPS,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
    schema: PromptSchema | str | None = None,
    section_specs: Sequence[SectionSpec] | None = None,
    source_prompt: str | None = None,
    continuation_style: str = "zh",
) -> str:
    """Build a self-contained work order for an external LLM rewrite."""

    total = _require_int(total_frames, "total_frames", minimum=1)
    plans = _resolve_windows(windows, total, overlap=overlap, fps=fps)
    if section_specs is not None:
        resolved = _schema_from_specs(section_specs)
    elif isinstance(schema, PromptSchema):
        resolved = schema
    elif isinstance(schema, str):
        resolved = _KNOWN_SCHEMAS.get(_normalize_label(schema))
        if resolved is None:
            raise ValueError(f"unknown schema {schema!r}")
    elif source_prompt:
        resolved = _detect_known_schema(source_prompt) or H3_SCHEMA
    else:
        resolved = H3_SCHEMA

    # Optional per-window shot summary derived from the source prompt.
    assignments: dict[int, list[int]] = {plan.index: [] for plan in plans}
    if source_prompt:
        try:
            parsed = parse_prompt_sections(source_prompt, resolved)
            _intro, shots = shots_from_parsed(parsed, total, fps)
            for shot in shots:
                for plan in plans:
                    if plan.effective_start_frame <= shot.start_frame < plan.effective_end_frame:
                        assignments[plan.index].append(shot.index)
                        break
        except (PromptFormatError, ValueError):
            assignments = {}

    lines: list[str] = []
    lines.append("# 長視頻分窗提示詞改寫工單（Tela Studio）")
    lines.append("")
    lines.append(
        f"素材：總長 {total} 幀 @ {fps:g} fps（{total / fps:.2f} 秒），"
        f"共 {len(plans)} 個生成窗口，重疊 {overlap} 幀；"
        f"提示詞格式：{resolved.name}（{len(resolved.sections)} 段）。"
    )
    lines.append("")
    lines.append("## 一、窗口時間表（幀區間為半開區間 [start, end)）")
    lines.append("")
    lines.append(
        "| 窗口 | 生成窗口幀 | 生成窗口秒 | 新內容全局幀 | 新內容全局秒 | 重疊延續開頭幀 | 本窗新鏡頭 |"
    )
    lines.append("|---:|---|---|---|---|---:|---|")
    for plan in plans:
        shot_list = (
            ", ".join(f"Shot {idx}" for idx in assignments[plan.index])
            if assignments.get(plan.index)
            else ("延續上一段" if plan.index > 1 else "無")
        )
        lines.append(
            f"| {plan.index} | {plan.start_frame}–{plan.end_frame} | "
            f"{_format_seconds(plan.start_sec)}–{_format_seconds(plan.end_sec)} | "
            f"{plan.effective_start_frame}–{plan.effective_end_frame} | "
            f"{_format_seconds(plan.effective_start_sec)}–{_format_seconds(plan.effective_end_sec)} | "
            f"{plan.continuation_head_frames} | {shot_list} |"
        )
    lines.append("")
    lines.append("## 二、硬規則（全部必須遵守）")
    lines.append("")
    rules = [
        f"輸出必須剛好 {len(plans)} 段提示詞，依窗口順序排列，段落之間用單獨一行 `{SEGMENT_SEPARATOR}` 分隔；不要輸出任何解釋、前言或 Markdown 程式碼圍欄。",
        f"每一段都必須是完整的 {resolved.name} 提示詞，段名與順序固定為：{', '.join(resolved.section_names)}；不得省略、改名或合併段落。",
        "每個來源 `[Shot n]`（n>=1）只能出現在一個窗口；只能放在其開始時間落在「新內容全局秒」區間內的那個窗口。",
        "新內容不足 2 秒的窗口最多只能放一個鏡頭；沒有新鏡頭的窗口不要硬塞鏡頭。",
        "第 2 段起，鏡頭段（" + resolved.shot_section + "）的第一行必須固定為下列延續句，秒數 C 用該窗口長度（生成窗口秒），不得改寫語意：",
    ]
    cont_sample = continuation_line(plans[0].duration_sec if plans else 0.0, style=continuation_style)
    rules.append(f"   `{cont_sample}`（實際輸出時把 C 換成該窗口的生成窗口秒數）")
    rules.extend(
        [
            "第 1 段不得出現 `[Shot 0]`；第 2 段起只能有第一行那一個 `[Shot 0]`。",
            "不得重播舊鏡頭：上一段已描述的鏡頭，這一段不要再寫一次；每個鏡頭的完整描述在全部段落中只出現一次。",
            "每一句台詞（`<d>...</d>` 或其他可辨識對白）只能出現在一個窗口一次；不要跨段重複。",
            "鏡頭時間軸一律改寫成窗口內本地秒數：從 0.00 開始，結束時間不得超過該窗口的生成窗口秒數；時間順序必須遞增。",
            "靜態段落（角色定義、retention、音效、配樂等非鏡頭、非 summary 段落）逐字沿用原提示詞，不要改寫。",
            "若格式含 `summary` 段：在該段開頭補一句「本段僅呈現鏡頭 Shot …（窗口 i/N）」，後面保留原 summary 內容；本窗沒有新鏡頭時寫明只延續上一段。",
            "沒有新鏡頭的窗口：保留第 2 段起的延續句，再加一句要求整段維持當前鏡頭、不切鏡、不新增動作或台詞；第 1 段若無鏡頭則寫明維持目前畫面。",
            "不要發明原提示詞沒有的角色、台詞、鏡頭或動作；保留角色標籤、觸發詞與語言。",
        ]
    )
    for position, rule in enumerate(rules, start=1):
        lines.append(f"{position}. {rule}")
    if source_prompt:
        lines.append("")
        lines.append("## 三、原始提示詞（依上述規則改寫）")
        lines.append("")
        lines.append("```text")
        lines.append(source_prompt.strip())
        lines.append("```")
    lines.append("")
    lines.append("## 四、輸出前自檢")
    lines.append("")
    lines.append(
        "- 段數等於窗口數；每段段落齊全；鏡頭編號不重複也不遺漏；"
        "每句台詞只出現一次；第 2 段起第一行是 `[Shot 0]` 延續句；"
        "每段本地時間都在窗口長度內。"
    )
    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# Merge trim / audio hints
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WindowKeep:
    """Trim/pad instruction for one rendered window clip at merge time."""

    index: int
    window: WindowPlan
    rendered_frames: int
    trim_head_frames: int
    keep_frames: int
    trim_tail_frames: int
    pad_frames: int
    audio_present: bool
    needs_silence_pad: bool

    @property
    def local_keep_start_frame(self) -> int:
        return self.trim_head_frames

    @property
    def local_keep_end_frame(self) -> int:
        return self.trim_head_frames + self.keep_frames

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start_frame": self.window.start_frame,
            "end_frame": self.window.end_frame,
            "effective_start_frame": self.window.effective_start_frame,
            "effective_end_frame": self.window.effective_end_frame,
            "rendered_frames": self.rendered_frames,
            "trim_head_frames": self.trim_head_frames,
            "keep_frames": self.keep_frames,
            "trim_tail_frames": self.trim_tail_frames,
            "pad_frames": self.pad_frames,
            "audio_present": self.audio_present,
            "needs_silence_pad": self.needs_silence_pad,
        }


@dataclass(frozen=True)
class MergeKeepsPlan:
    windows: tuple[WindowKeep, ...]
    total_frames: int
    output_frames: int
    kept_frames: int
    padded_frames: int
    fps: float
    all_audio: bool
    include_audio: bool
    audio_present: tuple[bool, ...]
    needs_silence_pad: tuple[bool, ...]
    pad_missing_audio: bool

    @property
    def keeps(self) -> tuple[int, ...]:
        return tuple(item.keep_frames for item in self.windows)

    @property
    def trim_tails(self) -> tuple[int, ...]:
        return tuple(item.trim_tail_frames for item in self.windows)

    @property
    def trim_heads(self) -> tuple[int, ...]:
        return tuple(item.trim_head_frames for item in self.windows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_frames": self.total_frames,
            "output_frames": self.output_frames,
            "kept_frames": self.kept_frames,
            "padded_frames": self.padded_frames,
            "fps": self.fps,
            "all_audio": self.all_audio,
            "include_audio": self.include_audio,
            "audio_present": list(self.audio_present),
            "needs_silence_pad": list(self.needs_silence_pad),
            "pad_missing_audio": self.pad_missing_audio,
            "windows": [item.to_dict() for item in self.windows],
        }


def merge_keeps_plan(
    windows: int | WindowPlan | Sequence[WindowPlan],
    total_frames: int | None = None,
    target_frames_per_window: int | Sequence[int] | None = None,
    *,
    audio_present: Sequence[bool] | None = None,
    pad_missing_audio: bool = False,
    fps: float = DEFAULT_FPS,
    overlap: int = DEFAULT_OVERLAP_FRAMES,
) -> MergeKeepsPlan:
    """Compute per-window merge actions for a planned set of windows.

    For each window clip (rendered ``rendered_frames`` starting at the window
    start):

    * ``trim_head_frames`` — leading frames to drop because they replay the
      previous window's ending (the overlap);
    * ``keep_frames`` — frames from this clip that enter the merged video
      (the window's effective/new content range);
    * ``trim_tail_frames`` — frames to drop at the end (for example extra
      frames produced when the engine snapped the request up to a legal
      ``17n+5`` count);
    * ``pad_frames`` — frames missing from the clip that must be padded to
      keep timeline alignment.

    Audio rule: the merged video carries audio only when **every** window has
    audio (``all_audio``).  With ``pad_missing_audio=True`` a mixed set may
    instead keep audio and insert silence for windows without sound
    (``needs_silence_pad`` marks them).
    """

    if windows is None:
        raise ValueError("windows is required")
    if isinstance(windows, int) and not isinstance(windows, bool):
        if total_frames is None:
            raise ValueError("total_frames is required when windows is a frame count")
        plans = plan_windows(total_frames, windows, overlap, fps)
    else:
        plans = _resolve_windows(windows, total_frames, overlap=overlap, fps=fps)
        if total_frames is None:
            total_frames = plans[-1].end_frame
    assert total_frames is not None
    _validate_plan_sequence(plans, total_frames)
    rate = _require_fps(fps)

    if target_frames_per_window is None:
        rendered_list = [plan.frames for plan in plans]
    elif isinstance(target_frames_per_window, int) and not isinstance(target_frames_per_window, bool):
        rendered_list = [target_frames_per_window] * len(plans)
    elif isinstance(target_frames_per_window, Sequence) and not isinstance(
        target_frames_per_window, (str, bytes)
    ):
        rendered_list = [int(item) for item in target_frames_per_window]
        if len(rendered_list) != len(plans):
            raise ValueError("target_frames_per_window must match the window count")
    else:
        raise TypeError("target_frames_per_window must be an int, a sequence of ints or None")
    if any(frames <= 0 for frames in rendered_list):
        raise ValueError("rendered window frames must be positive")

    if audio_present is None:
        audio_flags = [True] * len(plans)
    else:
        audio_flags = [bool(item) for item in audio_present]
        if len(audio_flags) != len(plans):
            raise ValueError("audio_present must match the window count")

    all_audio = all(audio_flags)
    mixed_audio = any(audio_flags) and not all_audio
    include_audio = all_audio or (pad_missing_audio and mixed_audio)
    needs_pad = [
        include_audio and not present for present in audio_flags
    ]

    keeps: list[WindowKeep] = []
    for plan, rendered, present, silence in zip(
        plans, rendered_list, audio_flags, needs_pad, strict=True
    ):
        effective = plan.effective_frames
        local_head = plan.effective_start_frame - plan.start_frame
        trim_head = min(local_head, rendered)
        available = max(0, min(rendered, plan.frames) - local_head)
        keep = min(effective, available)
        pad = effective - keep
        trim_tail = max(0, rendered - trim_head - keep)
        keeps.append(
            WindowKeep(
                index=plan.index,
                window=plan,
                rendered_frames=rendered,
                trim_head_frames=trim_head,
                keep_frames=keep,
                trim_tail_frames=trim_tail,
                pad_frames=pad,
                audio_present=present,
                needs_silence_pad=silence,
            )
        )

    kept_total = sum(item.keep_frames for item in keeps)
    padded_total = sum(item.pad_frames for item in keeps)
    return MergeKeepsPlan(
        windows=tuple(keeps),
        total_frames=total_frames,
        output_frames=kept_total + padded_total,
        kept_frames=kept_total,
        padded_frames=padded_total,
        fps=rate,
        all_audio=all_audio,
        include_audio=include_audio,
        audio_present=tuple(audio_flags),
        needs_silence_pad=tuple(needs_pad),
        pad_missing_audio=pad_missing_audio,
    )


__all__ = [
    "DEFAULT_FPS",
    "DEFAULT_OVERLAP_FRAMES",
    "FRAME_OFFSET",
    "FRAME_QUANTUM",
    "H3_SCHEMA",
    "MIN_VALID_FRAMES",
    "PIPELINE_SCHEMA",
    "SEGMENT_SEPARATOR",
    "WINDOW_PRESETS",
    "ContractReport",
    "MergeKeepsPlan",
    "ParsedPrompt",
    "PromptFormatError",
    "PromptSchema",
    "PromptSection",
    "SectionSpec",
    "ShotSpec",
    "StoryboardBeat",
    "WindowKeep",
    "WindowPlan",
    "build_window_rewrite_template",
    "continuation_line",
    "contract_checks",
    "extract_dialogue_lines",
    "is_valid_frame_count",
    "join_prompt_segments",
    "merge_keeps_plan",
    "no_new_shot_line",
    "parse_prompt_sections",
    "parse_shots",
    "plan_windows",
    "section_problems",
    "shots_from_parsed",
    "split_prompt_segments",
    "split_prompt_windows",
    "split_storyboard_windows",
    "storyboard_prompt",
    "validate_segments_count",
    "window_plan",
]
