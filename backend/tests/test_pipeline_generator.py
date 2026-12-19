from __future__ import annotations

import sqlite3

import pytest
from pydantic import ValidationError
from test_pipeline_support import make_valid_storyboard

from app.core.db import Database
from app.pipeline.diff import diff_json, diff_scripts
from app.pipeline.generator import (
    DeterministicStoryboardGenerator,
    GeneratorError,
    generate_with_retries,
)
from app.pipeline.migrations import ensure_schema
from app.pipeline.models import (
    Beat,
    GenerationRequest,
    PromptTaskCreate,
    ShotBrief,
    Storyboard,
)
from app.pipeline.prompt_tasks import build_work_order, music_instruction
from app.pipeline.rules import (
    RULESETS,
    ShotRef,
    ValidationContext,
    validate_storyboard,
)


def make_request(**overrides) -> GenerationRequest:
    values = {
        "series_id": "s1",
        "episode_id": "EP01",
        "outline": "Ollie and Pinch greet each other in class.",
        "target_sentences": ["Hello, Ollie!", "Good job!"],
        "characters": ["ollie", "pinch"],
        "scenes": ["教室", "公園"],
        "shots": [ShotBrief(shot_id=f"EP01-{i:02d}", position=i) for i in range(1, 10)],
        "frame_count": 294,
        "fps": 24,
        "beats_per_segment": 3,
        "min_target_occurrences": 2,
    }
    values.update(overrides)
    return GenerationRequest(**values)


def make_context(request: GenerationRequest) -> ValidationContext:
    return ValidationContext(
        series_id=request.series_id,
        episode_id=request.episode_id,
        frame_count=request.frame_count,
        fps=request.fps,
        shots=[
            ShotRef(id=shot.shot_id, position=shot.position)
            for shot in request.shots
        ],
        characters=list(request.characters),
    )


def test_beat_and_storyboard_model_validation():
    beat = Beat(order=1, start_frame=0, end_frame=98, speaker="  ")
    assert beat.speaker is None
    with pytest.raises(ValidationError):
        Beat(order=1, start_frame=0, end_frame=98, unknown_field=1)
    with pytest.raises(ValidationError):
        Beat(order=0, start_frame=-1, end_frame=98)
    with pytest.raises(ValidationError):
        Storyboard(target_sentences=["   "], segments=[])
    # Timeline discontinuity is a rule problem, not a Pydantic error.
    beat = Beat(order=1, start_frame=0, end_frame=100)
    assert beat.end_frame == 100


def test_deterministic_generator_produces_valid_storyboard():
    request = make_request()
    context = make_context(request)
    generator = DeterministicStoryboardGenerator()
    script = generator.generate(request, attempt=1, feedback=[])
    assert len(script.segments) == 9
    assert all(len(segment.beats) == 3 for segment in script.segments)
    assert script.segments[-1].beats[-1].end_frame == 294
    assert validate_storyboard(script, context, RULESETS["2026-11"]) == []
    dialogues = [
        beat.dialogue_en
        for segment in script.segments
        for beat in segment.beats
        if beat.dialogue_en
    ]
    assert dialogues.count("Hello, Ollie!") == 2
    assert dialogues.count("Good job!") == 2
    result = generate_with_retries(
        generator,
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "accepted"
    assert len(result.attempts) == 1 and result.attempts[0].ok
    assert result.generator == "deterministic-fake"


def test_generate_rejects_banned_target_after_two_retries():
    request = make_request(target_sentences=["Look at the mirror."])
    context = make_context(request)
    result = generate_with_retries(
        DeterministicStoryboardGenerator(),
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "rejected"
    assert result.script is None
    assert len(result.attempts) == 3
    assert all(not attempt.ok for attempt in result.attempts)
    assert "banned_term" in {p.code for p in result.problems}
    assert all(
        "banned_term" in attempt.problem_codes for attempt in result.attempts
    )


class ScriptedGenerator:
    name = "scripted-fake"
    model = "scripted-v0"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[int, list[str], list[str]]] = []

    def generate(self, request, *, attempt, feedback):
        self.calls.append(
            (attempt, [p.code for p in feedback], [p.message for p in feedback])
        )
        response = self.responses[min(attempt - 1, len(self.responses) - 1)]
        if callable(response):
            return response(request, attempt, feedback)
        return response


def broken_timeline(request, attempt, feedback):
    script = make_valid_storyboard(
        [shot.shot_id for shot in request.shots],
        targets=tuple(request.target_sentences),
        characters=tuple(request.characters),
    )
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].start_frame = 100
    return script


def good_script(request, attempt, feedback):
    return DeterministicStoryboardGenerator().generate(
        request, attempt=attempt, feedback=feedback
    )


