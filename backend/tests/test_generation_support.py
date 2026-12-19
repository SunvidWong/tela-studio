"""Shared fixtures/helpers for the W2 generation tests.

Import the fixtures explicitly from the test modules, e.g.
``from test_generation_support import env, admin_env``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.jobs.queue import QueuePolicy
from app.jobs.scheduler import SchedulerConfig
from app.main import create_app

BASE = "/api/v1"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def mint(db, agent, scopes, series=None, **kwargs):
    holder: dict[str, str] = {}
    uid = provision(
        db,
        agent,
        scopes,
        lambda token: holder.update(token=token),
        series=series,
        **kwargs,
    )
    return uid, holder["token"]


def seed_core(app) -> None:
    with app.state.db.write() as db:
        db.execute("INSERT INTO series(id,name) VALUES('a','Series A')")
        db.execute("INSERT INTO episode(id,series_id) VALUES('e','a')")
        db.execute("INSERT INTO shot(id,episode_id) VALUES('s','e')")
        db.execute("INSERT INTO shot(id,episode_id) VALUES('s2','e')")
        db.execute(
            """INSERT INTO prompt_task(id,shot_id,type,prompt,status)
            VALUES('p','s','video','a prompt from task','submitted')"""
        )


class Env:
    def __init__(self, client: TestClient, app, tokens: dict[str, str], tmp_path: Path):
        self.client = client
        self.app = app
        self.tokens = tokens
        self.tmp_path = tmp_path

    @property
    def runtime(self):
        return self.app.state.generation

    @property
    def service(self):
        return self.runtime.service

    def headers(self, role: str, extra: dict | None = None) -> dict[str, str]:
        headers = bearer(self.tokens[role])
        if extra:
            headers.update(extra)
        return headers

    def get(self, role: str, path: str, **kwargs):
        return self.client.get(BASE + path, headers=self.headers(role), **kwargs)

    def post(self, role: str, path: str, key: str | None = None, **kwargs):
        headers = self.headers(role)
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.client.post(BASE + path, headers=headers, **kwargs)

    def put(self, role: str, path: str, **kwargs):
        return self.client.put(BASE + path, headers=self.headers(role), **kwargs)

    def patch(self, role: str, path: str, **kwargs):
        return self.client.patch(BASE + path, headers=self.headers(role), **kwargs)

    def provision(self, agent: str, scopes, series=None, **kwargs) -> str:
        with self.app.state.db.write() as db:
            _, token = mint(db, agent, scopes, series, **kwargs)
        self.tokens[agent] = token
        return token

    def fast_scheduler(self) -> None:
        self.runtime.queue.policy = QueuePolicy(
            aging_interval=0,
            backoff_base=0.001,
            backoff_cap=0.01,
            lease_ttl=30,
            max_attempts=self.runtime.queue.policy.max_attempts,
        )
        self.runtime.scheduler.config = SchedulerConfig(
            poll_interval=0.005,
            heartbeat_interval=0.05,
            defer_delay=0.01,
            job_timeout=30,
        )

    def run_job(self):
        return self.runtime.run_once()

    def db_rows(self, query: str, params=()):
        with self.app.state.db.connect() as db:
            return [dict(row) for row in db.execute(query, params).fetchall()]

    def render_sidecar(self, render_id: str) -> dict:
        path = self.runtime.output_dir / f"{render_id}.sidecar.json"
        return json.loads(path.read_text(encoding="utf8"))


@pytest.fixture
def env(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    with TestClient(app) as client:
        seed_core(app)
        tokens: dict[str, str] = {}
        with app.state.db.write() as db:
            for agent, scopes, series in [
                ("writer", ["produce", "read"], ["a"]),
                ("reader", ["read"], ["a"]),
                ("producer", ["produce"], ["a"]),
                ("models", ["models", "read"], None),
                ("other", ["produce", "read"], ["b"]),
            ]:
                _, token = mint(db, agent, scopes, series)
                tokens[agent] = token
        yield Env(client, app, tokens, tmp_path)


@pytest.fixture
def admin_env(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    # Local loopback client address so admin tokens satisfy the core auth guard.
    with TestClient(app, client=("127.0.0.1", 50123)) as client:
        seed_core(app)
        tokens: dict[str, str] = {}
        with app.state.db.write() as db:
            for agent, scopes, series in [
                ("admin", ["admin"], None),
                ("admin_reader", ["admin", "read", "produce"], None),
                ("writer", ["produce", "read"], ["a"]),
                ("reader", ["read"], ["a"]),
                ("producer", ["produce"], ["a"]),
                ("models", ["models", "read"], None),
            ]:
                _, token = mint(db, agent, scopes, series)
                tokens[agent] = token
        yield Env(client, app, tokens, tmp_path)


def parse_sse(response):
    events, ids = [], []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: ") :]))
        elif line.startswith("id: "):
            ids.append(int(line[len("id: ") :]))
    return events, ids
