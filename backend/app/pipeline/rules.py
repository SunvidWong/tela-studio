"""Versioned, configurable rule sets and pure storyboard validation."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from .models import (
    DEFAULT_RULE_SET_VERSION,
    Beat,
    Problem,
    RuleSet,
    Storyboard,
)

BASE_BANNED_TERMS: dict[str, list[str]] = {
    "species": [
        "rabbit",
        "bunny",
        "snail",
        "starfish",
        "sea star",
        "turtle",
        "tortoise",
        "bird",
        "cat",
        "dog",
        "fish",
        "octopus",
        "crab",
        "seahorse",
        "jellyfish",
        "shark",
        "whale",
        "dolphin",
        "fox",
        "bear",
        "lion",
        "tiger",
        "monkey",
        "penguin",
        "duck",
        "frog",
        "butterfly",
        "ladybug",
        "beetle",
        "ant",
        "bee",
        "mouse",
        "rat",
        "horse",
        "elephant",
        "giraffe",
        "zebra",
        "panda",
        "koala",
        "kangaroo",
        "owl",
        "snake",
        "lizard",
        "dinosaur",
        "seal",
        "walrus",
        "crocodile",
        "hippo",
        "rhino",
        "sheep",
        "goat",
        "cow",
        "pig",
        "chicken",
        "hen",
        "rooster",
        "insect",
        "spider",
        "squirrel",
        "hedgehog",
        "raccoon",
        "deer",
        "wolf",
        "camel",
        "parrot",
        "flamingo",
        "swan",
        "goose",
        "lobster",
        "clam",
        "oyster",
        "eel",
        "tadpole",
        "chick",
        "puppy",
        "kitten",
        "兔子",
        "蝸牛",
        "海星",
        "小鳥",
        "貓",
        "狗",
        "魚",
        "章魚",
        "螃蟹",
        "海馬",
        "水母",
        "鯊魚",
        "鯨魚",
        "海豚",
        "狐狸",
        "熊",
        "獅子",
        "老虎",
        "猴子",
        "企鵝",
        "鴨子",
        "青蛙",
        "蝴蝶",
        "瓢蟲",
        "螞蟻",
        "蜜蜂",
        "老鼠",
        "大象",
        "長頸鹿",
        "斑馬",
        "熊貓",
        "無尾熊",
        "袋鼠",
        "貓頭鷹",
        "蛇",
        "蜥蜴",
        "恐龍",
        "海豹",
        "鱷魚",
        "河馬",
        "犀牛",
        "綿羊",
        "山羊",
        "乳牛",
        "豬",
        "雞",
        "昆蟲",
        "蜘蛛",
        "松鼠",
        "浣熊",
        "鹿",
        "狼",
        "駱駝",
        "鸚鵡",
        "天鵝",
        "龍蝦",
    ],
    "mirror": [
        "mirror",
        "mirrors",
        "mirrored",
        "mirroring",
        "reflection",
        "reflections",
        "鏡子",
        "鏡面",
        "鏡中",
        "倒影",
    ],
    "rotation": [
        "rotate",
        "rotates",
        "rotating",
        "rotation",
        "spin",
        "spins",
        "spinning",
        "swirl",
        "swirling",
        "旋轉",
        "轉圈",
        "打轉",
    ],
    "closeup": [
        "close-up",
        "close up",
        "closeup",
        "extreme close-up",
        "extreme close up",
        "特寫",
        "大特寫",
    ],
    "text_signage": [
        "sign",
        "signs",
        "signage",
        "signboard",
        "billboard",
        "poster",
        "banner",
        "text overlay",
        "text on screen",
        "on-screen text",
        "caption",
        "subtitles",
        "文字招牌",
        "招牌",
        "看板",
        "告示牌",
        "標語",
        "海報",
        "字幕",
        "螢幕文字",
    ],
}

RULESETS: dict[str, RuleSet] = {
    DEFAULT_RULE_SET_VERSION: RuleSet(
        version=DEFAULT_RULE_SET_VERSION,
        banned_terms=BASE_BANNED_TERMS,
        required_skill_version=DEFAULT_RULE_SET_VERSION,
    ),
    "2026-12": RuleSet(
        version="2026-12",
        banned_terms={
            **BASE_BANNED_TERMS,
            "motion_effects": [
                "slow motion",
                "time-lapse",
                "zoom",
                "慢動作",
                "縮時",
                "變焦",
            ],
        },
        required_skill_version="2026-12",
    ),
}


def get_ruleset(version: str | None) -> RuleSet | None:
    if version is None:
        version = DEFAULT_RULE_SET_VERSION
    return RULESETS.get(version)


_SENTENCE_SPLIT_RE = re.compile(r"[.!?]+")
_TRAILING_PUNCT_RE = re.compile(r"[.!?]+$")


def normalize_sentence(text: str) -> str:
    """Normalize English text for target-sentence comparison only."""
    value = unicodedata.normalize("NFKC", text or "")
    value = re.sub(r"\s+", " ", value).strip()
    value = value.strip("\"'“”‘’ ")
    value = value.casefold()
    value = _TRAILING_PUNCT_RE.sub("", value).strip()
    return value


def split_sentences(text: str) -> list[str]:
    """Split a dialogue field into spoken sentences, keeping original casing."""
    if not text:
        return []
    sentences: list[str] = []
    for part in _SENTENCE_SPLIT_RE.split(text):
        cleaned = part.strip().strip("\"'“”‘’ ").strip()
        if cleaned and normalize_sentence(cleaned):
            sentences.append(cleaned)
    return sentences


def frames_to_seconds(frame_count: int, fps: float) -> float:
    return round(frame_count / fps, 6) if fps else 0.0


@dataclass(frozen=True)
class ShotRef:
    id: str
    position: int | None = None


@dataclass
class ValidationContext:
    series_id: str = ""
    episode_id: str = ""
    frame_count: int = 294
    fps: float = 24.0
    shots: list[ShotRef] | None = None
    characters: list[str] = field(default_factory=list)
    other_episode_targets: dict[str, list[str]] = field(default_factory=dict)
    episode_target_sentences: list[str] | None = None


def _char_key(value: str) -> str:
    return value.strip().casefold()


def _mentions(text: str, character: str) -> bool:
    term = character.strip()
    if not text or not term:
        return False
    if re.search(r"[A-Za-z]", term):
        pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return term.casefold() in text.casefold()


_LATIN_TERM_RE = re.compile(r"[A-Za-z]")


def _term_in_text(text: str, term: str) -> bool:
    if not text or not term:
        return False
    if _LATIN_TERM_RE.search(term):
        # Word-boundary match for Latin terms; allow hyphens/spaces literally.
        pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return term.casefold() in text.casefold()


def _dialogue_sentences(storyboard: Storyboard) -> list[str]:
    sentences: list[str] = []
    for segment in storyboard.segments:
        for beat in segment.beats:
            sentences.extend(split_sentences(beat.dialogue_en))
    return sentences


def _iter_beats(storyboard: Storyboard):
    for seg_index, segment in enumerate(storyboard.segments):
        for beat_index, beat in enumerate(segment.beats):
            yield seg_index, beat_index, segment, beat


def _check_segments_and_timeline(
    storyboard: Storyboard,
    context: ValidationContext,
    ruleset: RuleSet,
    problems: list[Problem],
) -> None:
    frame_count = context.frame_count
    fps = context.fps
    seconds = frames_to_seconds(frame_count, fps)

    if context.shots is not None:
        expected_order: dict[str, int] = {}
        for index, shot in enumerate(context.shots):
            expected_order[shot.id] = shot.position or index + 1
        seen: set[str] = set()
        previous_order = 0
        for seg_index, segment in enumerate(storyboard.segments):
            if segment.shot_id not in expected_order:
                problems.append(
                    Problem(
                        code="unknown_shot",
                        path=f"segments[{seg_index}].shot_id",
                        message=f"shot '{segment.shot_id}' does not belong to this episode",
                    )
                )
            elif segment.shot_id in seen:
                problems.append(
                    Problem(
                        code="duplicate_shot",
                        path=f"segments[{seg_index}].shot_id",
                        message=f"shot '{segment.shot_id}' appears more than once",
                    )
                )
            else:
                expected = expected_order[segment.shot_id]
                if segment.order != expected:
                    problems.append(
                        Problem(
                            code="segment_order_mismatch",
                            path=f"segments[{seg_index}].order",
                            message=(
                                f"segment for shot '{segment.shot_id}' must have order "
                                f"{expected}, got {segment.order}"
                            ),
                        )
                    )
            seen.add(segment.shot_id)
            if segment.order < previous_order:
                problems.append(
                    Problem(
                        code="segments_out_of_order",
                        path=f"segments[{seg_index}].order",
                        message="segments must be listed in ascending order",
                    )
                )
            previous_order = segment.order
        for shot_id, position in expected_order.items():
            if shot_id not in seen:
                problems.append(
                    Problem(
                        code="missing_shot",
                        path="segments",
                        message=f"storyboard is missing shot '{shot_id}' (segment {position})",
                    )
                )

    for seg_index, segment in enumerate(storyboard.segments):
        seg_path = f"segments[{seg_index}]"
        if len(segment.beats) != ruleset.beats_per_segment:
            problems.append(
                Problem(
                    code="beat_count",
                    path=f"{seg_path}.beats",
                    message=(
                        f"segment must have {ruleset.beats_per_segment} beats, "
                        f"got {len(segment.beats)}"
                    ),
                )
            )
        previous_end: int | None = None
        for beat_index, beat in enumerate(segment.beats):
            beat_path = f"{seg_path}.beats[{beat_index}]"
            if beat.order != beat_index + 1:
                problems.append(
                    Problem(
                        code="beat_order",
                        path=f"{beat_path}.order",
                        message=(
                            f"beat order must be {beat_index + 1}, got {beat.order}"
                        ),
                    )
                )
            if beat.end_frame <= beat.start_frame:
                problems.append(
                    Problem(
                        code="timeline_invalid_range",
                        path=beat_path,
                        message=(
                            f"beat end_frame {beat.end_frame} must be greater than "
                            f"start_frame {beat.start_frame}"
                        ),
                    )
                )
            if beat.end_frame > frame_count or beat.start_frame > frame_count:
                problems.append(
                    Problem(
                        code="timeline_out_of_bounds",
                        path=beat_path,
                        message=(
                            f"beat frames {beat.start_frame}-{beat.end_frame} exceed "
                            f"frame_count {frame_count}"
                        ),
                    )
                )
            if beat_index == 0:
                if beat.start_frame != 0:
                    problems.append(
                        Problem(
                            code="timeline_start_not_zero",
                            path=beat_path,
                            message=(
                                f"timeline must start at frame 0, starts at "
                                f"{beat.start_frame}"
                            ),
                        )
                    )
            elif previous_end is not None:
                if beat.start_frame > previous_end:
                    problems.append(
                        Problem(
                            code="timeline_gap",
                            path=beat_path,
                            message=(
                                f"gap between frame {previous_end} and "
                                f"{beat.start_frame}"
                            ),
                        )
                    )
                elif beat.start_frame < previous_end:
                    problems.append(
                        Problem(
                            code="timeline_overlap",
                            path=beat_path,
                            message=(
                                f"beat starts at {beat.start_frame} before previous "
                                f"beat ends at {previous_end}"
                            ),
                        )
                    )
            previous_end = beat.end_frame
        if previous_end is not None and previous_end != frame_count:
            problems.append(
                Problem(
                    code="timeline_end_mismatch",
                    path=f"{seg_path}.beats[{max(len(segment.beats) - 1, 0)}]",
                    message=(
                        f"timeline must end at {frame_count} frames "
                        f"({seconds:g}s at {fps:g} fps), ends at {previous_end}"
                    ),
                )
            )
        total_sentences = sum(
            len(split_sentences(beat.dialogue_en)) for beat in segment.beats
        )
        if total_sentences > ruleset.max_dialogue_per_segment:
            problems.append(
                Problem(
                    code="max_dialogue_per_segment",
                    path=f"{seg_path}.beats",
                    message=(
                        f"segment has {total_sentences} dialogue sentences, maximum is "
                        f"{ruleset.max_dialogue_per_segment}"
                    ),
                )
            )


def _check_beat_text(
    storyboard: Storyboard,
    context: ValidationContext,
    ruleset: RuleSet,
    problems: list[Problem],
) -> None:
    known: dict[str, str] = {}
    for name in context.characters:
        if name.strip():
            known.setdefault(_char_key(name), name.strip())
    for _, _, segment, beat in _iter_beats(storyboard):
        if beat.shot_id is not None and beat.shot_id != segment.shot_id:
            # reported with the segment path below
            pass
        for name in beat.characters:
            known.setdefault(_char_key(name), name.strip())
        if beat.speaker:
            known.setdefault(_char_key(beat.speaker), beat.speaker.strip())

    text_fields = ("action_camera_zh", "dialogue_en", "translation_zh")
    for seg_index, beat_index, segment, beat in _iter_beats(storyboard):
        beat_path = f"segments[{seg_index}].beats[{beat_index}]"
        if beat.shot_id is not None and beat.shot_id != segment.shot_id:
            problems.append(
                Problem(
                    code="beat_shot_mismatch",
                    path=f"{beat_path}.shot_id",
                    message=(
                        f"beat shot_id '{beat.shot_id}' does not match segment "
                        f"shot_id '{segment.shot_id}'"
                    ),
                )
            )

        present = {_char_key(name) for name in beat.characters}
        if beat.speaker and _char_key(beat.speaker) not in present:
            problems.append(
                Problem(
                    code="speaker_not_present",
                    path=f"{beat_path}.speaker",
                    message=(
                        f"speaker '{beat.speaker}' must be listed in beat characters"
                    ),
                )
            )

        for field_name in text_fields:
            text = getattr(beat, field_name)
            if not text:
                continue
            for key, display in known.items():
                if key in present:
                    continue
                if _mentions(text, display):
                    problems.append(
                        Problem(
                            code="character_not_present",
                            path=f"{beat_path}.{field_name}",
                            message=(
                                f"character '{display}' is mentioned in {field_name} "
                                "but is not present in beat characters"
                            ),
                        )
                    )
            for category, terms in ruleset.banned_terms.items():
                for term in terms:
                    if _term_in_text(text, term):
                        problems.append(
                            Problem(
                                code="banned_term",
                                path=f"{beat_path}.{field_name}",
                                message=(
                                    f"banned term '{term}' ({category}) in {field_name}"
                                ),
                            )
                        )


def _check_targets(
    storyboard: Storyboard,
    context: ValidationContext,
    ruleset: RuleSet,
    problems: list[Problem],
) -> None:
    dialogue = _dialogue_sentences(storyboard)
    counts = Counter(normalize_sentence(item) for item in dialogue)

    explicit_source: str | None = None
    if storyboard.target_sentences:
        targets = storyboard.target_sentences
        explicit_source = "script"
    elif context.episode_target_sentences:
        targets = context.episode_target_sentences
        explicit_source = "episode"
    else:
        # No explicit target list: every distinct spoken sentence is a target.
        targets = list(dict.fromkeys(dialogue))

    if explicit_source is not None:
        seen: dict[str, int] = {}
        for index, target in enumerate(targets):
            normalized = normalize_sentence(target)
            if normalized in seen:
                problems.append(
                    Problem(
                        code="duplicate_target_sentence",
                        path=f"target_sentences[{index}]",
                        message=(
                            f"target sentence '{target}' duplicates index "
                            f"{seen[normalized]}"
                        ),
                    )
                )
            else:
                seen[normalized] = index

        if ruleset.dedupe_across_series and context.other_episode_targets:
            foreign: dict[str, list[str]] = {}
            for episode_id, other_targets in context.other_episode_targets.items():
                if episode_id == context.episode_id:
                    continue
                for target in other_targets:
                    normalized = normalize_sentence(target)
                    if normalized:
                        foreign.setdefault(normalized, []).append(episode_id)
            for index, target in enumerate(targets):
                normalized = normalize_sentence(target)
                if normalized in foreign:
                    others = sorted(set(foreign[normalized]))
                    problems.append(
                        Problem(
                            code="duplicate_target_cross_episode",
                            path=f"target_sentences[{index}]",
                            message=(
                                f"target sentence '{target}' is already used in "
                                f"episode(s): {', '.join(others)}"
                            ),
                        )
                    )

    for index, target in enumerate(targets):
        normalized = normalize_sentence(target)
        occurrences = counts.get(normalized, 0)
        if occurrences < ruleset.min_target_occurrences:
            path = (
                f"target_sentences[{index}]"
                if explicit_source is not None
                else "segments"
            )
            problems.append(
                Problem(
                    code="target_min_occurrences",
                    path=path,
                    message=(
                        f"target sentence '{target}' appears {occurrences} time(s), "
                        f"minimum is {ruleset.min_target_occurrences}"
                    ),
                )
            )


def validate_storyboard(
    storyboard: Storyboard,
    context: ValidationContext | None = None,
    ruleset: RuleSet | None = None,
) -> list[Problem]:
    """Pure rule validation. Never touches the database or network."""
    context = context or ValidationContext()
    ruleset = ruleset or RULESETS[DEFAULT_RULE_SET_VERSION]
    problems: list[Problem] = []
    _check_segments_and_timeline(storyboard, context, ruleset, problems)
    _check_beat_text(storyboard, context, ruleset, problems)
    _check_targets(storyboard, context, ruleset, problems)
    return problems
