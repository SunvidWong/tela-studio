"""Repository helpers: core DB rows <-> Delivery API documents."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from ..audio.contracts import AudioContractError, EpisodeTracks, TrackRef
from ..core import events as core_events
from ..core.errors import Error
from .models import TrackInput
from .storage import now_iso


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def col(row, name: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        keys = row.keys()
    except AttributeError:
        return row.get(name, default) if isinstance(row, Mapping) else default
    if name in keys:
        value = row[name]
        return default if value is None else value
    return default


def has_col(row, name: str) -> bool:
    if row is None:
        return False
    try:
        return name in row.keys()
    except AttributeError:
        return isinstance(row, Mapping) and name in row


# ---------------------------------------------------------------------------
# Track parsing
# ---------------------------------------------------------------------------


def tracks_from_input(items: Iterable[Any] | None) -> EpisodeTracks:
    if items is None:
        return EpisodeTracks(())
    if isinstance(items, EpisodeTracks):
        return items
    payloads: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, TrackRef):
            payloads.append(item.to_dict())
        elif isinstance(item, TrackInput):
            try:
                payloads.append(item.to_contract())
            except ValueError as exc:
                raise Error("invalid_track", 422, detail=str(exc)) from exc
        elif isinstance(item, Mapping):
            data = dict(item)
            if "track_type" in data and "type" not in data:
                data["type"] = data["track_type"]
            payloads.append(data)
        else:
            raise Error(
                "invalid_track",
                422,
                detail=f"track entry must be a mapping, got {type(item).__name__}",
            )
    try:
        return EpisodeTracks.from_list(payloads)
    except AudioContractError as exc:
        raise Error("invalid_track", 422, detail=str(exc)) from exc


def tracks_from_row(raw: Any) -> EpisodeTracks:
    if raw is None or raw == "":
        return EpisodeTracks(())
    try:
        return EpisodeTracks.from_json(raw)
    except (AudioContractError, TypeError, ValueError) as exc:
        raise Error("invalid_track", 422, detail=str(exc)) from exc


def tracks_to_json(tracks: EpisodeTracks) -> str:
    return json.dumps(tracks.to_list(), ensure_ascii=False, sort_keys=True)


def tracks_list(tracks: EpisodeTracks) -> list[dict[str, Any]]:
    return tracks.to_list()


# ---------------------------------------------------------------------------
# Episodes / cuts / tracks
# ---------------------------------------------------------------------------


def episode_row(db, episode_id: str, user=None):
    row = db.execute("SELECT * FROM episode WHERE id=?", (episode_id,)).fetchone()
    if not row:
        raise Error("not_found", 404, episode_id=episode_id)
    if user is not None:
        user.check(row["series_id"])
    return row


def series_row(db, series_id: str):
    row = db.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()
    if not row:
        raise Error("not_found", 404, series_id=series_id)
    return row


def fetch_cut_row(db, cut_id: str, user=None):
    row = db.execute(
        """SELECT c.*, e.series_id AS series_id, e.status AS episode_status
           FROM episode_cut c JOIN episode e ON e.id=c.episode_id
           WHERE c.id=?""",
        (cut_id,),
    ).fetchone()
    if not row:
        raise Error("not_found", 404, cut_id=cut_id)
    if user is not None:
        user.check(row["series_id"])
    return row


def list_cut_rows(db, episode_id: str):
    return db.execute(
        """SELECT c.*, e.series_id AS series_id, e.status AS episode_status
           FROM episode_cut c JOIN episode e ON e.id=c.episode_id
           WHERE c.episode_id=? ORDER BY COALESCE(c.version,1) ASC, c.rowid ASC""",
        (episode_id,),
    ).fetchall()


def parse_render_ids(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return list(raw)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def validate_render_ids(render_ids: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in render_ids:
        if not isinstance(item, str) or not item.strip():
            raise Error("invalid_render_ids", 422, detail="render_ids must be non-empty strings")
        text = item.strip()
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            raise Error("invalid_render_ids", 422, detail="control characters are not allowed")
        if text in seen:
            raise Error("duplicate_render_id", 422, render_id=text)
        seen.add(text)
        cleaned.append(text)
    return cleaned


def parse_timeline(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def timeline_to_json(timeline: Mapping[str, Any]) -> str:
    return json.dumps(dict(timeline), ensure_ascii=False, sort_keys=True)


def episode_tracks_row(db, episode_id: str):
    return db.execute(
        "SELECT * FROM episode_tracks WHERE episode_id=?", (episode_id,)
    ).fetchone()


def latest_cut_row(db, episode_id: str, *, frozen_only: bool = False):
    query = """SELECT c.*, e.series_id AS series_id, e.status AS episode_status
               FROM episode_cut c JOIN episode e ON e.id=c.episode_id
               WHERE c.episode_id=?"""
    params: list[Any] = [episode_id]
    if frozen_only:
        query += " AND c.status='frozen'"
    query += " ORDER BY COALESCE(c.version,1) DESC, c.rowid DESC LIMIT 1"
    return db.execute(query, params).fetchone()


def current_episode_tracks(db, episode_id: str) -> tuple[EpisodeTracks, int, str, Any]:
    """Return (tracks, version, source, row) for the episode working lanes."""

    row = episode_tracks_row(db, episode_id)
    if row:
        return tracks_from_row(row["tracks_json"]), int(row["version"] or 1), "episode", row
    cut = latest_cut_row(db, episode_id)
    if cut:
        return tracks_from_row(cut["tracks_json"]), 1, "cut", None
    return EpisodeTracks(()), 1, "default", None


def sync_episode_tracks(
    db, episode_id: str, tracks: EpisodeTracks, user=None
) -> int:
    """Make episode working tracks equal ``tracks``; return resulting version."""

    row = episode_tracks_row(db, episode_id)
    stamp = now_iso()
    encoded = tracks_to_json(tracks)
    if row is None:
        db.execute(
            "INSERT INTO episode_tracks(episode_id,tracks_json,version,updated_by,updated_at) VALUES(?,?,?,?,?)",
            (episode_id, encoded, 1, getattr(user, "agent", None), stamp),
        )
        return 1
    if tracks_from_row(row["tracks_json"]).fingerprint() == tracks.fingerprint():
        return int(row["version"] or 1)
    version = int(row["version"] or 1) + 1
    db.execute(
        "UPDATE episode_tracks SET tracks_json=?,version=?,updated_by=?,updated_at=? WHERE episode_id=?",
        (encoded, version, getattr(user, "agent", None), stamp, episode_id),
    )
    return version


def cut_stale_state(db, row, tracks: EpisodeTracks | None = None) -> tuple[bool, str | None]:
    if int(col(row, "stale", 0) or 0):
        return True, col(row, "stale_reason") or "stale"
    if (col(row, "status", "draft") or "draft") == "frozen":
        base_row = episode_tracks_row(db, row["episode_id"])
        if base_row is not None:
            base = tracks_from_row(base_row["tracks_json"])
            current = tracks if tracks is not None else tracks_from_row(row["tracks_json"])
            if current.diff_tracks(base):
                return True, "tracks_changed"
    return False, None


def cut_to_dict(db, row) -> dict[str, Any]:
    tracks = tracks_from_row(row["tracks_json"])
    render_ids = parse_render_ids(row["render_ids_json"])
    timeline = parse_timeline(col(row, "timeline_json"))
    stale, stale_reason = cut_stale_state(db, row, tracks)
    return {
        "id": row["id"],
        "episode_id": row["episode_id"],
        "series_id": col(row, "series_id"),
        "render_ids": render_ids,
        "tracks": tracks.to_list(),
        "tracks_fingerprint": tracks.fingerprint(),
        "version": int(row["version"] or 1),
        "status": col(row, "status", "draft") or "draft",
        "approved_by": col(row, "approved_by"),
        "approved_at": col(row, "approved_at"),
        "stale": stale,
        "stale_reason": stale_reason,
        "timeline": timeline,
        "note": col(row, "note"),
        "created_by": col(row, "created_by") or col(row, "author_agent"),
        "author_agent": col(row, "author_agent"),
        "author_model": col(row, "author_model"),
        "created_at": col(row, "created_at"),
        "updated_at": col(row, "updated_at"),
    }


def cut_summary(cut: dict[str, Any]) -> dict[str, Any]:
    return {
        key: cut.get(key)
        for key in (
            "id",
            "episode_id",
            "version",
            "status",
            "stale",
            "stale_reason",
            "approved_by",
            "approved_at",
            "render_ids",
            "tracks_fingerprint",
            "tracks",
            "timeline",
            "note",
            "created_at",
            "updated_at",
        )
    }


# ---------------------------------------------------------------------------
# Artifacts / receipts / jobs / events
# ---------------------------------------------------------------------------


def artifact_row_to_dict(row) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    raw = col(row, "metadata_json")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                metadata = parsed
        except (TypeError, ValueError):
            metadata = {}
    return {
        "id": row["id"],
        "episode_id": row["episode_id"],
        "series_id": col(row, "series_id"),
        "cut_id": col(row, "cut_id"),
        "cut_version": col(row, "cut_version"),
        "kind": row["kind"],
        "version": int(row["version"] or 1),
        "path": col(row, "path"),
        "sha256": col(row, "sha256"),
        "size_bytes": col(row, "size_bytes"),
        "metadata": metadata,
        "created_by": col(row, "created_by"),
        "created_at": col(row, "created_at"),
        "deleted_at": col(row, "deleted_at"),
        "deleted_by": col(row, "deleted_by"),
    }


def insert_artifact(
    db,
    *,
    episode_id: str,
    series_id: str | None,
    kind: str,
    version: int = 1,
    cut_id: str | None = None,
    cut_version: int | None = None,
    path: str | None = None,
    sha256: str | None = None,
    size_bytes: int | None = None,
    metadata: Mapping[str, Any] | None = None,
    created_by: str | None = None,
    artifact_id: str | None = None,
) -> dict[str, Any]:
    aid = artifact_id or new_id("art")
    db.execute(
        """INSERT INTO delivery_artifact(
               id,episode_id,series_id,cut_id,cut_version,kind,version,path,sha256,
               size_bytes,metadata_json,created_by)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            aid,
            episode_id,
            series_id,
            cut_id,
            cut_version,
            kind,
            version,
            path,
            sha256,
            size_bytes,
            json.dumps(dict(metadata or {}), ensure_ascii=False, sort_keys=True),
            created_by,
        ),
    )
    row = db.execute("SELECT * FROM delivery_artifact WHERE id=?", (aid,)).fetchone()
    return artifact_row_to_dict(row)


