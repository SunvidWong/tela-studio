"""SQLite repository helpers for series, episodes, shots and script versions."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from ..core import events
from ..core.errors import Error
from .models import (
    Beat,
    EpisodeCreate,
    EpisodeOut,
    EpisodeSummary,
    Segment,
    SeriesCreate,
    SeriesOut,
    SeriesUpdate,
    ShotOut,
    Storyboard,
)
from .rules import RULESETS, get_ruleset

DEFAULT_RESOLUTIONS = {"16:9": (1376, 768), "9:16": (768, 1376)}
ASPECT_RATIOS = {"16:9": 16 / 9, "9:16": 9 / 16}
RATIO_TOLERANCE = 0.03


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def check_id(value: str) -> str:
    from .models import validate_id

    try:
        return validate_id(value)
    except ValueError as exc:
        raise Error("invalid_input", 422, fields=[str(exc)]) from exc


def _loads(value: str | None, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _rows(conn: sqlite3.Connection, sql: str, params=()) -> list[sqlite3.Row]:
    return list(conn.execute(sql, params))


# --------------------------------------------------------------------------- series


def resolve_geometry(
    aspect: str | None,
    width: int | None,
    height: int | None,
    *,
    aspect_changed: bool = False,
    current_aspect: str = "16:9",
    current_width: int = 1376,
    current_height: int = 768,
) -> tuple[str, int, int]:
    if aspect is None:
        if aspect_changed:
            aspect = current_aspect
        elif width is not None and height is not None:
            actual = width / height
            for name, ratio_value in ASPECT_RATIOS.items():
                if abs(actual - ratio_value) / ratio_value <= RATIO_TOLERANCE:
                    return name, width, height
            raise Error(
                "invalid_input",
                422,
                fields=["aspect", "width", "height"],
                message=f"{width}x{height} does not match a supported aspect ratio",
            )
        else:
            aspect = current_aspect
    if aspect not in DEFAULT_RESOLUTIONS:
        raise Error("invalid_input", 422, fields=["aspect"], value=aspect)

    ratio = ASPECT_RATIOS[aspect]
    if width is None and height is None:
        if aspect_changed and aspect != current_aspect:
            width, height = DEFAULT_RESOLUTIONS[aspect]
        else:
            width, height = (current_width, current_height)
    elif width is None:
        width = max(1, round(height * ratio))
    elif height is None:
        height = max(1, round(width / ratio))

    actual = width / height
    if abs(actual - ratio) / ratio > RATIO_TOLERANCE:
        raise Error(
            "invalid_input",
            422,
            fields=["aspect", "width", "height"],
            message=(
                f"{width}x{height} does not match aspect {aspect}"
            ),
        )
    return aspect, width, height


def series_row_to_out(row: sqlite3.Row) -> dict:
    frame_count = row["frame_count"] or 294
    fps = row["fps"] or 24
    return SeriesOut(
        id=row["id"],
        name=row["name"],
        width=row["width"],
        height=row["height"],
        aspect=row["aspect"],
        frame_count=frame_count,
        fps=fps,
        duration_seconds=round(frame_count / fps, 6),
        audio_policy=row["audio_policy"],
        style_lora=row["style_lora"],
        rule_set_version=row["rule_set_version"],
        sampling_preset=row["sampling_preset"],
        segment_count=row["segment_count"],
        characters=_loads(row["characters_json"], []),
        version=row["version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    ).model_dump(mode="json")


def fetch_series_row(conn: sqlite3.Connection, series_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()


def list_series_rows(
    conn: sqlite3.Connection, series_scope: str | None
) -> list[sqlite3.Row]:
    if series_scope is None:
        return _rows(conn, "SELECT * FROM series ORDER BY created_at, id")
    return _rows(
        conn,
        "SELECT * FROM series WHERE id IN (SELECT value FROM json_each(?)) "
        "ORDER BY created_at, id",
        (series_scope,),
    )


def insert_series(
    conn: sqlite3.Connection, payload: SeriesCreate, series_id: str, user
) -> sqlite3.Row:
    if fetch_series_row(conn, series_id):
        raise Error("already_exists", 409, series_id=series_id)
    ruleset = get_ruleset(payload.rule_set_version)
    if ruleset is None:
        raise Error("unknown_rule_set", 422, rule_set_version=payload.rule_set_version)
    aspect, width, height = resolve_geometry(
        payload.aspect,
        payload.width,
        payload.height,
        aspect_changed=payload.aspect is not None,
    )
    stamp = now_iso()
    conn.execute(
        """
        INSERT INTO series(
            id, name, width, height, frame_count, fps, audio_policy,
            aspect, style_lora, rule_set_version, sampling_preset,
            segment_count, characters_json, version, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)
        """,
        (
            series_id,
            payload.name,
            width,
            height,
            payload.frame_count,
            payload.fps,
            str(payload.audio_policy),
            aspect,
            payload.style_lora,
            payload.rule_set_version,
            payload.sampling_preset,
            payload.segment_count,
            json.dumps(payload.characters, ensure_ascii=False),
            stamp,
            stamp,
        ),
    )
    events.append(
        conn,
        "series.created",
        series_id,
        {"name": payload.name, "audio_policy": str(payload.audio_policy)},
        series_id,
    )
    row = fetch_series_row(conn, series_id)
    assert row is not None
    return row


def apply_series_update(
    conn: sqlite3.Connection, row: sqlite3.Row, payload: SeriesUpdate
) -> sqlite3.Row:
    current_version = row["version"] or 1
    if payload.expected_version != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    provided = payload.model_fields_set
    values: dict = {}
    for field_name in (
        "name",
        "frame_count",
        "fps",
        "audio_policy",
        "style_lora",
        "rule_set_version",
        "sampling_preset",
        "segment_count",
        "characters",
    ):
        if field_name in provided:
            value = getattr(payload, field_name)
            if value is None and field_name in {
                "frame_count",
                "fps",
                "audio_policy",
                "rule_set_version",
                "sampling_preset",
                "segment_count",
                "characters",
            }:
                raise Error(
                    "invalid_input", 422, fields=[field_name]
                )
            if field_name == "audio_policy" and value is not None:
                value = str(value)
            if field_name == "characters" and value is not None:
                value = json.dumps(value, ensure_ascii=False)
            values[field_name] = value

    if "rule_set_version" in values:
        if values["rule_set_version"] is None or get_ruleset(
            values["rule_set_version"]
        ) is None:
            raise Error(
                "unknown_rule_set",
                422,
                rule_set_version=values["rule_set_version"],
            )

    aspect_changed = "aspect" in provided
    width_given = "width" in provided
    height_given = "height" in provided
    if aspect_changed or width_given or height_given:
        aspect, width, height = resolve_geometry(
            payload.aspect if aspect_changed else None,
            payload.width if width_given else None,
            payload.height if height_given else None,
            aspect_changed=aspect_changed,
            current_aspect=row["aspect"],
            current_width=row["width"],
            current_height=row["height"],
        )
        values["aspect"] = aspect
        values["width"] = width
        values["height"] = height

    # column aliases
    column_values = dict(values)
    if "characters" in column_values:
        column_values["characters_json"] = column_values.pop("characters")

    if not column_values:
        return row
    old_policy = row["audio_policy"]
    assignments = ", ".join(f"{column}=?" for column in column_values)
    params = list(column_values.values()) + [current_version + 1, now_iso(), row["id"]]
    conn.execute(
        f"UPDATE series SET {assignments}, version=?, updated_at=? WHERE id=?",
        params,
    )
    if "audio_policy" in values and values["audio_policy"] != old_policy:
        events.append(
            conn,
            "series.audio_policy_changed",
            row["id"],
            {
                "from": old_policy,
                "to": values["audio_policy"],
                "version": current_version + 1,
            },
            row["id"],
        )
    events.append(
        conn,
        "series.updated",
        row["id"],
        {"version": current_version + 1, "fields": sorted(column_values)},
        row["id"],
    )
    updated = fetch_series_row(conn, row["id"])
    assert updated is not None
    return updated


def set_audio_policy(
    conn: sqlite3.Connection, row: sqlite3.Row, expected_version: int, policy: str
) -> sqlite3.Row:
    if (row["version"] or 1) != expected_version:
        raise Error("stale_version", 409, current_version=row["version"] or 1)
    if row["audio_policy"] == policy:
        return row
    new_version = (row["version"] or 1) + 1
    conn.execute(
        "UPDATE series SET audio_policy=?, version=?, updated_at=? WHERE id=?",
        (policy, new_version, now_iso(), row["id"]),
    )
    events.append(
        conn,
        "series.audio_policy_changed",
        row["id"],
        {"from": row["audio_policy"], "to": policy, "version": new_version},
        row["id"],
    )
    updated = fetch_series_row(conn, row["id"])
    assert updated is not None
    return updated


# --------------------------------------------------------------------------- episode


def fetch_episode_row(conn: sqlite3.Connection, episode_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM episode WHERE id=?", (episode_id,)).fetchone()


def list_episode_rows(
    conn: sqlite3.Connection, series_id: str
) -> list[sqlite3.Row]:
    return _rows(
        conn,
        "SELECT * FROM episode WHERE series_id=? ORDER BY COALESCE(number, 999999), id",
        (series_id,),
    )


def list_shot_rows(conn: sqlite3.Connection, episode_id: str) -> list[sqlite3.Row]:
    return _rows(
        conn,
        "SELECT * FROM shot WHERE episode_id=? "
        "ORDER BY COALESCE(position, 999999), id",
        (episode_id,),
    )


def episode_row_to_summary(row: sqlite3.Row) -> dict:
    return EpisodeSummary(
        id=row["id"],
        series_id=row["series_id"],
        number=row["number"],
        title=row["title"],
        status=row["status"],
        priority=row["priority"] or 0,
        target_sentences=_loads(row["target_sentences_json"], []),
        current_script_version=row["current_script_version"] or 0,
        created_at=row["created_at"],
    ).model_dump(mode="json")


def shot_row_to_out(row: sqlite3.Row) -> dict:
    storyboard = None
    if row["storyboard_json"]:
        try:
            storyboard = Segment.model_validate_json(row["storyboard_json"]).model_dump(
                mode="json"
            )
        except ValueError:
            storyboard = None
    return ShotOut(
        id=row["id"],
        episode_id=row["episode_id"],
        position=row["position"],
        mode=row["mode"],
        status=row["status"],
        characters=_loads(row["characters_json"], []),
        storyboard=storyboard,
    ).model_dump(mode="json")


def episode_row_to_out(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    summary = episode_row_to_summary(row)
    summary["shots"] = [
        shot_row_to_out(shot) for shot in list_shot_rows(conn, row["id"])
    ]
    return EpisodeOut(**summary).model_dump(mode="json")


def _skeleton_beats(
    frame_count: int, beats_per_segment: int, characters: list[str], position: int
) -> list[Beat]:
    beats: list[Beat] = []
    for index in range(beats_per_segment):
        start = (index * frame_count) // beats_per_segment
        end = ((index + 1) * frame_count) // beats_per_segment
        beats.append(
            Beat(
                order=index + 1,
                start_frame=start,
                end_frame=end,
                characters=list(characters),
                action_camera_zh=f"第{position}段第{index + 1}拍（待補動作與鏡位）",
                dialogue_en="",
                speaker=None,
                translation_zh="",
            )
        )
    return beats


def insert_episode(
    conn: sqlite3.Connection,
    series_row: sqlite3.Row,
    payload: EpisodeCreate,
    episode_id: str,
    number: int,
) -> sqlite3.Row:
    if fetch_episode_row(conn, episode_id):
        raise Error("already_exists", 409, episode_id=episode_id)
    duplicate = conn.execute(
        "SELECT id FROM episode WHERE series_id=? AND number=?",
        (series_row["id"], number),
    ).fetchone()
    if duplicate:
        raise Error(
            "already_exists", 409, number=number, existing_id=duplicate["id"]
        )
    ruleset = RULESETS.get(series_row["rule_set_version"]) or RULESETS["2026-11"]
    frame_count = series_row["frame_count"] or 294
    segment_count = payload.segment_count or series_row["segment_count"] or 9
    characters = _loads(series_row["characters_json"], [])
    stamp = now_iso()
    conn.execute(
        """
        INSERT INTO episode(
            id, series_id, status, number, title, target_sentences_json,
            priority, current_script_version, created_at
        ) VALUES (?,?,?,?,?,?,?,0,?)
        """,
        (
            episode_id,
            series_row["id"],
            "planned",
            number,
            payload.title,
            json.dumps(payload.target_sentences, ensure_ascii=False),
            payload.priority,
            stamp,
        ),
    )
    for position in range(1, segment_count + 1):
        shot_id = f"{episode_id}-{position:02d}"
        beat_count = ruleset.beats_per_segment
        segment = Segment(
            shot_id=shot_id,
            order=position,
            beats=_skeleton_beats(frame_count, beat_count, characters, position),
        )
        conn.execute(
            """
            INSERT INTO shot(
                id, episode_id, status, storyboard_json, position, mode, characters_json
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                shot_id,
                episode_id,
                "planned",
                segment.model_dump_json(),
                position,
                "I2VA",
                json.dumps(characters, ensure_ascii=False),
            ),
        )
    events.append(
        conn,
        "episode.created",
        episode_id,
        {
            "series_id": series_row["id"],
            "number": number,
            "shots": segment_count,
        },
        series_row["id"],
    )
    row = fetch_episode_row(conn, episode_id)
    assert row is not None
    return row


