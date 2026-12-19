"""Engine management API: list / probe / free, tela provisional state, scopes."""
from __future__ import annotations

from app.engine.base import HealthReport
from app.engine.mock import MockEngine
from app.engine.tela import TelaAdapter
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

SECRET = "sk-secret123456789"


class FlakyEngine:
    """Engine stub whose every surface fails and mentions a secret."""

    name = "flaky"

    def __init__(self, *, explode_health: bool = False):
        self.free_calls = 0
        self.explode_health = explode_health

    def probe(self):
        raise RuntimeError(f"probe failed key={SECRET}")

    def health(self):
        if self.explode_health:
            raise RuntimeError(f"connect failed token={SECRET}")
        return HealthReport(ok=False, status="down", error=f"connect failed token={SECRET}")

    def free(self):
        self.free_calls += 1
        raise RuntimeError(f"free failed Bearer {SECRET}")

    def render(self, spec, *, cancel=None, on_progress=None):  # pragma: no cover
        raise RuntimeError("flaky render")


def _by_id(payload):
    return {item["id"]: item for item in payload}


def test_default_engines_mock_and_provisional_tela(env, monkeypatch):
    def _no_network(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("tela adapter must not touch the network while disabled")

    monkeypatch.setattr(TelaAdapter, "health", _no_network)
    monkeypatch.setattr(TelaAdapter, "probe", _no_network)

    response = env.get("reader", "/engines")
    assert response.status_code == 200
    engines = _by_id(response.json())
    assert set(engines) == {"mock", "tela"}

    mock = engines["mock"]
    assert mock["type"] == "mock" and mock["enabled"] is True
    assert mock["health"]["ok"] is True and mock["health"]["status"] == "ok"
    assert mock["probe_status"] == "not_probed" and mock["capability"] is None
    assert mock["provisional"] is False

    tela = engines["tela"]
    assert tela["type"] == "tela" and tela["enabled"] is False
    assert tela["provisional"] is True and tela["probe_status"] == "provisional"
    # Never pretends to be healthy, and advertises unverified/unknown capability.
    assert tela["health"]["ok"] is False and tela["health"]["status"] == "disabled"
    capability = tela["capability"]
    assert capability["verified"] is False
    assert capability["features"]["http_render"] == "unknown"
    assert capability["sync_render"] == "unknown"
    assert capability["progress"] == "unknown"
    # Lazy construction: the HTTP client for tela is never even created.
    assert env.runtime.engines.entries["tela"]._adapter is None


def test_probe_and_free_mock(env):
    probe = env.post("producer", "/engines/mock/probe")
    assert probe.status_code == 200, probe.text
    body = probe.json()
    assert body["id"] == "mock" and body["type"] == "mock" and body["enabled"] is True
    assert body["probe_status"] == "verified"
    assert body["provisional"] is False
    capability = body["capability"]
    assert capability["engine"] == "mock" and capability["version"] == "mock-1.0"
    assert capability["verified"] is True
    assert capability["features"]["sidecar"] == "yes"

    listed = _by_id(env.get("reader", "/engines").json())
    assert listed["mock"]["probe_status"] == "verified"
    assert listed["mock"]["capability"]["verified"] is True

    adapter = env.runtime.engines.entries["mock"].adapter
    assert isinstance(adapter, MockEngine) and adapter.free_calls == 0
    freed = env.post("producer", "/engines/mock/free")
    assert freed.status_code == 200
    payload = freed.json()
    assert payload["engine"] == "mock" and payload["ok"] is True
    assert payload["freed_mb"] == 0 and payload["error"] is None
    assert adapter.free_calls == 1


def test_tela_disabled_is_409_and_unknown_engine_404(env):
    for path in ("/engines/tela/probe", "/engines/tela/free"):
        response = env.post("producer", path)
        assert response.status_code == 409
        assert response.json()["code"] == "engine_disabled"
    for path in ("/engines/missing/probe", "/engines/missing/free"):
        response = env.post("producer", path)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"


def test_engine_scope_enforcement(env):
    assert env.client.get("/api/v1/engines").status_code == 401
    assert env.post("reader", "/engines/mock/probe").status_code == 403
    assert env.post("reader", "/engines/mock/free").status_code == 403
    assert env.client.post(
        "/api/v1/engines/mock/probe",
        headers={"Authorization": "Bearer not-a-real-token"},
    ).status_code == 401
    assert env.get("reader", "/engines").status_code == 200


def test_admin_token_can_probe_and_free_locally(admin_env):
    assert admin_env.post("admin", "/engines/mock/probe").status_code == 200
    assert admin_env.post("admin", "/engines/mock/free").status_code == 200
    # loopback admin token can also read the list when it carries the read scope
    assert admin_env.get("admin_reader", "/engines").status_code == 200


def test_admin_token_from_non_loopback_is_forbidden(env):
    env.provision("admin", ["admin"])
    env.provision("admin_producer", ["admin", "produce", "read"])
    for role in ("admin", "admin_producer"):
        assert env.post(role, "/engines/mock/probe").status_code == 403
        assert env.post(role, "/engines/mock/free").status_code == 403


def test_injected_failing_engine_degrades_gracefully(env):
    flaky = FlakyEngine()
    env.runtime.register_engine("flaky", flaky, type="custom")
    exploding = FlakyEngine(explode_health=True)
    env.runtime.register_engine("exploding", exploding, type="custom")

    listed = _by_id(env.get("reader", "/engines").json())
    assert listed["flaky"]["health"]["ok"] is False
    assert listed["flaky"]["health"]["status"] == "down"
    assert listed["flaky"]["probe_status"] == "not_probed"
    assert listed["exploding"]["health"]["ok"] is False
    assert listed["exploding"]["health"]["status"] == "error"
    # Secrets are redacted in every surfaced error string.
    text = env.get("reader", "/engines").text
    assert SECRET not in text

    probe = env.post("producer", "/engines/flaky/probe")
    assert probe.status_code == 200, probe.text
    body = probe.json()
    assert body["probe_status"] == "error"
    assert body["provisional"] is True
    assert SECRET not in probe.text
    events = env.db_rows(
        "SELECT type, target, payload_json, series_id FROM event WHERE target='flaky'"
    )
    assert [e["type"] for e in events] == ["engine.down"]
    assert SECRET not in events[0]["payload_json"]
    assert events[0]["series_id"] is None

    freed = env.post("producer", "/engines/flaky/free")
    assert freed.status_code == 200
    assert freed.json()["ok"] is False and SECRET not in freed.text
    assert flaky.free_calls == 1


def test_registered_engine_joins_scheduler_mapping(env):
    secondary = MockEngine(name="secondary")
    env.runtime.register_engine("secondary", secondary, type="mock")
    assert env.runtime.scheduler.engines["secondary"] is secondary
    probe = env.post("producer", "/engines/secondary/probe")
    assert probe.status_code == 200
    assert probe.json()["probe_status"] == "verified"