def artifact_url(episode_id: str, artifact_id: str) -> str:
    return (
        f"/api/v1/episodes/{quote(str(episode_id), safe='')}"
        f"/artifacts/{quote(str(artifact_id), safe='')}/content"
    )


def get_artifact_row(db, episode_id: str, artifact_id: str):
    row = db.execute(
        "SELECT * FROM delivery_artifact WHERE id=? AND episode_id=?",
        (artifact_id, episode_id),
    ).fetchone()
    if not row or col(row, "deleted_at") is not None:
        raise Error("not_found", 404, artifact_id=artifact_id)
    return row


def list_artifact_rows(
    db,
    episode_id: str,
    *,
    kinds: Iterable[str] | None = None,
    include_deleted: bool = False,
):
    query = "SELECT * FROM delivery_artifact WHERE episode_id=?"
    params: list[Any] = [episode_id]
    live_columns = {
        row[1] for row in db.execute("PRAGMA table_info(delivery_artifact)")
    }
    if not include_deleted and "deleted_at" in live_columns:
        query += " AND deleted_at IS NULL"
    if kinds is not None:
        kinds = list(kinds)
        if kinds:
            query += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            params.extend(kinds)
    query += " ORDER BY version DESC, created_at DESC, rowid DESC"
    return db.execute(query, params).fetchall()


