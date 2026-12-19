import hashlib
import json

from .errors import Error


def execute(db, scope, key, content, action):
    """Call within Database.write; action returns (JSON value, HTTP status)."""
    if key is None:
        return action()
    if not key.strip():
        raise Error("invalid_key", 422)
    digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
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