# --------------------------------------------------------------------------- script versions


def fetch_script_version_row(
    conn: sqlite3.Connection, episode_id: str, version: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM script_version WHERE episode_id=? AND version=?",
        (episode_id, version),
    ).fetchone()


def fetch_current_script_row(
    conn: sqlite3.Connection, episode_row: sqlite3.Row
) -> sqlite3.Row | None:
    version = episode_row["current_script_version"] or 0
    if version <= 0:
        return None
    return fetch_script_version_row(conn, episode_row["id"], version)


def list_script_version_rows(
    conn: sqlite3.Connection, episode_id: str
) -> list[sqlite3.Row]:
    return _rows(
        conn,
        "SELECT * FROM script_version WHERE episode_id=? ORDER BY version",
        (episode_id,),
    )


def other_episode_targets(
    conn: sqlite3.Connection, series_id: str, episode_id: str
) -> dict[str, list[str]]:
    rows = conn.execute(
        "SELECT id, target_sentences_json FROM episode WHERE series_id=? AND id<>?",
        (series_id, episode_id),
    )
    return {
        row["id"]: _loads(row["target_sentences_json"], []) for row in rows
    }


def script_version_row_to_out(row: sqlite3.Row) -> dict:
    script = Storyboard.model_validate_json(row["script_json"])
    validation = _loads(row["validation_json"], None)
    return {
        "episode_id": row["episode_id"],
        "version": row["version"],
        "source": row["source"],
        "script": script.model_dump(mode="json"),
        "validation": validation,
        "generator": row["generator"],
        "model": row["model"],
        "author_agent": row["author_agent"],
        "created_at": row["created_at"],
    }