def next_artifact_version(db, episode_id: str, kinds: Iterable[str]) -> int:
    rows = list_artifact_rows(db, episode_id, kinds=kinds, include_deleted=True)
    versions = [int(row["version"] or 0) for row in rows]
    return (max(versions) if versions else 0) + 1


def latest_artifact(
    db, episode_id: str, kinds: Iterable[str], predicate=None
) -> dict[str, Any] | None:
    for row in list_artifact_rows(db, episode_id, kinds=kinds):
        item = artifact_row_to_dict(row)
        if predicate is None or predicate(item):
            return item
    return None


def insert_job(
    db,
    *,
    job_id: str,
    series_id: str | None,
    job_type: str,
    target: str,
    priority: int = 0,
    status: str = "planned",
    idempotency_key: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    stamp = now_iso()
    db.execute(
        """INSERT INTO job(id,series_id,type,target,priority,status,idempotency_key,error,created_at,started_at,finished_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            job_id,
            series_id,
            job_type,
            target,
            priority,
            status,
            idempotency_key,
            error,
            stamp,
            stamp if status in ("succeeded", "failed", "running") else None,
            stamp if status in ("succeeded", "failed") else None,
        ),
    )
    return job_to_dict(db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone())


def job_to_dict(row) -> dict[str, Any]:
    if row is None:
        return {}
    return {
        "id": row["id"],
        "series_id": col(row, "series_id"),
        "type": col(row, "type"),
        "target": col(row, "target"),
        "priority": col(row, "priority", 0),
        "status": col(row, "status"),
        "retry_count": int(col(row, "retry_count", 0) or 0),
        "error": col(row, "error"),
        "created_at": col(row, "created_at"),
        "started_at": col(row, "started_at"),
        "finished_at": col(row, "finished_at"),
    }


def fetch_job_row(db, job_id: str):
    row = db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise Error("not_found", 404, job_id=job_id)
    return row


def append_event(db, kind: str, target: str, payload: Mapping[str, Any], series_id: str | None = None) -> int:
    safe_payload = json.loads(json.dumps(dict(payload), ensure_ascii=False, default=str))
    return int(core_events.append(db, kind, target, safe_payload, series_id))


def append_stage_event(
    db,
    episode_id: str,
    series_id: str | None,
    stage: str,
    payload: Mapping[str, Any] | None = None,
) -> int:
    body = {"episode_id": episode_id, "stage": stage}
    body.update(payload or {})
    return append_event(db, "episode.stage_changed", episode_id, body, series_id)
