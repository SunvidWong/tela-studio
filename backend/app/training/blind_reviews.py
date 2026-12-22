"""Server-side A/B blind review sessions for training quality evaluation.

This complements ``scripts/adapters/training_ab_blind_review.py`` (offline
HTML page + votes.json) with API endpoints that keep the secret A/B mapping on
the server:

* ``POST /training/blind-reviews`` (train|admin) creates a session from
  ``base_image`` / ``candidate_image`` pairs inside ``data_root``. A random
  secret salt decides whether Image A is the candidate
  (``sha256(salt:pair_id)``), exactly like the offline tool.
* ``POST /training/blind-reviews/{id}/next`` (review|train|admin) returns the
  next unvoted item for the caller with opaque ``a_url`` / ``b_url`` image
  endpoints; it never exposes base/candidate paths or the mapping.
* ``POST /training/blind-reviews/{id}/votes`` (review|train|admin) records one
  vote per reviewer/item (``a``/``b``/``tie``/``both_bad``/``skip``).
* ``GET /training/blind-reviews/{id}/aggregate`` (train|admin) computes
  candidate/base win rates and preference score using the server mapping.

Duplicate image content (same bytes in a pair or across pairs) is rejected,
matching the paired VLM evaluator's anti-duplication rule.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from ..library import paths as library_paths
from .common import check_series, now_iso
from .image_sanitize import sanitize_image_bytes

VOTE_CHOICES = ("a", "b", "tie", "both_bad", "skip")
MAX_IMAGE_BYTES = 32 * 1024 * 1024
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def candidate_is_a_for(pair_id: str, salt: str) -> bool:
    """Deterministic secret-salted blind order; True means Image A is candidate."""

    digest = hashlib.sha256(f"{salt}:{pair_id}".encode()).digest()
    return bool(digest[0] & 1)


def _image_magic_ok(suffix: str, head: bytes) -> bool:
    if suffix == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if suffix == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def _validate_image(data_root: Path, raw: str, field: str) -> dict[str, Any]:
    try:
        relative, resolved = library_paths.resolve_inside(
            data_root, raw, field=field
        )
    except Error as exc:
        raise Error(
            "invalid_input", 422, fields=[field], reason=exc.code
        ) from None
    if not resolved.is_file():
        raise Error("invalid_input", 422, fields=[field], reason="image_not_found")
    suffix = resolved.suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        raise Error(
            "invalid_input", 422, fields=[field], reason="unsupported_image_extension"
        )
    try:
        stat = resolved.stat()
    except OSError:
        raise Error("invalid_input", 422, fields=[field], reason="image_unreadable") from None
    if stat.st_size <= 0:
        raise Error("invalid_input", 422, fields=[field], reason="image_empty")
    if stat.st_size > MAX_IMAGE_BYTES:
        raise Error("invalid_input", 422, fields=[field], reason="image_too_large")
    try:
        data = resolved.read_bytes()
    except OSError:
        raise Error("invalid_input", 422, fields=[field], reason="image_unreadable") from None
    if not _image_magic_ok(suffix, data[:16]):
        raise Error(
            "invalid_input", 422, fields=[field], reason="image_magic_mismatch"
        )
    return {
        "path": relative,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": stat.st_size,
        "suffix": suffix,
    }


def _fetch_session_row(db, session_id: str):
    row = db.execute(
        "SELECT * FROM blind_review_session WHERE id=?", (session_id,)
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="blind_review", id=session_id)
    return row


def _authorize_series(user: Principal, session_row) -> None:
    series_id = session_row["series_id"]
    if series_id is not None:
        check_series(user, series_id)


def _ensure_blind_voter(user: Principal, session_row) -> None:
    """Reject organizers / mapping-capable principals from blind voting.

    ``train`` and ``admin`` tokens can read the organizer view (with the A/B
    mapping); allowing them to vote would break the blind review. Reviewers
    must only hold the ``review`` scope (plus non-organizer read scopes) and
    must not be the session creator's agent.
    """

    if user.has_scope("train") or user.has_scope("admin"):
        raise Error(
            "forbidden",
            403,
            reason="organizer_scopes_cannot_vote",
            hint=(
                "use a review-only token without train/admin scope to vote in "
                "a blind review session"
            ),
        )
    creator_id = None
    try:
        creator_id = session_row["created_by_id"]
    except (IndexError, KeyError):
        creator_id = None
    if creator_id:
        is_creator = user.id == creator_id
    else:
        # Legacy rows created before created_by_id existed fall back to the
        # agent name so they remain protected.
        is_creator = user.agent == session_row["created_by"]
    if is_creator:
        raise Error(
            "forbidden",
            403,
            reason="session_creator_cannot_vote",
            hint="the session creator has seen the organizer mapping",
        )


def _item_rows(db, session_id: str):
    return db.execute(
        "SELECT * FROM blind_review_item WHERE session_id=? ORDER BY position, id",
        (session_id,),
    ).fetchall()


def _vote_rows(db, session_id: str):
    return db.execute(
        "SELECT * FROM blind_review_vote WHERE session_id=? "
        "ORDER BY item_id, reviewer, created_at, id",
        (session_id,),
    ).fetchall()


def _item_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "pair_id": row["pair_id"],
        "position": int(row["position"]),
        "prompt": row["prompt"] or "",
        "base_image": row["base_image"],
        "candidate_image": row["candidate_image"],
        "base_sha256": row["base_sha256"],
        "candidate_sha256": row["candidate_sha256"],
        "a_is_candidate": bool(row["a_is_candidate"]),
    }


def _session_summary(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "job_id": row["job_id"],
        "skill_id": row["skill_id"],
        "series_id": row["series_id"],
        "status": row["status"],
        "item_count": int(row["item_count"] or 0),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "closed_by": row["closed_by"],
        "closed_at": row["closed_at"],
    }


def _organizer_view(db, row) -> dict[str, Any]:
    item_rows = _item_rows(db, row["id"])
    vote_rows = _vote_rows(db, row["id"])
    view = _session_summary(row)
    view.update(
        {
            "salt_present": True,
            "items": [_item_to_dict(item) for item in item_rows],
            "votes": [
                {
                    "item_id": vote["item_id"],
                    "reviewer_id": vote["reviewer_id"],
                    "reviewer": vote["reviewer"],
                    "vote": vote["vote"],
                    "created_at": vote["created_at"],
                    "updated_at": vote["updated_at"],
                }
                for vote in vote_rows
            ],
            "reviewer_count": len({vote["reviewer_id"] for vote in vote_rows}),
            "warning": (
                "organizer view contains the secret A/B mapping; keep it away "
                "from reviewers"
            ),
        }
    )
    return view


def create_session(db, user: Principal, body, data_root: Path | str) -> dict[str, Any]:
    root = Path(data_root).resolve()
    series_id = body.series_id
    if body.job_id:
        job_row = db.execute(
            "SELECT * FROM training_job WHERE id=?", (body.job_id,)
        ).fetchone()
        if job_row is None:
            raise Error("not_found", 404, resource="training_job", id=body.job_id)
        job_series = job_row["series_id"] if "series_id" in job_row.keys() else None
        if job_series:
            check_series(user, job_series)
            series_id = series_id or job_series
    if body.skill_id:
        skill_row = db.execute(
            "SELECT * FROM skill WHERE id=?", (body.skill_id,)
        ).fetchone()
        if skill_row is None:
            raise Error("not_found", 404, resource="skill", id=body.skill_id)
        skill_series = skill_row["series_id"] if "series_id" in skill_row.keys() else None
        if skill_series:
            check_series(user, skill_series)
            series_id = series_id or skill_series
    if series_id is not None:
        check_series(user, series_id)

    prepared: list[dict[str, Any]] = []
    seen_shas: dict[str, str] = {}
    for index, pair in enumerate(body.pairs):
        pair_id = pair.id or f"pair_{index + 1:03d}"
        base_field = f"pairs[{index}].base_image"
        candidate_field = f"pairs[{index}].candidate_image"
        base = _validate_image(root, pair.base_image, base_field)
        candidate = _validate_image(root, pair.candidate_image, candidate_field)
        if base["sha256"] == candidate["sha256"]:
            raise Error(
                "invalid_input",
                422,
                fields=[base_field, candidate_field],
                reason="identical_base_and_candidate",
                pair_id=pair_id,
            )
        for image_field, image in (
            (base_field, base),
            (candidate_field, candidate),
        ):
            previous = seen_shas.get(image["sha256"])
            if previous is not None:
                raise Error(
                    "invalid_input",
                    422,
                    fields=[image_field],
                    reason="duplicate_image_content",
                    pair_id=pair_id,
                    duplicates=previous,
                )
            seen_shas[image["sha256"]] = f"{pair_id}:{image_field}"
        prepared.append(
            {
                "pair_id": pair_id,
                "prompt": pair.prompt.strip() if isinstance(pair.prompt, str) else "",
                "base": base,
                "candidate": candidate,
            }
        )

    salt = secrets.token_hex(16)
    session_id = "brs_" + uuid4().hex[:16]
    stamp = now_iso()
    db.execute(
        """INSERT INTO blind_review_session(
               id,title,job_id,skill_id,series_id,salt,status,item_count,
               created_by,created_by_id,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            session_id,
            body.title,
            body.job_id,
            body.skill_id,
            series_id,
            salt,
            "open",
            len(prepared),
            user.agent,
            user.id,
            stamp,
            stamp,
        ),
    )
    for position, item in enumerate(prepared):
        item_id = "bri_" + uuid4().hex[:16]
        db.execute(
            """INSERT INTO blind_review_item(
                   id,session_id,pair_id,position,prompt,base_image,
                   candidate_image,base_sha256,candidate_sha256,
                   a_is_candidate,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item_id,
                session_id,
                item["pair_id"],
                position,
                item["prompt"],
                item["base"]["path"],
                item["candidate"]["path"],
                item["base"]["sha256"],
                item["candidate"]["sha256"],
                int(candidate_is_a_for(item["pair_id"], salt)),
                stamp,
            ),
        )
    events.append(
        db,
        "training.blind_review.created",
        session_id,
        {
            "session_id": session_id,
            "title": body.title,
            "item_count": len(prepared),
            "created_by": user.agent,
            "agent": user.agent,
        },
        series_id,
    )
    return _organizer_view(db, _fetch_session_row(db, session_id))


def get_session(db, user: Principal, session_id: str) -> dict[str, Any]:
    row = _fetch_session_row(db, session_id)
    _authorize_series(user, row)
    return _organizer_view(db, row)


def _progress_for(db, session_id: str, reviewer_id: str, total: int) -> dict[str, Any]:
    answered = db.execute(
        "SELECT COUNT(*) FROM blind_review_vote WHERE session_id=? AND reviewer_id=?",
        (session_id, reviewer_id),
    ).fetchone()[0]
    answered = int(answered or 0)
    return {
        "total": total,
        "answered": answered,
        "remaining": max(0, total - answered),
    }


def next_item(db, user: Principal, session_id: str) -> dict[str, Any]:
    session_row = _fetch_session_row(db, session_id)
    _authorize_series(user, session_row)
    _ensure_blind_voter(user, session_row)
    if session_row["status"] != "open":
        raise Error(
            "blind_review_closed",
            409,
            session_id=session_id,
            session_status=session_row["status"],
        )
    total = int(session_row["item_count"] or 0)
    row = db.execute(
        """SELECT i.* FROM blind_review_item i
           WHERE i.session_id=?
             AND NOT EXISTS (
               SELECT 1 FROM blind_review_vote v
               WHERE v.session_id=i.session_id AND v.item_id=i.id
                 AND v.reviewer_id=?
             )
           ORDER BY i.position, i.id LIMIT 1""",
        (session_id, user.id),
    ).fetchone()
    progress = _progress_for(db, session_id, user.id, total)
    if row is None:
        return {
            "session_id": session_id,
            "title": session_row["title"],
            "done": True,
            "item": None,
            "progress": progress,
        }
    encoded_session = quote(str(session_id), safe="")
    encoded_item = quote(str(row["id"]), safe="")
    base_url = f"/api/v1/training/blind-reviews/{encoded_session}/items/{encoded_item}/image"
    return {
        "session_id": session_id,
        "title": session_row["title"],
        "done": False,
        "item": {
            "id": row["id"],
            "number": int(row["position"]) + 1,
            "prompt": row["prompt"] or "",
            "a_url": f"{base_url}/a",
            "b_url": f"{base_url}/b",
        },
        "progress": progress,
    }


def item_image_content(
    db,
    user: Principal,
    session_id: str,
    item_id: str,
    side: str,
    data_root: Path | str,
) -> tuple[bytes, str]:
    session_row = _fetch_session_row(db, session_id)
    _authorize_series(user, session_row)
    _ensure_blind_voter(user, session_row)
    if side not in ("a", "b"):
        raise Error("invalid_input", 422, fields=["side"])
    row = db.execute(
        "SELECT * FROM blind_review_item WHERE session_id=? AND id=?",
        (session_id, item_id),
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="blind_review_item", id=item_id)
    show_candidate = bool(row["a_is_candidate"]) == (side == "a")
    raw = row["candidate_image"] if show_candidate else row["base_image"]
    root = Path(data_root).resolve()
    try:
        _, resolved = library_paths.resolve_inside(
            root, raw, field="blind_review_image"
        )
    except Error:
        raise Error("not_found", 404, resource="blind_review_image", id=item_id) from None
    if not resolved.is_file():
        raise Error("not_found", 404, resource="blind_review_image", id=item_id)
    media_type = _IMAGE_MEDIA_TYPES.get(
        resolved.suffix.lower(), "application/octet-stream"
    )
    try:
        raw_bytes = resolved.read_bytes()
        sanitized = sanitize_image_bytes(raw_bytes, resolved.suffix.lower())
    except (OSError, ValueError) as exc:
        raise Error(
            "invalid_image",
            422,
            resource="blind_review_image",
            id=item_id,
            reason=f"unsupported_image_structure: {type(exc).__name__}",
        ) from None
    return sanitized, media_type


def submit_vote(db, user: Principal, session_id: str, body) -> dict[str, Any]:
    session_row = _fetch_session_row(db, session_id)
    _authorize_series(user, session_row)
    _ensure_blind_voter(user, session_row)
    if session_row["status"] != "open":
        raise Error(
            "blind_review_closed",
            409,
            session_id=session_id,
            session_status=session_row["status"],
        )
    item = db.execute(
        "SELECT * FROM blind_review_item WHERE session_id=? AND id=?",
        (session_id, body.item_id),
    ).fetchone()
    if item is None:
        raise Error(
            "not_found", 404, resource="blind_review_item", id=body.item_id
        )
    if body.vote not in VOTE_CHOICES:
        raise Error("invalid_input", 422, fields=["vote"])
    existing = db.execute(
        "SELECT * FROM blind_review_vote WHERE session_id=? AND item_id=? AND reviewer_id=?",
        (session_id, body.item_id, user.id),
    ).fetchone()
    stamp = now_iso()
    if existing is None:
        db.execute(
            """INSERT INTO blind_review_vote(
                   id,session_id,item_id,reviewer_id,reviewer,vote,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                "brv_" + uuid4().hex[:16],
                session_id,
                body.item_id,
                user.id,
                user.agent,
                body.vote,
                stamp,
                stamp,
            ),
        )
    else:
        db.execute(
            "UPDATE blind_review_vote SET vote=?, reviewer=?, updated_at=? "
            "WHERE session_id=? AND item_id=? AND reviewer_id=?",
            (body.vote, user.agent, stamp, session_id, body.item_id, user.id),
        )
    event_kind = (
        "training.blind_review.vote" if existing is None else "training.blind_review.vote_updated"
    )
    events.append(
        db,
        event_kind,
        session_id,
        {
            "session_id": session_id,
            "item_id": body.item_id,
            "reviewer_id": user.id,
            "reviewer": user.agent,
        },
        session_row["series_id"],
    )
    total = int(session_row["item_count"] or 0)
    return {
        "session_id": session_id,
        "item_id": body.item_id,
        "vote": body.vote,
        "recorded": True,
        "updated": existing is not None,
        "progress": _progress_for(db, session_id, user.id, total),
    }


