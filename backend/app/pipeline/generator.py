"""Injectable storyboard generator protocol, deterministic fake and retry loop."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import ValidationError

from .models import (
    Beat,
    GenerateAttempt,
    GenerationRequest,
    Problem,
    RuleSet,
    Segment,
    Storyboard,
)
from .rules import ValidationContext, validate_storyboard


class GeneratorError(RuntimeError):
    """Raised by generator adapters when they cannot produce a storyboard."""


@runtime_checkable
class StoryboardGenerator(Protocol):
    name: str

    def generate(
        self,
        request: GenerationRequest,
        *,
        attempt: int,
        feedback: list[Problem],
    ) -> Storyboard | dict[str, Any]: ...


@dataclass
class GenerationResult:
    status: str
    script: Storyboard | None
    problems: list[Problem] = field(default_factory=list)
    attempts: list[GenerateAttempt] = field(default_factory=list)
    generator: str = ""


def _spread_slots(needed: int, total: int) -> list[int]:
    if needed <= 0:
        return []
    if needed > total:
        raise GeneratorError(
            f"not enough beats for {needed} dialogue lines (only {total} beats)"
        )
    slots: list[int] = []
    for index in range(needed):
        slot = int((index + 0.5) * total / needed)
        slots.append(min(slot, total - 1))
    # Guard against duplicate slots for pathological inputs.
    unique: list[int] = []
    for slot in slots:
        while slot in unique and slot < total - 1:
            slot += 1
        while slot in unique and slot > 0:
            slot -= 1
        unique.append(slot)
    return unique


class DeterministicStoryboardGenerator:
    """Deterministic fake adapter used until a real local LLM adapter is wired in.

    It accepts an outline / target English sentences / characters / scenes and
    produces a complete, rule-valid storyboard without any network call.
    """

    name = "deterministic-fake"
    model = "fake-storyboard-v1"

    def generate(
        self,
        request: GenerationRequest,
        *,
        attempt: int = 1,
        feedback: list[Problem] | None = None,
    ) -> Storyboard:
        del attempt, feedback
        targets = [target.strip() for target in request.target_sentences if target.strip()]
        if not targets:
            raise GeneratorError("target_sentences is required")
        if not request.shots:
            raise GeneratorError("at least one shot is required")
        characters = list(request.characters) or ["ollie"]
        scenes = list(request.scenes) or ["教室"]
        beats_per_segment = request.beats_per_segment
        shots = sorted(request.shots, key=lambda shot: shot.position)
        total_beats = len(shots) * beats_per_segment

        needed: list[str] = []
        for _ in range(max(1, request.min_target_occurrences)):
            needed.extend(targets)
        slots = _spread_slots(len(needed), total_beats)
        dialogue_by_slot = dict(zip(slots, needed, strict=False))

        segments: list[Segment] = []
        flat_index = 0
        for shot_index, shot in enumerate(shots):
            scene = scenes[shot_index % len(scenes)]
            beats: list[Beat] = []
            for beat_index in range(beats_per_segment):
                start = (beat_index * request.frame_count) // beats_per_segment
                end = ((beat_index + 1) * request.frame_count) // beats_per_segment
                dialogue = dialogue_by_slot.get(flat_index, "")
                speaker = (
                    characters[flat_index % len(characters)] if dialogue else None
                )
                action = (
                    f"第{shot.position}段第{beat_index + 1}拍，場景：{scene}。"
                    f"{'、'.join(characters)} 在場，中景固定鏡位，動作自然連貫。"
                )
                translation = f"第{flat_index + 1}拍繁中釋義。" if dialogue else ""
                beats.append(
                    Beat(
                        order=beat_index + 1,
                        start_frame=start,
                        end_frame=end,
                        characters=list(characters),
                        action_camera_zh=action,
                        dialogue_en=dialogue,
                        speaker=speaker,
                        translation_zh=translation,
                    )
                )
                flat_index += 1
            segments.append(
                Segment(shot_id=shot.shot_id, order=shot.position, beats=beats)
            )
        return Storyboard(target_sentences=targets, segments=segments)


def _validation_error_problems(exc: ValidationError) -> list[Problem]:
    problems: list[Problem] = []
    for error in exc.errors():
        path = ".".join(str(part) for part in error.get("loc", ()))
        problems.append(
            Problem(
                code="invalid_storyboard",
                path=path,
                message=str(error.get("msg", "invalid storyboard payload")),
            )
        )
    return problems


def generate_with_retries(
    generator: StoryboardGenerator,
    request: GenerationRequest,
    *,
    context: ValidationContext,
    ruleset: RuleSet,
    max_retries: int = 2,
) -> GenerationResult:
    """Call the generator, feeding validation errors back, up to 1+max_retries times."""
    feedback: list[Problem] = []
    attempts: list[GenerateAttempt] = []
    for attempt in range(1, max_retries + 2):
        try:
            candidate = generator.generate(
                request, attempt=attempt, feedback=list(feedback)
            )
        except Exception as exc:  # adapter/network failures must become feedback
            problems = [
                Problem(
                    code="generator_error",
                    path="",
                    message=str(exc) or type(exc).__name__,
                )
            ]
            feedback = problems
            attempts.append(
                GenerateAttempt(
                    attempt=attempt,
                    ok=False,
                    problem_codes=[problem.code for problem in problems],
                )
            )
            continue
        try:
            script = (
                candidate
                if isinstance(candidate, Storyboard)
                else Storyboard.model_validate(candidate)
            )
        except ValidationError as exc:
            problems = _validation_error_problems(exc)
            feedback = problems
            attempts.append(
                GenerateAttempt(
                    attempt=attempt,
                    ok=False,
                    problem_codes=sorted({problem.code for problem in problems}),
                )
            )
            continue
        problems = validate_storyboard(script, context, ruleset)
        errors = [problem for problem in problems if problem.severity == "error"]
        attempts.append(
            GenerateAttempt(
                attempt=attempt,
                ok=not errors,
                problem_codes=sorted({problem.code for problem in errors}),
            )
        )
        if not errors:
            return GenerationResult(
                status="accepted",
                script=script,
                problems=problems,
                attempts=attempts,
                generator=getattr(generator, "name", type(generator).__name__),
            )
        feedback = problems
    return GenerationResult(
        status="rejected",
        script=None,
        problems=feedback,
        attempts=attempts,
        generator=getattr(generator, "name", type(generator).__name__),
    )
