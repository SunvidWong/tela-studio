import hashlib
import json

from .errors import Error


def request_digest(content) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def lookup(db, scope, key, content):
    """Return ``(body, status)`` for a replay, or ``None`` when unseen."""

    if key is None:
        return None
    if not key.strip():
        raise Error("invalid_key", 422)
    row = db.execute(
        "SELECT * FROM idempotency WHERE scope=? AND key=?", (scope, key)
    ).fetchone()
    if not row:
        return None
    if row["content_hash"] != request_digest(content):
        raise Error("idempotency_conflict")
    return json.loads(row["response_json"]), row["status"]


def remember(db, scope, key, content, body, status):
    """Store a response for later replays (call within Database.write)."""

    if key is None:
        return None
    if not key.strip():
        raise Error("invalid_key", 422)
    db.execute(
        "INSERT OR REPLACE INTO idempotency(scope,key,content_hash,response_json,status) "
        "VALUES(?,?,?,?,?)",
        (
            scope,
            key,
            request_digest(content),
            json.dumps(body, ensure_ascii=False),
            status,
        ),
    )
    return body


def execute(db, scope, key, content, action):
    """Call within Database.write; action returns (JSON value, HTTP status)."""
    if key is None:
        return action()
    if not key.strip():
        raise Error("invalid_key", 422)
    digest = request_digest(content)
    row = db.execute(
        "SELECT * FROM idempotency WHERE scope=? AND key=?", (scope, key)
    ).fetchone()
    if row:
        if row["content_hash"] != digest:
            raise Error("idempotency_conflict")
        return json.loads(row["response_json"]), row["status"]
    body, status = action()
    db.execute(
        "INSERT INTO idempotency(scope,key,content_hash,response_json,status) VALUES(?,?,?,?,?)",
        (scope, key, digest, json.dumps(body), status),
    )
    return body, status