def close_session(db, user: Principal, session_id: str) -> dict[str, Any]:
    row = _fetch_session_row(db, session_id)
    _authorize_series(user, row)
    if row["status"] == "closed":
        return {
            "session_id": session_id,
            "closed": True,
            "already_closed": True,
            "status": "closed",
            "closed_at": row["closed_at"],
        }
    stamp = now_iso()
    db.execute(
        "UPDATE blind_review_session SET status='closed', closed_by=?, closed_at=?, "
        "updated_at=? WHERE id=?",
        (user.agent, stamp, stamp, session_id),
    )
    events.append(
        db,
        "training.blind_review.closed",
        session_id,
        {"session_id": session_id, "closed_by": user.agent, "agent": user.agent},
        row["series_id"],
    )
    return {
        "session_id": session_id,
        "closed": True,
        "already_closed": False,
        "status": "closed",
        "closed_at": stamp,
    }


def _empty_counts() -> dict[str, int]:
    return dict.fromkeys(VOTE_CHOICES, 0)


def _table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _reviewer_scopes(db, reviewer_id: str) -> set[str]:
    if not _table_exists(db, "api_key"):
        return set()
    row = db.execute(
        "SELECT scopes FROM api_key WHERE id=?", (reviewer_id,)
    ).fetchone()
    if row is None:
        return set()
    try:
        scopes = json.loads(row["scopes"])
    except (TypeError, ValueError):
        return set()
    return {str(scope) for scope in scopes} if isinstance(scopes, list) else set()


