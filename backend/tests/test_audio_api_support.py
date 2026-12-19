"""Shared fixtures/helpers for the audio API tests (not a test module)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.audio_api import AudioAdapters, include_audio_router
from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

BASE = "/api/v1"
FUTURE = "2099-01-01T00:00:00+00:00"
PAST = "2000-01-01T00:00:00+00:00"
CONSENT_HASH = "a" * 64

STORYBOARD = {
    "beats": [
        {
            "start_frame": 0,
            "end_frame": 147,
            "text": "Hello Ollie, let us begin.",
            "speaker": "ollie",
        },
        {
            "start_frame": 147,
            "end_frame": 294,
            "text": "Great work today!",
            "speaker": "ollie",
        },
    ]
}

TOKEN_SCOPES = {
    "reader": ["read"],
    "producer": ["produce", "read"],
    "voicer": ["voice", "read"],
    "voice_only": ["voice"],
    "trainer": ["train", "read"],
    "admin": ["admin", "read"],
}


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Settings(data_root=tmp_path))
    include_audio_router(app)
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with app.state.db.write() as db:
            db.execute("INSERT INTO series(id,name) VALUES('s1','Ollie')")
            db.execute("INSERT INTO series(id,name) VALUES('s2','Other')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('ep1','s1')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('ep2','s2')")
            db.execute(
                "INSERT INTO shot(id,episode_id,storyboard_json) VALUES('sh1','ep1',?)",
                (json.dumps(STORYBOARD),),
            )
            db.execute(
                "INSERT INTO shot(id,episode_id,storyboard_json) VALUES('sh2','ep2',?)",
                (json.dumps(STORYBOARD),),
            )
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
            client=client, app=app, tokens=tokens, tmp_path=tmp_path
        )


def auth(ctx, name: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[name]}


def headers(ctx, name: str, key: str | None = None) -> dict[str, str]:
    result = auth(ctx, name)
    if key:
        result["Idempotency-Key"] = key
    return result


def add_token(ctx, name: str, scopes, series=None, **kwargs) -> None:
    with ctx.app.state.db.write() as db:
        provision(
            db,
            name,
            scopes,
            lambda token: ctx.tokens.__setitem__(name, token),
            series=series,
            rate_limit=100_000,
            daily_write_limit=100_000,
            **kwargs,
        )


def set_adapters(ctx, adapters: AudioAdapters) -> None:
    ctx.app.state.audio_adapters = adapters


def voice_body(**overrides):
    body = {
        "name": "Ollie Voice",
        "role": "ollie",
        "language": "en",
        "description": "bright child voice",
        "style": "cheerful",
        "ref_audio_path": "library/voices/ollie_ref.wav",
        "consent_hash": CONSENT_HASH,
        "consent_scope": ["dubbing", "clone"],
        "expires_at": FUTURE,
    }
    body.update(overrides)
    return body


def create_voice(ctx, **overrides):
    response = ctx.client.post(
        BASE + "/voices", json=voice_body(**overrides), headers=auth(ctx, "voicer")
    )
    assert response.status_code == 201, response.text
    return response.json()


def event_types(ctx) -> list[str]:
    with ctx.app.state.db.connect() as db:
        return [
            row["type"]
            for row in db.execute("SELECT type FROM event ORDER BY cursor")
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
