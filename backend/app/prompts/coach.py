"""Format-anchor guarded prompt expansion (promptCoach design).

Prompt optimisation/expansion should thicken the existing picture without
changing the prompt's format: H3 field headings, Chinese section labels,
``[Shot N]`` markers, time ranges and ``图N=`` references must survive.  This
module extracts those anchors, rejects reasoning dumps that leaked into the
prompt body, and wraps an injectable expander so a broken expansion is retried
once with explicit feedback.

The design follows AI-Short-Drama-Studio's ``promptCoach.ts`` (MIT) but the
implementation and prompt text here are written independently for Tela Studio.
Tela does not currently expose a standalone LLM prompt-optimisation endpoint,
so this module ships with a CLI, a REST guard endpoint
(``POST /api/v1/prompts/coach``) and :func:`optimize_with_guard` for future
storyboard-rewrite / single-shot-repair / prompt-optimisation callers.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

H3_FIELD_HEADINGS: tuple[str, ...] = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
    "dialogue",
)
CHINESE_SECTION_LABELS: tuple[str, ...] = (
    "画面",
    "镜头",
    "声音",
    "对白",
    "台词",
    "运镜",
    "参考图",
)

_H3_FIELD_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s*)?(?:\*\*)?(" + "|".join(H3_FIELD_HEADINGS) + r")(?:\*\*)?\s*:",
    re.IGNORECASE,
)
_ZH_LABEL_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s*)?(?:\*\*)?(" + "|".join(CHINESE_SECTION_LABELS) + r")(?:\*\*)?\s*[：:]"
)
_SHOT_ANCHOR_RE = re.compile(r"\[Shot\s*[^\]]+\]", re.IGNORECASE)
_TIME_RANGE_RE = re.compile(r"\d+\.\d{2}\s*(?:[-–—]|\bto\b)\s*\d+\.\d{2}", re.IGNORECASE)
_PICTURE_REF_RE = re.compile(r"图\s*\d+\s*=")

_REASONING_MARKERS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"需要判断",
        r"需要输出\s*JSON",
        r"需要遵守输出JSON",
        r"系统规则",
        r"需要权衡",
        r"我们应保留",
        r"用户当前提示词是",
        r"用户原文若已是",
        r"只输出\s*JSON",
        r"评估者",
        r"这里用户当前提示词",
        r"用户要求是",
        r"我先分析",
        r"思考过程",
        r"\bLet me (?:think|analy[sz]e|plan|check)\b",
        r"\bI need to (?:judge|decide|output|analy[sz]e)\b",
        r"\bThe user (?:wants|asked|provided)\b",
    )
)

DEFAULT_NOTE = "已按原文加厚画面，格式未改。"


class PromptCoachError(ValueError):
    """Raised when an expansion cannot be guarded even after the retry."""

    def __init__(self, message: str, *, code: str = "prompt_coach_failed"):
        self.code = code
        super().__init__(message)


@dataclass
class CoachCheck:
    """Guard result for one candidate expansion."""

    ok: bool
    anchors: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    reasoning_dump: bool = False
    break_reason: str | None = None
    needs_retry: bool = False
    feedback: str | None = None
    prompt: str | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "anchors": list(self.anchors),
            "missing": list(self.missing),
            "reasoning_dump": self.reasoning_dump,
            "break_reason": self.break_reason,
            "needs_retry": self.needs_retry,
            "feedback": self.feedback,
            "prompt": self.prompt,
            "note": self.note,
        }


@dataclass
class CoachResult:
    """Successful guarded expansion."""

    prompt: str
    note: str = DEFAULT_NOTE
    anchors: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    reasoning_dump: bool = False
    attempts: int = 1

    @property
    def ok(self) -> bool:
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "prompt": self.prompt,
            "note": self.note,
            "anchors": list(self.anchors),
            "missing": list(self.missing),
            "reasoning_dump": self.reasoning_dump,
            "attempts": self.attempts,
        }


def _unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _anchor_occurrences(text: str) -> list[tuple[int, str]]:
    value = str(text or "")
    found: list[tuple[int, str]] = []
    for match in _H3_FIELD_RE.finditer(value):
        found.append((match.start(), f"{match.group(1).casefold()}:"))
    for match in _ZH_LABEL_RE.finditer(value):
        found.append((match.start(), match.group(1)))
    for match in _SHOT_ANCHOR_RE.finditer(value):
        found.append((match.start(), match.group(0)))
    for match in _TIME_RANGE_RE.finditer(value):
        found.append((match.start(), match.group(0)))
    for match in _PICTURE_REF_RE.finditer(value):
        found.append((match.start(), re.sub(r"\s+", "", match.group(0))))
    found.sort(key=lambda item: (item[0], item[1]))
    return found


def extract_format_anchors(text: str) -> list[str]:
    """Extract headings, shot markers, time ranges and picture references."""

    return _unique([anchor for _, anchor in _anchor_occurrences(text)])


def extract_anchor_sequence(text: str) -> list[str]:
    """Like :func:`extract_format_anchors` but preserves duplicates and order."""

    return [anchor for _, anchor in _anchor_occurrences(text)]


def normalize_for_anchor(text: str) -> str:
    value = re.sub(r"\s+", "", str(text or ""))
    value = value.replace("–", "-").replace("—", "-").replace("−", "-")
    return value.casefold()


def has_anchor(text: str, anchor: str) -> bool:
    if normalize_for_anchor(anchor) in normalize_for_anchor(text):
        return True
    escaped = re.escape(anchor)
    escaped = re.sub(r"\s+", r"\\s*", escaped)
    return bool(re.search(escaped, str(text or ""), flags=re.IGNORECASE))


def missing_anchors(original: str, candidate: str) -> list[str]:
    return [anchor for anchor in extract_format_anchors(original) if not has_anchor(candidate, anchor)]


def anchor_sequence_issues(original: str, candidate: str) -> list[str]:
    """Report lost duplicate occurrences or reordered format anchors."""

    original_seq = extract_anchor_sequence(original)
    if not original_seq:
        return []
    candidate_seq = extract_anchor_sequence(candidate)
    original_keys = [normalize_for_anchor(anchor) for anchor in original_seq]
    candidate_keys = [normalize_for_anchor(anchor) for anchor in candidate_seq]
    display: dict[str, str] = {}
    for anchor, key in zip(original_seq, original_keys, strict=True):
        display.setdefault(key, anchor)
    original_counts = Counter(original_keys)
    candidate_counts = Counter(candidate_keys)
    issues: list[str] = []
    for key, count in original_counts.items():
        actual = candidate_counts.get(key, 0)
        if actual < count:
            issues.append(
                f"扩写丢掉了原格式标记：{display[key]}（应出现 {count} 次，实际 {actual} 次）"
            )
    if issues:
        return issues
    cursor = 0
    for anchor, key in zip(original_seq, original_keys, strict=True):
        found = None
        for index in range(cursor, len(candidate_keys)):
            if candidate_keys[index] == key:
                found = index
                break
        if found is None:
            issues.append(f"扩写改变了原格式的顺序：{anchor}")
            break
        cursor = found + 1
    return issues


def is_reasoning_dump(text: str) -> bool:
    """Detect chain-of-thought/meta reasoning leaked into a prompt body."""

    value = str(text or "")
    if len(value) < 40:
        return False
    hits = sum(1 for marker in _REASONING_MARKERS if marker.search(value))
    return hits >= 2


def format_break_reason(original: str, candidate: str) -> str | None:
    """Return a human-readable format break reason, or ``None`` when preserved."""

    anchors = extract_format_anchors(original)
    if not anchors:
        if _H3_FIELD_RE.search(candidate) and not _H3_FIELD_RE.search(original):
            return "扩写把原文改成了另一套分段格式"
        return None
    missing = [anchor for anchor in anchors if not has_anchor(candidate, anchor)]
    if missing:
        return f"扩写丢掉了原格式：{'、'.join(missing[:8])}"
    sequence_issues = anchor_sequence_issues(original, candidate)
    if sequence_issues:
        return "扩写改变了原格式：" + "；".join(sequence_issues[:4])
    return None


def build_format_rules(
    original: str,
    *,
    kind: str = "video",
    duration: float | None = None,
    anchors: Sequence[str] | None = None,
) -> str:
    """Build the system prompt that instructs an expander to preserve format."""

    resolved_anchors = list(anchors) if anchors is not None else extract_format_anchors(original)
    if resolved_anchors:
        anchor_line = "原文必须保留的标记：" + "、".join(resolved_anchors)
    else:
        anchor_line = "原文没有分段标题；不要给它套 H3 三段/六段字段或任何新模板。"
    is_video = str(kind).casefold() != "image"
    kind_label = "图生视频" if is_video else "文生图 / 图生图"
    shot_rules = (
        f"目标时长约 {max(1, round(float(duration or 8)))} 秒；沿用原文已有切镜与时间标记，"
        "保持原有模型格式。在每个原有拍点内补清景别、机位与开幅、焦点、运镜方向与速度、落幅，"
        "补具体连续动作、道具或环境反馈、同步声与结束姿势。连续运镜不改成硬切，已有硬切不省略。"
        "屏显原文逐字保留；不要把具体镜头压成剧情摘要。"
        if is_video
        else "这是静帧：只加厚已能看见的画面、光线和材质，不要写时间流逝。"
    )
    return (
        "你是提示词润色助手。只把原文里已有的画面写得更具体，不能改变原文格式，"
        "也不能另起故事。\n"
        f"任务类型：{kind_label}。\n"
        "格式铁律：\n"
        f"- {anchor_line}\n"
        "- 标题、分段、[Shot]、图N= 和时间范围的名字与顺序都不能改。\n"
        "- 禁止把自由段落改成 H3 六段/三段，也禁止拆开、合并或改名已有分段。\n"
        "- 只在原有段落内部写厚：表情、手、身体、光、材质、声音。\n"
        "- 台词、人名、服装、场景限制和参考图指代一律不动。\n"
        "- 原文用中文就继续中文，原文用英文就继续英文，不要整段互译。\n"
        f"{shot_rules}\n"
        "硬性要求：\n"
        "- 没写的剧情不要编。\n"
        "- 禁止套话，禁止把分析或思考过程写进正文。\n"
        "- prompt 字段只能放给生成模型看的全文。\n"
        '只输出 JSON：{"prompt":"扩写后的全文","note":"改了什么，一两句中文"}'
    )


def build_expansion_messages(
    original: str,
    *,
    hint: str = "",
    script: str = "",
    kind: str = "video",
    duration: float | None = None,
    node_label: str = "",
    extra_feedback: str = "",
) -> list[dict[str, str]]:
    """Build system/user messages for an LLM expander."""

    system = build_format_rules(original, kind=kind, duration=duration)
    reference = str(script or "").strip()[:6000] or "（无）"
    extra = f"\n{extra_feedback.strip()}\n" if extra_feedback.strip() else ""
    user = (
        f"节点：{node_label or '当前节点'}\n\n"
        f"当前提示词：\n{original.strip()}\n\n"
        f"用户补充：\n{hint.strip() or '（没有额外要求，按更有画面感来扩，但不得改格式）'}\n\n"
        f"剧情参考：\n{reference}\n"
        f"{extra}\n"
        "直接给出扩写后的全文，格式必须与当前提示词一致。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _strip_wrappers(text: str) -> str:
    value = str(text or "").strip()
    value = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", value)
    value = re.sub(r"\s*```$", "", value)
    return value.strip()


def parse_expansion_output(content: Any) -> tuple[str, str] | None:
    """Parse an expander response into ``(prompt, note)`` or ``None``."""

    if isinstance(content, Mapping):
        prompt = content.get("prompt") or content.get("optimizedPrompt") or content.get(
            "optimized_prompt"
        )
        if isinstance(prompt, str) and prompt.strip():
            text = prompt.strip()
            if len(text) >= 8 and not is_reasoning_dump(text):
                note = str(content.get("note") or DEFAULT_NOTE).strip() or DEFAULT_NOTE
                return text, note
        return None
    raw = _strip_wrappers(str(content or ""))
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, Mapping):
        prompt = parsed.get("prompt") or parsed.get("optimizedPrompt") or parsed.get("optimized_prompt")
        if isinstance(prompt, str) and prompt.strip():
            text = prompt.strip()
            if len(text) >= 8 and not is_reasoning_dump(text):
                note = str(parsed.get("note") or DEFAULT_NOTE).strip() or DEFAULT_NOTE
                return text, note
        return None
    if raw.startswith("{"):
        return None
    if len(raw) >= 8 and not is_reasoning_dump(raw):
        return raw, DEFAULT_NOTE
    return None


def guard_expansion(original: str, candidate: str, *, note: str | None = None) -> CoachCheck:
    """Validate one candidate expansion against the original's format anchors."""

    anchors = extract_format_anchors(original)
    text = str(candidate or "").strip()
    missing = [anchor for anchor in anchors if not has_anchor(text, anchor)]
    reasoning = is_reasoning_dump(text)
    break_reason: str | None = None
    if len(text) < 8:
        break_reason = "没有得到可用扩写正文（为空或太短）"
    elif reasoning:
        break_reason = "扩写结果写成了分析过程，不是给生成模型的提示词"
    elif missing:
        break_reason = f"扩写丢掉了原格式：{'、'.join(missing[:8])}"
    else:
        break_reason = format_break_reason(original, text)
    ok = break_reason is None
    feedback = None
    if not ok:
        feedback = (
            f"上次结果不合格：{break_reason}。必须保留原文的标题、分段和标记，"
            "只加厚内容，不要换模板，也不要把分析过程写进正文。"
        )
    return CoachCheck(
        ok=ok,
        anchors=anchors,
        missing=missing,
        reasoning_dump=reasoning,
        break_reason=break_reason,
        needs_retry=not ok,
        feedback=feedback,
        prompt=text if ok else None,
        note=(str(note).strip() if note else None) or (DEFAULT_NOTE if ok else None),
    )


