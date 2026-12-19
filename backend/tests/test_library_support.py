"""Shared fixtures/helpers for the Library / Operations API tests (not a test module)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

BASE = "/api/v1"

TOKEN_SCOPES = {
    "reader": ["read"],
    "writer_only": ["produce"],
    "producer": ["produce", "read"],
    "models": ["models", "read"],
    "trainer": ["train", "read"],
    "voicer": ["voice", "read"],
    "admin": ["admin", "read"],
}


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "tela"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50001)) as client:
        with app.state.db.write() as db:
            db.execute("INSERT INTO series(id,name) VALUES('s1','Ollie')")
            db.execute("INSERT INTO series(id,name) VALUES('s2','Other')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('ep1','s1')")
            for name, scopes in TOKEN_SCOPES.items():

                def deliver(token, name=name):
                    tokens[name] = token

                provision(
                    db,
                    name,
                    scopes,
                    deliver,
                    rate_limit=100_000,
                    daily_write_limit=100_000,
                )
        yield SimpleNamespace(
            client=client,
            app=app,
            tokens=tokens,
            tmp_path=tmp_path,
            root=root,
        )


def auth(ctx, role: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[role]}


def headers(ctx, role: str, key: str | None = None) -> dict[str, str]:
    result = auth(ctx, role)
    if key is not None:
        result["Idempotency-Key"] = key
    return result


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def write(root, relative: str, data: bytes):
    from pathlib import Path

    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def event_types(ctx) -> list[str]:
    with ctx.app.state.db.connect() as db:
        return [
            row["type"] for row in db.execute("SELECT type FROM event ORDER BY cursor")
        ]


def events_of(ctx, kind: str) -> list[dict]:
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM event WHERE type=? ORDER BY cursor", (kind,)
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        items.append(item)
    return items


def add_token(ctx, name: str, scopes, series=None) -> None:
    with ctx.app.state.db.write() as db:
        provision(
            db,
            name,
            scopes,
            lambda token: ctx.tokens.__setitem__(name, token),
            series=series,
            rate_limit=100_000,
            daily_write_limit=100_000,
        )
