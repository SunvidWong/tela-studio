"""Shared helpers for the W3 Agent / MCP / Auth E2E tests.

Only test helpers live here; no test functions are collected from this module.
All servers are FastAPI ``create_app`` instances backed by a tmp_path
``TELA_DATA_ROOT`` and a local TestClient / in-process ``httpx.ASGITransport``.
No real network calls, LLM, ffmpeg or tela binaries are used.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.audio.qa import AudioMeasurements
from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app
from app.reviews import migrations as review_migrations
from app.reviews import repository as review_repository
from test_pipeline_support import make_valid_storyboard

BASE = "/api/v1"
TARGET_SENTENCE = "Hello, Ollie!"
GOOD_PROMPT = (
    "integrated_multimodal_description:\n"
    "3dsrx, Ollie hops across the sunny beach and spots a shell.\n"
    "overall_soundscape: gentle ocean waves and seagulls.\n"
    "non_diegetic_music: playful ukulele melody.\n"
    "timeline: beats 0-4s, 4-8s, 8-12.25s."
)
INVALID_PROMPT = "no required fields and no timeline marker"

# role -> (agent name, scopes, series scope, provision kwargs)
ROLE_SPECS: dict[str, tuple[str, list[str], list[str] | None, dict[str, Any]]] = {
    "admin": ("admin", ["admin", "read", "produce", "models"], None, {}),
    "writer": ("writer", ["produce", "read"], ["s1"], {}),
    "reader": ("reader", ["read"], ["s1"], {}),
    "reviewer": ("reviewer", ["review", "read"], ["s1"], {}),
    "models": ("models", ["models", "read"], None, {}),
    "voice": ("voice", ["voice"], None, {}),
    "trainer": ("trainer", ["train"], None, {}),
    "other": ("other", ["produce", "read"], ["s2"], {}),
    "producer_only": ("producer_only", ["produce"], ["s1"], {}),
    "limited": ("limited", ["read"], None, {"rate_limit": 0}),
    "write_limited": (
        "write_limited",
        ["produce", "read"],
        ["s1"],
        {"daily_write_limit": 0},
    ),
}


def seed_tokens(app) -> dict[str, str]:
    """Provision one API key per role through the real core auth helper."""
    tokens: dict[str, str] = {}
    with app.state.db.write() as db:
        for role, (agent, scopes, series, kwargs) in ROLE_SPECS.items():
            options = dict(kwargs)
            def deliver(token, role=role):
                tokens[role] = token

            provision(
                db,
                agent,
                list(scopes),
                deliver,
                None if series is None else list(series),
                rate_limit=options.pop("rate_limit", 100000),
                daily_write_limit=options.pop("daily_write_limit", 100000),
                **options,
            )
    return tokens


def bearer(token: str, *, key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": "Bearer " + token}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


class RestEnv:
    def __init__(self, app, client, tokens: dict[str, str], tmp_path: Path):
        self.app = app
        self.client = client
        self.tokens = tokens
        self.tmp_path = Path(tmp_path)

    def h(self, role: str | None = None, key: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if role is not None:
            headers["Authorization"] = "Bearer " + self.tokens[role]
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    def get(self, role: str | None, path: str, **kwargs):
        return self.client.get(BASE + path, headers=self.h(role), **kwargs)

    def post(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return self.client.post(BASE + path, headers=self.h(role, key), json=json, **kwargs)

    def put(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return self.client.put(BASE + path, headers=self.h(role, key), json=json, **kwargs)

    def patch(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return self.client.patch(BASE + path, headers=self.h(role, key), json=json, **kwargs)


@contextmanager
def rest_env(tmp_path, *, client_host=("127.0.0.1", 50123)):
    app = create_app(Settings(data_root=Path(tmp_path) / "tela"))
    with TestClient(app, client=client_host) as client:
        yield RestEnv(app, client, seed_tokens(app), Path(tmp_path))


class AsyncEnv:
    def __init__(self, app, http: httpx.AsyncClient, tokens: dict[str, str], tmp_path: Path):
        self.app = app
        self.http = http
        self.tokens = tokens
        self.tmp_path = Path(tmp_path)

    def h(self, role: str | None = None, key: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if role is not None:
            headers["Authorization"] = "Bearer " + self.tokens[role]
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    async def request(
        self,
        method: str,
        role: str | None,
        path: str,
        *,
        key: str | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ):
        merged = self.h(role, key)
        if headers:
            merged.update(headers)
        return await self.http.request(method, BASE + path, headers=merged, **kwargs)

    async def get(self, role: str | None, path: str, **kwargs):
        return await self.request("GET", role, path, **kwargs)

    async def post(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return await self.request("POST", role, path, key=key, json=json, **kwargs)

    async def put(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return await self.request("PUT", role, path, key=key, json=json, **kwargs)

    async def patch(self, role: str | None, path: str, *, json=None, key=None, **kwargs):
        return await self.request("PATCH", role, path, key=key, json=json, **kwargs)


@asynccontextmanager
async def async_env(tmp_path):
    app = create_app(Settings(data_root=Path(tmp_path) / "tela"))
    async with app.router.lifespan_context(app):
        tokens = seed_tokens(app)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://tela.test", trust_env=False
        ) as http:
            yield AsyncEnv(app, http, tokens, Path(tmp_path))


def storyboard_payload(shot_ids, **kwargs) -> dict[str, Any]:
    storyboard = make_valid_storyboard(
        list(shot_ids),
        targets=kwargs.pop("targets", (TARGET_SENTENCE,)),
        characters=kwargs.pop("characters", ("ollie", "pinch")),
        **kwargs,
    )
    return storyboard.model_dump(mode="json")


def create_series_episode(
    env: RestEnv,
    *,
    series_id: str = "s1",
    role: str = "writer",
    segment_count: int = 2,
) -> dict[str, Any]:
    series = env.post(
        role,
        "/series",
        json={
            "id": series_id,
            "name": f"Series {series_id}",
            "characters": ["ollie", "pinch"],
            "segment_count": segment_count,
        },
    )
    assert series.status_code == 201, series.text
    episode = env.post(
        role,
        f"/series/{series_id}/episodes",
        json={"title": "Ep1", "target_sentences": [TARGET_SENTENCE]},
    )
    assert episode.status_code == 201, episode.text
    episode_doc = episode.json()
    return {
        "series": series.json(),
        "episode": episode_doc,
        "episode_id": episode_doc["id"],
        "shots": [shot["id"] for shot in episode_doc["shots"]],
    }


def write_valid_script(
    env: RestEnv,
    episode_id: str,
    shot_ids: list[str],
    *,
    role: str = "writer",
    expected_version: int = 0,
    script: dict[str, Any] | None = None,
    key: str | None = None,
):
    payload = script if script is not None else storyboard_payload(shot_ids)
    validated = env.post(
        role,
        f"/episodes/{episode_id}/script:validate",
        json={"script": payload},
    )
    assert validated.status_code == 200, validated.text
    written = env.put(
        role,
        f"/episodes/{episode_id}/script",
        json={"expected_version": expected_version, "script": payload},
        key=key,
    )
    return validated, written, payload


def create_prompt_task(
    env: RestEnv,
    episode_id: str,
    shot_id: str,
    *,
    role: str = "writer",
    key: str | None = None,
):
    response = env.post(
        role,
        f"/episodes/{episode_id}/prompt-tasks",
        json={"type": "video", "shot_ids": [shot_id]},
        key=key,
    )
    assert response.status_code == 201, response.text
    return response.json()["tasks"][0]


def submit_prompt(
    env: RestEnv,
    task_id: str,
    *,
    prompt: str = GOOD_PROMPT,
    key: str | None = None,
    role: str = "writer",
):
    claim_key = f"claim-{task_id}"
    claim = env.post(role, f"/prompt-tasks/{task_id}/claim", key=claim_key)
    assert claim.status_code == 200, claim.text
    grant = claim.json()
    body = {
        "lease_token": grant["lease_token"],
        "expected_version": grant["expected_version"],
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": grant["nonce"],
        "signature": grant["signature"],
        "prompt": prompt,
    }
    submit_key = key or f"submit-{task_id}"
    response = env.put(role, f"/prompt-tasks/{task_id}", json=body, key=submit_key)
    assert response.status_code == 200, response.text
    return grant, response.json()


def prepare_rendered_shot(env: RestEnv, *, prompt: str = GOOD_PROMPT) -> dict[str, Any]:
    base = create_series_episode(env)
    episode_id = base["episode_id"]
    shot_id = base["shots"][0]
    _validate, written, _payload = write_valid_script(env, episode_id, base["shots"])
    assert written.status_code == 200, written.text
    task = create_prompt_task(env, episode_id, shot_id)
    grant, submitted = submit_prompt(env, task["id"], prompt=prompt)
    render = env.post(
        "writer",
        f"/shots/{shot_id}/render",
        json={"type": "video", "seed": 7},
        key=f"render-{task['id']}",
    )
    assert render.status_code == 202, render.text
    outcome = env.app.state.generation.run_once()
    assert outcome is not None and outcome.state == "succeeded"
    render_doc = render.json()
    return {
        **base,
        "task": task,
        "grant": grant,
        "submitted": submitted,
        "render": render_doc,
        "render_id": render_doc["render_id"],
        "job_id": render_doc["job_id"],
        "outcome": outcome,
    }


def open_pending_review(
    app,
    subject_type: str,
    subject_id: str,
    gate: str,
    expected_version: int,
    **kwargs,
):
    review_migrations.ensure_schema(app.state.db)
    with app.state.db.write() as db:
        return review_repository.open_review(
            db, subject_type, subject_id, gate, expected_version, **kwargs
        )


class FakeAudioProbe:
    """Deterministic probe returning passing Q1a measurements."""

    def __init__(self, **overrides):
        values = dict(
            duration_sec=12.2,
            integrated_lufs=-16.0,
            true_peak_db=-1.5,
            max_volume_db=-2.0,
            mean_volume_db=-20.0,
            silence_segments=(),
            silence_available=True,
            clipping_samples=0,
            has_audio_stream=True,
            sample_rate=48000,
            channels=2,
        )
        values.update(overrides)
        self.values = values

    def probe(self, path: str) -> AudioMeasurements:
        return AudioMeasurements(path=path, **self.values)


def parse_sse(response) -> tuple[list[dict[str, Any]], list[int]]:
    events: list[dict[str, Any]] = []
    ids: list[int] = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: ") :]))
        elif line.startswith("id: "):
            ids.append(int(line[len("id: ") :]))
    return events, ids
