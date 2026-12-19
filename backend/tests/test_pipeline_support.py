"""Shared builders for pipeline tests (no fixtures, imported explicitly)."""

from __future__ import annotations

from app.pipeline.generator import DeterministicStoryboardGenerator
from app.pipeline.models import Beat, Segment, Storyboard


def spread_slots(needed: int, total: int) -> list[int]:
    if needed <= 0:
        return []
    slots = []
    for index in range(needed):
        slot = min(int((index + 0.5) * total / needed), total - 1)
        while slot in slots and slot < total - 1:
            slot += 1
        slots.append(slot)
    return slots


def make_valid_storyboard(
    shot_ids: list[str],
    *,
    targets: tuple[str, ...] = ("Hello, Ollie!", "Good job!"),
    characters: tuple[str, ...] = ("ollie", "pinch"),
    frame_count: int = 294,
    beats_per_segment: int = 3,
    repeat: int = 2,
    scenes: tuple[str, ...] = ("教室",),
) -> Storyboard:
    needed: list[str] = []
    for _ in range(repeat):
        needed.extend(targets)
    total_beats = len(shot_ids) * beats_per_segment
    slots = spread_slots(len(needed), total_beats)
    dialogue_by_slot = dict(zip(slots, needed, strict=False))
    segments: list[Segment] = []
    flat = 0
    for position, shot_id in enumerate(shot_ids, start=1):
        scene = scenes[(position - 1) % len(scenes)]
        beats: list[Beat] = []
        for beat_index in range(beats_per_segment):
            start = (beat_index * frame_count) // beats_per_segment
            end = ((beat_index + 1) * frame_count) // beats_per_segment
            dialogue = dialogue_by_slot.get(flat, "")
            speaker = characters[flat % len(characters)] if dialogue else None
            beats.append(
                Beat(
                    order=beat_index + 1,
                    start_frame=start,
                    end_frame=end,
                    characters=list(characters),
                    action_camera_zh=(
                        f"第{position}段第{beat_index + 1}拍，場景：{scene}。"
                        f"{'、'.join(characters)} 在場，中景固定鏡位，動作自然連貫。"
                    ),
                    dialogue_en=dialogue,
                    speaker=speaker,
                    translation_zh=f"第{flat + 1}拍繁中釋義。" if dialogue else "",
                )
            )
            flat += 1
        segments.append(Segment(shot_id=shot_id, order=position, beats=beats))
    return Storyboard(target_sentences=list(targets), segments=segments)


class ScriptedGenerator:
    """Test adapter returning scripted candidates and recording feedback."""

    name = "scripted-fake"
    model = "scripted-v0"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[int, list[str]]] = []

    def generate(self, request, *, attempt, feedback):
        self.calls.append((attempt, [problem.code for problem in feedback]))
        response = self.responses[min(attempt - 1, len(self.responses) - 1)]
        if callable(response):
            return response(request, attempt, feedback)
        return response


def broken_timeline_candidate(request, attempt=1, feedback=None):
    script = make_valid_storyboard(
        [shot.shot_id for shot in request.shots],
        targets=tuple(request.target_sentences),
        characters=tuple(request.characters),
    )
    script = script.model_copy(deep=True)
    script.segments[0].beats[1].start_frame = 100
    return script


def good_candidate(request, attempt=1, feedback=None):
    return DeterministicStoryboardGenerator().generate(
        request, attempt=attempt, feedback=feedback or []
    )