def test_generate_retries_twice_with_feedback_then_succeeds():
    request = make_request()
    context = make_context(request)
    generator = ScriptedGenerator(
        [broken_timeline, broken_timeline, good_script]
    )
    result = generate_with_retries(
        generator,
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "accepted"
    assert len(result.attempts) == 3
    assert [attempt.ok for attempt in result.attempts] == [False, False, True]
    assert "timeline_gap" in result.attempts[0].problem_codes
    # Errors from the previous attempt are passed back to the generator.
    assert generator.calls[0][1] == []
    assert "timeline_gap" in generator.calls[1][1]
    assert "timeline_gap" in generator.calls[2][1]


def test_generate_retries_generator_errors_then_rejects():
    request = make_request()
    context = make_context(request)

    def fail(request, attempt, feedback):
        raise GeneratorError(f"backend unavailable (attempt {attempt})")

    generator = ScriptedGenerator([fail])
    result = generate_with_retries(
        generator,
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "rejected"
    assert len(result.attempts) == 3
    assert {p.code for p in result.problems} == {"generator_error"}
    assert len(generator.calls) == 3


def test_generate_handles_invalid_dict_payload():
    request = make_request()
    context = make_context(request)
    generator = ScriptedGenerator([{"segments": [{"shot_id": "bad id!"}]}])
    result = generate_with_retries(
        generator,
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "rejected"
    assert len(result.attempts) == 3
    assert "invalid_storyboard" in {p.code for p in result.problems}


def test_generate_handles_dict_candidate_success():
    request = make_request()
    context = make_context(request)

    def good_dict(request, attempt, feedback):
        return DeterministicStoryboardGenerator().generate(
            request, attempt=attempt, feedback=feedback
        ).model_dump(mode="json")

    generator = ScriptedGenerator([good_dict])
    result = generate_with_retries(
        generator,
        request,
        context=context,
        ruleset=RULESETS["2026-11"],
        max_retries=2,
    )
    assert result.status == "accepted"
    assert isinstance(result.script, Storyboard)


def test_diff_helpers():
    before = make_valid_storyboard(
        ["shot-01"], targets=("Hello, Ollie!",), characters=("ollie", "pinch")
    ).model_dump(mode="json")
    after = make_valid_storyboard(
        ["shot-01"], targets=("Hello, Ollie!",), characters=("ollie", "pinch")
    ).model_dump(mode="json")
    after["segments"][0]["beats"][0]["action_camera_zh"] = "新的動作"
    after["segments"][0]["beats"][0]["dialogue_en"] = "Hello, Ollie! Good job!"
    changes = diff_scripts(before, after)
    paths = {change["path"]: change for change in changes}
    assert paths["segments[0].beats[0].action_camera_zh"]["op"] == "replace"
    assert (
        paths["segments[0].beats[0].dialogue_en"]["after"]
        == "Hello, Ollie! Good job!"
    )
    assert diff_scripts(before, before) == []
    changes = diff_json({"a": 1, "b": [1, 2]}, {"a": 1, "b": [1, 2, 3], "c": 4})
    assert {c["path"]: c["op"] for c in changes} == {
        "b[2]": "add",
        "c": "add",
    }


def test_prompt_work_order_fields_and_audio_policy():
    script = make_valid_storyboard(
        ["shot-01"], targets=("Hello, Ollie!",), characters=("ollie", "pinch")
    )
    segment = script.segments[0]
    series = {
        "id": "s1",
        "frame_count": 294,
        "fps": 24.0,
        "audio_policy": "native",
    }
    episode = {"id": "EP01"}
    shot = {"id": "shot-01", "position": 1, "mode": "I2VA"}
    payload, validation_spec = build_work_order(
        series=series,
        episode=episode,
        shot=shot,
        segment=segment,
        script_version=1,
        ruleset=RULESETS["2026-11"],
        prompt_type="video",
    )
    assert payload["rules"]["required_source"] == "h3-prompt-writing"
    assert payload["rules"]["required_skill_version"] == "2026-11"
    assert payload["rules"]["trigger"] == "3dsrx"
    assert payload["rules"]["fields"] == [
        "integrated_multimodal_description",
        "overall_soundscape",
        "non_diegetic_music",
    ]
    assert payload["rules"]["timeline_end_frame"] == 294
    assert payload["rules"]["timeline_end_seconds"] == 12.25
    assert payload["rules"]["music_instruction"] == "low volume under the dialogue"
    assert payload["provenance"] == {
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": None,
        "signature": None,
    }
    requirements = validation_spec["requirements"]
    assert requirements["source"] == "h3-prompt-writing"
    assert requirements["timeline_end_frame"] == 294
    assert requirements["timeline_end_seconds"] == 12.25
    assert requirements["skill_version"] == "2026-11"
    assert requirements["dialogue_lines"].count("Hello, Ollie!") == 2
    assert payload["timeline"]["end_frame"] == 294
    assert payload["timeline"]["seconds"] == 12.25

    off_payload, _ = build_work_order(
        series={**series, "audio_policy": "native_music_off"},
        episode=episode,
        shot=shot,
        segment=segment,
        script_version=1,
        ruleset=RULESETS["2026-11"],
        prompt_type="video",
    )
    assert off_payload["rules"]["music_instruction"] == "no music"
    assert music_instruction("external_dub") == "low volume under the dialogue"
    assert music_instruction("native") == "low volume under the dialogue"


def test_prompt_task_create_normalizes_shot_ids():
    payload = PromptTaskCreate(shot_ids=["shot-01"])
    assert payload.shot_ids == ["shot-01"]
    with pytest.raises(ValidationError):
        PromptTaskCreate(shot_ids=["bad id"])
    with pytest.raises(ValidationError):
        PromptTaskCreate(type="audio")


def test_ensure_schema_is_idempotent(tmp_path):
    store = Database(tmp_path / "studio.db")
    store.init()
    with store.write() as conn:
        ensure_schema(conn)
        ensure_schema(conn)
        series_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(series)")
        }
        assert {
            "aspect",
            "style_lora",
            "rule_set_version",
            "segment_count",
            "characters_json",
            "version",
        } <= series_columns
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "script_version" in tables
        migrations = [
            row[0] for row in conn.execute("SELECT name FROM migrations")
        ]
        assert migrations == ["0001_initial.sql"]
        prompt_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(prompt_task)")
        }
        assert "payload_json" in prompt_columns
    with store.connect() as conn:
        assert isinstance(conn, sqlite3.Connection)
