from __future__ import annotations

import pytest
from test_pipeline_support import make_valid_storyboard

from app.pipeline.models import RuleSet, Storyboard
from app.pipeline.rules import (
    RULESETS,
    ShotRef,
    ValidationContext,
    normalize_sentence,
    split_sentences,
    validate_storyboard,
)


def base_script() -> Storyboard:
    return make_valid_storyboard(
        ["shot-01"], targets=("Hello, Ollie!",), characters=("ollie", "pinch")
    )


def ctx(**overrides) -> ValidationContext:
    values = {
        "series_id": "s1",
        "episode_id": "EP01",
        "frame_count": 294,
        "fps": 24,
        "shots": None,
        "characters": ["ollie", "pinch"],
    }
    values.update(overrides)
    return ValidationContext(**values)


def codes(problems) -> set[str]:
    return {problem.code for problem in problems}


def test_valid_storyboard_has_no_problems():
    script = base_script()
    assert validate_storyboard(script, ctx(), RULESETS["2026-11"]) == []
    # 294 frames at 24 fps = 12.25 seconds.
    assert round(294 / 24, 6) == 12.25
    assert script.segments[0].beats[-1].end_frame == 294


def test_duplicate_target_sentence_within_episode():
    script = base_script()
    script = script.model_copy(deep=True)
    script.target_sentences = ["Hello, Ollie!", "hello, ollie"]
    problems = validate_storyboard(script, ctx())
    assert "duplicate_target_sentence" in codes(problems)
    assert any(p.path == "target_sentences[1]" for p in problems)


def test_duplicate_target_sentence_cross_episode():
    script = base_script()
    problems = validate_storyboard(
        script,
        ctx(other_episode_targets={"EP00": ["hello, ollie"]}),
    )
    assert codes(problems) == {"duplicate_target_cross_episode"}
    assert "EP00" in problems[0].message
    # Same episode id listed in context must not flag itself.
    assert (
        validate_storyboard(
            script, ctx(other_episode_targets={"EP01": ["Hello, Ollie!"]})
        )
        == []
    )


def test_target_min_occurrences():
    script = base_script()
    script.target_sentences = ["Hello, Ollie!", "Good job!"]
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"target_min_occurrences"}
    assert problems[0].path == "target_sentences[1]"
    assert "Good job!" in problems[0].message


def test_target_min_occurrences_derived_from_dialogue():
    script = base_script()
    script = script.model_copy(deep=True)
    script.target_sentences = []
    assert validate_storyboard(script, ctx()) == []
    script.segments[0].beats[1].dialogue_en = "Good job!"
    problems = validate_storyboard(script, ctx())
    assert "target_min_occurrences" in codes(problems)
    assert any("Good job" in p.message for p in problems)


@pytest.mark.parametrize(
    ("category", "term", "field", "text"),
    [
        ("species", "rabbit", "dialogue_en", "Look at the rabbit."),
        ("mirror", "鏡子", "action_camera_zh", "鏡子反光。"),
        ("rotation", "旋轉", "translation_zh", "畫面旋轉。"),
        ("closeup", "特寫", "action_camera_zh", "特寫鏡頭。"),
        ("text_signage", "招牌", "translation_zh", "門口招牌。"),
        ("species", "rabbit", "action_camera_zh", "A rabbit appears."),
    ],
)
def test_banned_terms(category, term, field, text):
    script = base_script()
    script = script.model_copy(deep=True)
    setattr(script.segments[0].beats[1], field, text)
    problems = validate_storyboard(script, ctx())
    banned = [p for p in problems if p.code == "banned_term"]
    assert banned, problems
    assert any(category in p.message and term in p.message for p in banned)
    assert all(
        p.path == f"segments[0].beats[1].{field}" for p in banned
    )


def test_word_boundary_avoids_false_positive():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].action_camera_zh = "catkin design signal"
    # "cat" inside catkin, "sign" inside design/signal must not match.
    problems = validate_storyboard(script, ctx())
    assert "banned_term" not in codes(problems)


def test_max_dialogue_per_segment():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].dialogue_en = "Hello, Ollie! Hello, Ollie!"
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"max_dialogue_per_segment"}
    assert "4" in problems[0].message


def test_character_must_be_present_to_be_mentioned():
    script = base_script()
    script = script.model_copy(deep=True)
    segment = script.segments[0]
    segment.beats[0].characters = ["ollie"]
    segment.beats[0].speaker = "ollie"
    segment.beats[0].action_camera_zh = ""
    segment.beats[1].characters = ["ollie"]
    segment.beats[1].action_camera_zh = "pinch 站在旁邊。"
    segment.beats[1].dialogue_en = ""
    segment.beats[2].characters = ["ollie"]
    segment.beats[2].speaker = "ollie"
    segment.beats[2].action_camera_zh = ""
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"character_not_present"}
    assert problems[0].path == "segments[0].beats[1].action_camera_zh"
    assert "pinch" in problems[0].message