def insert_script_version(
    conn: sqlite3.Connection,
    series_row: sqlite3.Row,
    episode_row: sqlite3.Row,
    script: Storyboard,
    *,
    version: int,
    validation: dict,
    source: str,
    generator: str | None = None,
    model: str | None = None,
    author_agent: str | None = None,
) -> sqlite3.Row:
    version_id = new_id("sv")
    stamp = now_iso()
    conn.execute(
        """
        INSERT INTO script_version(
            id, episode_id, version, script_json, target_sentences_json,
            validation_json, source, generator, model, author_agent, created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            version_id,
            episode_row["id"],
            version,
            script.model_dump_json(),
            json.dumps(script.target_sentences, ensure_ascii=False),
            json.dumps(validation, ensure_ascii=False),
            source,
            generator,
            model,
            author_agent,
            stamp,
        ),
    )
    conn.execute(
        "UPDATE episode SET current_script_version=?, target_sentences_json=? WHERE id=?",
        (
            version,
            json.dumps(script.target_sentences, ensure_ascii=False),
            episode_row["id"],
        ),
    )
    for segment in script.segments:
        characters: list[str] = []
        for beat in segment.beats:
            for name in beat.characters:
                if name not in characters:
                    characters.append(name)
        conn.execute(
            "UPDATE shot SET storyboard_json=?, characters_json=? "
            "WHERE id=? AND episode_id=?",
            (
                segment.model_dump_json(),
                json.dumps(characters, ensure_ascii=False),
                segment.shot_id,
                episode_row["id"],
            ),
        )
    events.append(
        conn,
        "script.version_created",
        episode_row["id"],
        {
            "series_id": series_row["id"],
            "version": version,
            "source": source,
            "generator": generator,
        },
        series_row["id"],
    )
    row = fetch_script_version_row(conn, episode_row["id"], version)
    assert row is not None
    return row
