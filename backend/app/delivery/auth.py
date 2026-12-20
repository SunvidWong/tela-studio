"""Scope dependencies for the Delivery API.

Core ``app.core.auth.require(scope)`` checks a single scope.  ``approve`` and
``dialogue-check`` need "either of these scopes", so this module reuses the
same ``api_key`` table, ``key_hash`` and ``Principal`` semantics while
accepting any scope in a set.  Rate limiting / daily write limits and the
local-only admin rule mirror :mod:`app.core.auth`.
"""

from __future__ import annotations

import json
import time

from fastapi import Depends, Request
from fastapi.security import HTTPBearer

from ..core.auth import Principal, key_hash
from ..core.errors import Error

LOCAL_HOSTS = ("127.0.0.1", "::1")


def require_any(*scopes: str):
    wanted = set(scopes)
    if not wanted:
        raise ValueError("require_any needs at least one scope")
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
            granted = set(json.loads(row["scopes"]))
            if not (granted & wanted) or (
                "admin" in granted and ip not in LOCAL_HOSTS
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
                row["id"], row["agent_name"], row["series_scope"], frozenset(granted)
            )

    return authenticate