def test_speaker_must_be_present():
    script = base_script()
    script = script.model_copy(deep=True)
    beat = script.segments[0].beats[0]
    beat.characters = ["pinch"]
    beat.speaker = "ollie"
    beat.action_camera_zh = ""
    beat.dialogue_en = "Hello!"
    script.target_sentences = ["Hello!"]
    script.segments[0].beats[2].dialogue_en = "Hello!"
    problems = validate_storyboard(script, ctx())
    assert "speaker_not_present" in codes(problems)
    assert any(p.path == "segments[0].beats[0].speaker" for p in problems)


def test_timeline_gap():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].start_frame = 100
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"timeline_gap"}
    assert "98" in problems[0].message


def test_timeline_overlap():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].start_frame = 90
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"timeline_overlap"}


def test_timeline_start_not_zero():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[0].start_frame = 4
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"timeline_start_not_zero"}


def test_timeline_end_mismatch_mentions_12_25s():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[2].end_frame = 290
    problems = validate_storyboard(script, ctx())
    assert codes(problems) == {"timeline_end_mismatch"}
    assert "294" in problems[0].message and "12.25" in problems[0].message


def test_timeline_invalid_range_and_out_of_bounds():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].end_frame = 90
    assert "timeline_invalid_range" in codes(validate_storyboard(script, ctx()))
    script = base_script().model_copy(deep=True)
    script.segments[0].beats[2].end_frame = 300
    problems = validate_storyboard(script, ctx())
    assert "timeline_out_of_bounds" in codes(problems)
    assert "timeline_end_mismatch" in codes(problems)


def test_beat_count_and_order():
    script = base_script()
    script.segments[0].beats = [
        script.segments[0].beats[0],
        script.segments[0].beats[2],
    ]
    problems = validate_storyboard(script, ctx())
    assert "beat_count" in codes(problems)
    assert "timeline_end_mismatch" not in codes(problems)

    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[0].order = 2
    script.segments[0].beats[1].order = 1
    problems = validate_storyboard(script, ctx())
    assert "beat_order" in codes(problems)


def test_shot_coverage_and_orders():
    script = make_valid_storyboard(
        ["shot-01", "shot-02"],
        targets=("Hello, Ollie!",),
        characters=("ollie", "pinch"),
    )
    shots = [ShotRef("shot-01", 1), ShotRef("shot-02", 2)]
    assert validate_storyboard(script, ctx(shots=shots)) == []

    partial = make_valid_storyboard(
        ["shot-01"], targets=("Hello, Ollie!",), characters=("ollie", "pinch")
    )
    assert "missing_shot" in codes(
        validate_storyboard(partial, ctx(shots=shots))
    )

    bad = script.model_copy(deep=True)
    bad.segments[0].order = 2
    bad.segments[1].order = 1
    bad.segments.reverse()
    problems = validate_storyboard(bad, ctx(shots=shots))
    assert "segment_order_mismatch" in codes(problems)

    unknown = script.model_copy(deep=True)
    unknown.segments[1].shot_id = "shot-99"
    problems = validate_storyboard(unknown, ctx(shots=shots))
    assert "unknown_shot" in codes(problems)
    assert "missing_shot" in codes(problems)

    duplicate = script.model_copy(deep=True)
    duplicate.segments[1].shot_id = "shot-01"
    assert "duplicate_shot" in codes(
        validate_storyboard(duplicate, ctx(shots=shots))
    )


def test_beat_shot_id_must_match_segment():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[0].shot_id = "other-shot"
    assert "beat_shot_mismatch" in codes(validate_storyboard(script, ctx()))


def test_versioned_rulesets():
    script = base_script()
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].action_camera_zh = "ollie and pinch slow motion"
    assert "banned_term" not in codes(
        validate_storyboard(script, ctx(), RULESETS["2026-11"])
    )
    problems = validate_storyboard(script, ctx(), RULESETS["2026-12"])
    assert "banned_term" in codes(problems)
    assert any("motion_effects" in p.message for p in problems)

    strict = RuleSet(
        version="custom",
        min_target_occurrences=3,
        banned_terms={},
    )
    assert "target_min_occurrences" in codes(
        validate_storyboard(base_script(), ctx(), strict)
    )


def test_sentence_helpers():
    assert normalize_sentence("  Hello,   Ollie!  ") == "hello, ollie"
    assert normalize_sentence("HELLO, OLLIE???") == "hello, ollie"
    assert split_sentences("Hello, Ollie! Good job? Yes.") == [
        "Hello, Ollie",
        "Good job",
        "Yes",
    ]
    assert split_sentences("") == []
    assert split_sentences("...") == []
