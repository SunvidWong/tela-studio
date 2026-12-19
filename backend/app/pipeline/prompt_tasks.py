"""Prompt-task work orders built from an episode storyboard.

Repository/wrapper around the core ``prompt_task`` table. Core claim/submit
routes keep working because the extra work-order payload lives in the
``payload_json`` column added by ``pipeline.migrations`` (ignored by core's
Pydantic ``PromptTask`` model).

Core compatibility notes for W3/W4:
- ``source`` is pre-filled with ``h3-prompt-writing`` and ``skill_version``
  holds the required skill version until core submission overwrites it with the
  actually submitted version.
- ``nonce`` / ``signature`` stay NULL until core ``POST .../claim`` issues the
  one-time challenge.
- Core submission currently overwrites ``validation_json`` with
  ``{"challenge": true}``; a later core change should merge the Q0 structure
  validation result into ``validation_json`` while keeping the work-order
  requirements in ``payload_json``.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .models import (
    PROMPT_FIELDS,
    PROMPT_TRIGGER,
    REQUIRED_PROMPT_SOURCE,
    RuleSet,
    Segment,
)


def _loads(value: str | None, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def music_instruction(audio_policy: str) -> str:
    if audio_policy == "native_music_off":
        return "no music"
    return "low volume under the dialogue"


def build_work_order(
    *,
    series: dict[str, Any],
    episode: dict[str, Any],
    shot: dict[str, Any],
    segment: Segment,
    script_version: int,
    ruleset: RuleSet,
    prompt_type: str,
    first_frame_description: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (payload, validation_spec) for one prompt task."""
    frame_count = series["frame_count"]
    fps = series["fps"]
    seconds = round(frame_count / fps, 6)
    audio_policy = series["audio_policy"]
    characters: list[str] = []
    for beat in segment.beats:
        for name in beat.characters:
            if name not in characters:
                characters.append(name)
    dialogue_lines = [
        {
            "beat_order": beat.order,
            "start_frame": beat.start_frame,
            "end_frame": beat.end_frame,
            "speaker": beat.speaker,
            "dialogue_en": beat.dialogue_en,
            "translation_zh": beat.translation_zh,
        }
        for beat in segment.beats
        if beat.dialogue_en
    ]
    timeline = {
        "start_frame": 0,
        "end_frame": frame_count,
        "seconds": seconds,
        "fps": fps,
        "beats": [
            {
                "order": beat.order,
                "start_frame": beat.start_frame,
                "end_frame": beat.end_frame,
            }
            for beat in segment.beats
        ],
    }
    music_rule = music_instruction(audio_policy)
    rules = {
        "required_source": REQUIRED_PROMPT_SOURCE,
        "required_skill_version": ruleset.required_skill_version,
        "trigger": PROMPT_TRIGGER,
        "fields": list(PROMPT_FIELDS),
        "timeline_end_frame": frame_count,
        "timeline_end_seconds": seconds,
        "max_dialogue_per_segment": ruleset.max_dialogue_per_segment,
        "audio_policy": audio_policy,
        "music_instruction": music_rule,
    }
    validation_spec = {
        "status": "pending",
        "requirements": {
            "source": REQUIRED_PROMPT_SOURCE,
            "skill_version": ruleset.required_skill_version,
            "fields": list(PROMPT_FIELDS),
            "trigger": PROMPT_TRIGGER,
            "timeline_start_seconds": 0.0,
            "timeline_end_seconds": seconds,
            "timeline_end_frame": frame_count,
            "audio_policy": audio_policy,
            "music_instruction": music_rule,
            "dialogue_lines": [line["dialogue_en"] for line in dialogue_lines],
        },
        "problems": [],
    }
    payload = {
        "schema_version": 1,
        "task_type": prompt_type,
        "series_id": series["id"],
        "episode_id": episode["id"],
        "shot_id": shot["id"],
        "shot_position": shot.get("position"),
        "mode": shot.get("mode") or "I2VA",
        "frame_count": frame_count,
        "fps": fps,
        "seconds": seconds,
        "timeline": timeline,
        "beats": [beat.model_dump(mode="json") for beat in segment.beats],
        "characters": characters,
        "scenes": [],
        "audio_policy": audio_policy,
        "script_version": script_version,
        "first_frame_description": first_frame_description,
        "rules": rules,
        "provenance": {
            "source": REQUIRED_PROMPT_SOURCE,
            "skill_version": ruleset.required_skill_version,
            "nonce": None,
            "signature": None,
        },
        "validation": validation_spec,
    }
    return payload, validation_spec


def prompt_task_row_to_out(
    row: sqlite3.Row, *, episode_id: str | None = None
) -> dict[str, Any]:
    if episode_id is None:
        episode_id = row["episode_id"] if "episode_id" in row.keys() else ""
    return {
        "id": row["id"],
        "shot_id": row["shot_id"],
        "episode_id": episode_id,
        "type": row["type"],
        "status": row["status"],
        "expected_version": row["expected_version"],
        "prompt": row["prompt"],
        "source": row["source"],
        "skill_version": row["skill_version"],
        "nonce": row["nonce"],
        "signature": row["signature"],
        "author_agent": row["author_agent"],
        "provider": row["provider"],
        "model": row["model"],
        "request_id": row["request_id"],
        "validation": _loads(row["validation_json"], None),
        "payload": _loads(row["payload_json"], None),
        "lease_expires_at": row["lease_expires_at"],
        "created_at": row["created_at"],
    }


def find_active_task(
    conn: sqlite3.Connection, shot_id: str, prompt_type: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM prompt_task WHERE shot_id=? AND type=? "
        "AND status IN ('open','claimed') ORDER BY created_at LIMIT 1",
        (shot_id, prompt_type),
    ).fetchone()


def insert_prompt_task(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    shot_id: str,
    prompt_type: str,
    payload: dict[str, Any],
    validation_spec: dict[str, Any],
    source: str,
    skill_version: str,
) -> sqlite3.Row:
    conn.execute(
        """
        INSERT INTO prompt_task(
            id, shot_id, type, prompt, source, skill_version, nonce, signature,
            validation_json, author_agent, provider, model, request_id, status,
            expected_version, payload_json
        ) VALUES (?,?,?,NULL,?,?,NULL,NULL,?,NULL,NULL,NULL,NULL,'open',1,?)
        """,
        (
            task_id,
            shot_id,
            prompt_type,
            source,
            skill_version,
            json.dumps(validation_spec, ensure_ascii=False),
            json.dumps(payload, ensure_ascii=False),
        ),
    )
    row = conn.execute("SELECT * FROM prompt_task WHERE id=?", (task_id,)).fetchone()
    assert row is not None
    return row


def list_episode_prompt_task_rows(
    conn: sqlite3.Connection, episode_id: str
) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT p.*, s.episode_id AS episode_id FROM prompt_task p "
            "JOIN shot s ON s.id=p.shot_id WHERE s.episode_id=? "
            "ORDER BY p.created_at, p.id",
            (episode_id,),
        )
    )
