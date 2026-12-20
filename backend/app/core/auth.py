import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from uuid import uuid4

from fastapi import Depends, Request
from fastapi.security import HTTPBearer

from .errors import Error

SCOPES = {"read", "produce", "review", "models", "train", "voice", "admin"}


def key_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def provision(
    db, agent, scopes, deliver, series=None, rate_limit=60, daily_write_limit=1000
):
    """Send plaintext once to a caller-provided secret sink; return only the ID."""
    if not set(scopes) <= SCOPES or isinstance(series, str):
        raise ValueError("invalid scope")
    token = secrets.token_urlsafe(32)
    uid = uuid4().hex
    db.execute(
        "INSERT INTO api_key(id,key_hash,agent_name,scopes,series_scope,rate_limit,daily_write_limit) VALUES(?,?,?,?,?,?,?)",
        (
            uid,
            key_hash(token),
            agent,
            json.dumps(list(scopes)),
            None if series is None else json.dumps(list(series)),
            rate_limit,
            daily_write_limit,
        ),
    )
    deliver(token)
    return uid


@dataclass(frozen=True)
class Principal:
    id: str
    agent: str
    series: str | None
    scopes: frozenset[str] = frozenset()

    def check(self, series_id):
        if self.series is not None and series_id not in json.loads(self.series):
            raise Error("forbidden", 403)

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def require(scope):
    bearer = Depends(HTTPBearer(auto_error=False))

    def authenticate(request: Request, credentials=bearer):
        if not credentials:
            raise Error("unauthorized", 401)
        ip = request.client.host if request.client else ""
        with request.app.state.db.write() as db:
            row = db.execute(
                "SELECT * FROM api_key WHERE key_hash=? AND status='active'",
                (key_hash(credentials.credentials),),
            ).fetchone()
            if not row:
                raise Error("unauthorized", 401)
            scopes = json.loads(row["scopes"])
            if scope not in scopes or (
                "admin" in scopes and ip not in ("127.0.0.1", "::1")
            ):
                raise Error("forbidden", 403)
            now = time.time()
            minute, day = int(now // 60), int(now // 86400)
            hits = (row["hits"] if row["minute"] == minute else 0) + 1
            writes = (row["writes"] if row["day"] == day else 0) + int(
                request.method not in ("GET", "HEAD")
            )
            if hits > row["rate_limit"] or writes > row["daily_write_limit"]:
                raise Error("rate_limited", 429)
            db.execute(
                "UPDATE api_key SET last_ip=?,last_used_at=?,minute=?,hits=?,day=?,writes=? WHERE id=?",
                (ip, now, minute, hits, day, writes, row["id"]),
            )
            return Principal(
                row["id"], row["agent_name"], row["series_scope"], frozenset(scopes)
            )

    return authenticate