def aggregate_session(
    db,
    user: Principal,
    session_id: str,
    *,
    include_unblinded: bool = False,
) -> dict[str, Any]:
    session_row = _fetch_session_row(db, session_id)
    _authorize_series(user, session_row)
    items = _item_rows(db, session_id)
    votes = _vote_rows(db, session_id)
    mapping = {item["id"]: bool(item["a_is_candidate"]) for item in items}
    unblinded_by_reviewer: dict[str, str] = {}
    for vote in votes:
        reviewer_id = vote["reviewer_id"]
        if reviewer_id in unblinded_by_reviewer:
            continue
        scopes = _reviewer_scopes(db, reviewer_id)
        if scopes & {"train", "admin"}:
            unblinded_by_reviewer[reviewer_id] = "organizer_scope"
        elif vote["reviewer"] == session_row["created_by"]:
            unblinded_by_reviewer[reviewer_id] = "session_creator"
    included_votes = votes
    unblinded_votes: list[dict[str, Any]] = []
    if not include_unblinded:
        included_votes = []
        for vote in votes:
            reason = unblinded_by_reviewer.get(vote["reviewer_id"])
            if reason is not None:
                unblinded_votes.append(
                    {
                        "item_id": vote["item_id"],
                        "reviewer_id": vote["reviewer_id"],
                        "reviewer": vote["reviewer"],
                        "vote": vote["vote"],
                        "reason": reason,
                    }
                )
            else:
                included_votes.append(vote)
    else:
        for vote in votes:
            reason = unblinded_by_reviewer.get(vote["reviewer_id"])
            if reason is not None:
                unblinded_votes.append(
                    {
                        "item_id": vote["item_id"],
                        "reviewer_id": vote["reviewer_id"],
                        "reviewer": vote["reviewer"],
                        "vote": vote["vote"],
                        "reason": reason,
                    }
                )
    counts = _empty_counts()
    candidate_wins = 0
    base_wins = 0
    ties = 0
    both_bad = 0
    skipped = 0
    per_item_counts: dict[str, dict[str, int]] = {
        item["id"]: _empty_counts() for item in items
    }
    by_reviewer: dict[str, dict[str, Any]] = {}
    for vote in included_votes:
        item_id = vote["item_id"]
        choice = vote["vote"]
        if item_id not in mapping or choice not in VOTE_CHOICES:
            continue
        counts[choice] += 1
        per_item_counts[item_id][choice] += 1
        reviewer_id = vote["reviewer_id"]
        bucket = by_reviewer.setdefault(
            reviewer_id,
            {
                "reviewer_id": reviewer_id,
                "reviewer": vote["reviewer"],
                "votes": 0,
                "candidate_wins": 0,
                "base_wins": 0,
                "ties": 0,
                "both_bad": 0,
                "skipped": 0,
            },
        )
        bucket["votes"] += 1
        bucket["reviewer"] = vote["reviewer"]
        if choice == "skip":
            skipped += 1
            bucket["skipped"] += 1
            continue
        if choice == "both_bad":
            both_bad += 1
            bucket["both_bad"] += 1
            continue
        if choice == "tie":
            ties += 1
            bucket["ties"] += 1
            continue
        voted_a = choice == "a"
        if voted_a == mapping[item_id]:
            candidate_wins += 1
            bucket["candidate_wins"] += 1
        else:
            base_wins += 1
            bucket["base_wins"] += 1
    total = len(included_votes)
    decided = total - skipped
    scored = candidate_wins + base_wins + ties
    preference = (candidate_wins + 0.5 * ties) / scored if scored else None
    if preference is None:
        conclusion = "undecided"
    elif preference > 0.5:
        conclusion = "candidate"
    elif preference < 0.5:
        conclusion = "base"
    else:
        conclusion = "tie"
    voted_items = sum(
        1 for counts_item in per_item_counts.values() if sum(counts_item.values()) > 0
    )
    per_item = []
    for item in items:
        item_counts = per_item_counts[item["id"]]
        a_is_candidate = bool(item["a_is_candidate"])
        item_candidate = (
            item_counts["a"] if a_is_candidate else item_counts["b"]
        )
        item_base = (
            item_counts["b"] if a_is_candidate else item_counts["a"]
        )
        per_item.append(
            {
                "item_id": item["id"],
                "pair_id": item["pair_id"],
                "a_is_candidate": a_is_candidate,
                "votes": sum(item_counts.values()),
                "counts": item_counts,
                "candidate_wins": item_candidate,
                "base_wins": item_base,
                "ties": item_counts["tie"],
                "both_bad": item_counts["both_bad"],
                "skipped": item_counts["skip"],
            }
        )
    return {
        "session_id": session_id,
        "title": session_row["title"],
        "status": session_row["status"],
        "mapping_source": "server_salt",
        "items_total": len(items),
        "items_voted": voted_items,
        "votes_received": total,
        "votes_total": len(votes),
        "unblinded_votes": unblinded_votes,
        "unblinded_count": len(unblinded_votes),
        "unblinded_excluded": bool(unblinded_votes) and not include_unblinded,
        "include_unblinded": bool(include_unblinded),
        "total": total,
        "voted": total,
        "decided": decided,
        "completed": bool(items) and voted_items == len(items),
        "reviewers": sorted(
            (
                {
                    "reviewer_id": bucket["reviewer_id"],
                    "reviewer": bucket["reviewer"],
                    "votes": bucket["votes"],
                }
                for bucket in by_reviewer.values()
            ),
            key=lambda item: (str(item["reviewer"]), item["reviewer_id"]),
        ),
        "reviewer_count": len(by_reviewer),
        "counts": counts,
        "candidate_wins": candidate_wins,
        "base_wins": base_wins,
        "ties": ties,
        "both_bad": both_bad,
        "skipped": skipped,
        "scored": scored,
        "candidate_win_rate": round(candidate_wins / scored, 4) if scored else None,
        "base_win_rate": round(base_wins / scored, 4) if scored else None,
        "tie_rate": round(ties / scored, 4) if scored else None,
        "preference_score": round(preference, 4) if preference is not None else None,
        "conclusion": conclusion,
        "per_item": per_item,
        "by_reviewer": list(by_reviewer.values()),
    }
