"""Injectable H3 prompt writers for one-click production.

The default implementation is deterministic and fully local: it turns the
prompt-task work order (storyboard beats, characters, timeline, mode and
``audio_policy`` rules) into a three-section H3 prompt containing the
``3dsrx`` trigger word, beat timecodes ending at the shot timeline length and
the ``native_music_off`` / ``external_dub`` audio instructions.

Produce accepts any object implementing :class:`PromptWriter` through
``app.state.production_prompt_writer`` (the object only has to expose
``write_prompt(request) -> PromptDraft | str | mapping``). Writers never get
DB / network access from this module; the orchestrator persists the returned
draft through the normal core prompt-task claim/heartbeat/submit flow.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class PromptDraft:
    """One prompt writer result."""

    prompt: str
    provider: str | None = None
    model: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class PromptWriter(Protocol):
    """Protocol implemented by local/fake/LLM prompt writers."""

    name: str

    def write_prompt(self, request: Mapping[str, Any]) -> PromptDraft | str | Mapping[str, Any]:
        ...


def _seconds_text(value: float) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _beat_range(beat: Mapping[str, Any], fps: float) -> tuple[float, float]:
    fps = fps or 24.0
    start = float(beat.get("start_frame") or 0) / fps
    end = float(beat.get("end_frame") or 0) / fps
    return start, end


class DeterministicPromptWriter:
    """Local deterministic writer; no network, model or GPU required."""

    name = "deterministic-local"
    provider = "local-deterministic"
    model = "t3dsrx-h3-prompt-v1"

    def write_prompt(
        self, request: Mapping[str, Any]
    ) -> PromptDraft:
        payload = dict(request.get("payload") or {})
        rules = dict(payload.get("rules") or {})
        timeline = dict(payload.get("timeline") or {})
        beats = list(payload.get("beats") or [])
        characters = list(payload.get("characters") or [])
        audio_policy = str(
            request.get("audio_policy")
            or payload.get("audio_policy")
            or rules.get("audio_policy")
            or "native"
        )
        trigger = str(rules.get("trigger") or request.get("trigger") or "3dsrx")
        fps = float(payload.get("fps") or request.get("fps") or 24.0)
        seconds = float(
            payload.get("seconds")
            or request.get("seconds")
            or timeline.get("seconds")
            or (float(payload.get("frame_count") or 294) / fps)
        )
        position = payload.get("shot_position") or request.get("shot_position") or 1
        mode = payload.get("mode") or request.get("mode") or "I2VA"
        first_frame = payload.get("first_frame_description") or request.get(
            "first_frame_description"
        )
        music_instruction = str(
            rules.get("music_instruction")
            or request.get("music_instruction")
            or ("no music" if audio_policy == "native_music_off" else "low volume under the dialogue")
        )

        cast = ", ".join(str(item) for item in characters) or "the main characters"
        beat_lines: list[str] = []
        dialogue_lines: list[str] = []
        for index, raw in enumerate(beats):
            beat = dict(raw or {})
            start, end = _beat_range(beat, fps)
            action = str(beat.get("action_camera_zh") or "").strip()
            if not action:
                action = f"beat {index + 1} stage business continues naturally."
            beat_chars = [str(item) for item in (beat.get("characters") or characters)]
            speaker = beat.get("speaker")
            dialogue = str(beat.get("dialogue_en") or "").strip()
            window = f"{_seconds_text(start)}-{_seconds_text(end)}s"
            if dialogue:
                who = str(speaker or (beat_chars[0] if beat_chars else cast))
                quote = f'{who} says "{dialogue}"'
                dialogue_lines.append(quote)
                beat_lines.append(f"{window}: {action} {quote}. {', '.join(beat_chars)} on screen.")
            else:
                beat_lines.append(f"{window}: {action} {', '.join(beat_chars)} on screen.")
        timeline_line = (
            f"Timeline: 0-{_seconds_text(seconds)}s, "
            f"{len(beats) or 1} beats, "
            f"{float(payload.get('fps') or fps):g} fps, mode {mode}, shot {position}."
        )
        lines = [
            "integrated_multimodal_description:",
            f"{trigger}, {cast} perform shot {position} in {mode} mode with a coherent 3D storybook look.",
        ]
        if first_frame:
            lines.append(f"First frame reference: {str(first_frame).strip()}")
        lines.extend(beat_lines)
        lines.append(timeline_line)
        if dialogue_lines:
            lines.append("Spoken lines (script verbatim): " + " | ".join(dialogue_lines))
        if audio_policy == "external_dub":
            lines.append(
                "Dialogue is supplied by the external dub audio path (--audio <path>); "
                "keep mouths and gestures aligned with the external spoken lines and do not bake new dialogue."
            )

        lines.append("")
        if audio_policy == "external_dub":
            lines.append(
                "overall_soundscape: clean ambient room tone and footsteps only; "
                "the external dub path supplies the dialogue; no music."
            )
        else:
            lines.append(
                "overall_soundscape: natural ambience, footsteps and character voices; "
                f"dialogue follows the script lines above{' and no music' if audio_policy == 'native_music_off' else ''}."
            )
        lines.append("")
        if audio_policy == "native_music_off":
            lines.append("non_diegetic_music: no music.")
        elif audio_policy == "external_dub":
            lines.append("non_diegetic_music: low volume under the dialogue.")
        else:
            lines.append(
                f"non_diegetic_music: {music_instruction if music_instruction else 'low volume under the dialogue'}."
            )
        prompt = "\n".join(lines).strip() + "\n"
        return PromptDraft(
            prompt=prompt,
            provider=self.provider,
            model=self.model,
            metadata={
                "writer": self.name,
                "audio_policy": audio_policy,
                "trigger": trigger,
                "beats": len(beats),
            },
        )


def coerce_draft(value: Any) -> PromptDraft:
    """Normalise a writer return value into a :class:`PromptDraft`."""

    if isinstance(value, PromptDraft):
        return value
    if isinstance(value, str):
        return PromptDraft(prompt=value)
    if isinstance(value, Mapping):
        prompt = value.get("prompt", value.get("text"))
        if not isinstance(prompt, str):
            raise ValueError("writer mapping must include a string 'prompt' or 'text'")
        provider = value.get("provider")
        model = value.get("model")
        metadata = value.get("metadata")
        return PromptDraft(
            prompt=prompt,
            provider=str(provider) if isinstance(provider, str) and provider else None,
            model=str(model) if isinstance(model, str) and model else None,
            metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
        )
    prompt = getattr(value, "prompt", None)
    if isinstance(prompt, str):
        provider = getattr(value, "provider", None)
        model = getattr(value, "model", None)
        return PromptDraft(
            prompt=prompt,
            provider=str(provider) if isinstance(provider, str) and provider else None,
            model=str(model) if isinstance(model, str) and model else None,
        )
    raise TypeError("prompt writer must return PromptDraft, string or mapping")


def writer_identity(writer: Any) -> dict[str, Any]:
    return {
        "name": str(getattr(writer, "name", type(writer).__name__)),
        "provider": getattr(writer, "provider", None),
        "model": getattr(writer, "model", None),
    }


__all__ = [
    "DeterministicPromptWriter",
    "PromptDraft",
    "PromptWriter",
    "coerce_draft",
    "writer_identity",
]