def _extract_raw_result(raw: Any) -> tuple[Any, str | None]:
    """Allow injected expanders to return text, mapping or ``(content, note)``."""

    if isinstance(raw, tuple) and len(raw) == 2:
        return raw[0], str(raw[1]) if raw[1] is not None else None
    if isinstance(raw, Mapping):
        if any(key in raw for key in ("prompt", "optimizedPrompt", "optimized_prompt")):
            return dict(raw), raw.get("note")
        if "content" in raw or "text" in raw:
            return str(raw.get("content", raw.get("text")) or ""), raw.get("note")
    return raw, None


def optimize_with_guard(
    original: str,
    expand_fn: Callable[[list[dict[str, str]]], Any],
    *,
    hint: str = "",
    script: str = "",
    kind: str = "video",
    duration: float | None = None,
    node_label: str = "",
    max_attempts: int = 2,
) -> CoachResult:
    """Run an expander, retrying once when anchors are lost or reasoning leaks."""

    current = str(original or "").strip()
    if not current:
        raise PromptCoachError(
            "先在节点里写下提示词；扩写只加厚原文，不会另起一套格式。",
            code="empty_prompt",
        )
    attempts = max(1, int(max_attempts))
    feedback = ""
    last_check: CoachCheck | None = None
    last_reason: str | None = None
    for attempt in range(attempts):
        messages = build_expansion_messages(
            current,
            hint=hint,
            script=script,
            kind=kind,
            duration=duration,
            node_label=node_label,
            extra_feedback=feedback,
        )
        raw = expand_fn(messages)
        content, note = _extract_raw_result(raw)
        parsed = parse_expansion_output(content)
        if parsed is None:
            text = _strip_wrappers(str(content or ""))
            reasoning = is_reasoning_dump(text)
            last_reason = (
                "扩写结果写成了分析过程，不是给生成模型的提示词"
                if reasoning
                else "没有得到可用提示词"
            )
            last_check = CoachCheck(
                ok=False,
                anchors=extract_format_anchors(current),
                reasoning_dump=reasoning,
                break_reason=last_reason,
                needs_retry=True,
                feedback=f"上次结果不合格：{last_reason}。必须直接给出扩写后的全文，不要写分析。",
            )
            feedback = last_check.feedback or ""
            continue
        candidate, parsed_note = parsed
        check = guard_expansion(current, candidate, note=note or parsed_note)
        last_check = check
        last_reason = check.break_reason
        if check.ok:
            return CoachResult(
                prompt=candidate,
                note=check.note or DEFAULT_NOTE,
                anchors=check.anchors,
                missing=[],
                reasoning_dump=check.reasoning_dump,
                attempts=attempt + 1,
            )
        feedback = check.feedback or ""
    if last_check is not None and last_check.reasoning_dump and last_reason and "分析过程" in last_reason:
        raise PromptCoachError(
            "扩写写成了分析过程，没有得到提示词。请换一个模型或再试一次。",
            code="reasoning_dump",
        )
    raise PromptCoachError(
        f"{last_reason or '没有得到可用提示词'}。原文格式必须保留，请再试一次。",
        code="format_broken",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tela-prompt-coach",
        description="Format-anchor guard for prompt expansion (no LLM call).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    anchors_parser = sub.add_parser("anchors", help="print format anchors of a prompt file")
    anchors_parser.add_argument("file")
    anchors_parser.add_argument("--json", action="store_true")

    check_parser = sub.add_parser("check", help="check a candidate expansion against the original")
    check_parser.add_argument("--original", "-o", required=True)
    check_parser.add_argument("--candidate", "-c", required=True)
    check_parser.add_argument("--json", action="store_true")

    rules_parser = sub.add_parser("rules", help="print the expander system prompt for an original")
    rules_parser.add_argument("--original", "-o", required=True)
    rules_parser.add_argument("--kind", choices=["video", "image"], default="video")
    rules_parser.add_argument("--duration", type=float)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "anchors":
            anchors = extract_format_anchors(_read_text(args.file))
            if args.json:
                print(json.dumps({"anchors": anchors}, ensure_ascii=False, indent=2))
            else:
                print("\n".join(anchors) if anchors else "（无格式锚点）")
            return 0
        if args.command == "check":
            original = _read_text(args.original)
            candidate = _read_text(args.candidate)
            check = guard_expansion(original, candidate)
            if args.json:
                print(json.dumps(check.to_dict(), ensure_ascii=False, indent=2))
            else:
                print("结果：" + ("通过（格式锚点完整）" if check.ok else check.break_reason))
                if check.missing:
                    print("缺失锚点：" + "、".join(check.missing))
                if check.feedback:
                    print("重写提示：" + check.feedback)
            return 0 if check.ok else 1
        if args.command == "rules":
            original = _read_text(args.original)
            print(
                build_format_rules(
                    original,
                    kind=args.kind,
                    duration=args.duration,
                )
            )
            return 0
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


__all__ = [
    "CHINESE_SECTION_LABELS",
    "DEFAULT_NOTE",
    "H3_FIELD_HEADINGS",
    "CoachCheck",
    "CoachResult",
    "PromptCoachError",
    "anchor_sequence_issues",
    "build_expansion_messages",
    "build_format_rules",
    "extract_anchor_sequence",
    "extract_format_anchors",
    "format_break_reason",
    "guard_expansion",
    "has_anchor",
    "is_reasoning_dump",
    "missing_anchors",
    "normalize_for_anchor",
    "optimize_with_guard",
    "parse_expansion_output",
]


if __name__ == "__main__":
    raise SystemExit(main())
