"""Engine management API: list / probe / free, tela provisional state, scopes."""
from __future__ import annotations

import json
import os

import httpx
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

from app.engine.base import HealthReport
from app.engine.mock import MockEngine
from app.engine.tela import TelaAdapter
from app.generation.engines import EngineManager, default_tela_doctor_executable

SECRET = "sk-secret123456789"
TELA_SECRET = "sk-tela-super-secret-987654321"

HEALTH_READY = {
    "status": "ready",
    "ready": True,
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
}
MODEL_TELA = {
    "id": "tela",
    "object": "model",
    "owned_by": "tela",
    "capabilities": {
        "audio": False,
        "controlnet": False,
        "dials": False,
        "image": True,
        "video": False,
    },
}
DOCTOR_OK = {
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": ["Minimax-h3_int8.safetensors"],
        "text_encoders": ["text_encoder.safetensors"],
        "vaes": ["video_vae.safetensors"],
        "loras": [],
        "missing_components": [],
    },
}
DOCTOR_MISSING = {
    "ok": False,
    "version": "0.5.20",
    "abi_version": 5,
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": [],
        "text_encoders": [],
        "vaes": [],
        "loras": [],
        "missing_components": ["text_encoders", "vae"],
    },
}


def _tela_routes(*, version=HEALTH_READY, model=MODEL_TELA):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/health":
            return httpx.Response(200, json=version)
        if req.method == "GET" and req.url.path == "/v1/models/tela":
            return httpx.Response(200, json=model)
        if req.method == "POST" and req.url.path == "/free":
            return httpx.Response(200, json={"freed_mb": 0})
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "not_found",
                    "message": f"no route {req.method} {req.url.path}",
                    "param": None,
                    "type": "invalid_request_error",
                }
            },
        )

    return handler


def _mock_tela_adapter(handler, **kwargs) -> TelaAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return TelaAdapter("http://tela.test", client=client, **kwargs)


def _mount_tela(env, adapter: TelaAdapter) -> None:
    entry = env.runtime.engines.entries["tela"]
    entry._adapter = adapter
    env.runtime.engines.enable("tela", True)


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
    features = capability["features"]
    assert features["http_health"] == "yes" and features["http_free"] == "yes"
    assert features["v1_videos"] == "yes" and features["v1_images"] == "yes"
    assert features["metrics"] == "yes" and features["legacy_render"] == "no"
    assert features["audio_path"] == "unknown" and features["image"] == "unknown"
    assert features["video"] == "unknown" and features["sidecar"] == "unknown"
    assert capability["sync_render"] == "no"
    assert capability["async_render"] == "yes"
    assert capability["progress"] == "yes"
    assert capability["cancel"] == "yes"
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


# ---------------------------------------------------------------------------
# Tela wiring: defaults, env/config overrides, secrets, capabilities
# ---------------------------------------------------------------------------
def test_engine_manager_tela_default_8765_env_and_config_override(monkeypatch):
    for name in (
        "TELA_ENGINE_URL",
        "TELA_API_KEY",
        "TELA_API_KEY_HEADER",
        "TELA_DOCTOR_EXECUTABLE",
        "TELA_ENGINE_DOCTOR",
        "TELA_ALLOW_LEGACY_RENDER",
    ):
        monkeypatch.delenv(name, raising=False)

    manager = EngineManager()
    try:
        assert manager.tela_url == "http://127.0.0.1:8765"
        assert manager.tela_allow_legacy_render is False
        assert manager.entries["tela"].enabled is False
        assert manager.entries["tela"]._adapter is None  # lazy, no client/network
        adapter = manager.adapter("tela")
        assert isinstance(adapter, TelaAdapter)
        assert adapter.base_url == "http://127.0.0.1:8765"
        assert adapter.allow_legacy_render is False
        # engines.py derives the Windows default from default_workbench_root()
        # (D:/TelaStudio after #124, overridable via TELA_WORKBENCH_ROOT /
        # TELA_DATA_ROOT).  The hermetic test env has no override, and POSIX
        # never registers a default doctor binary.
        if os.name == "nt":
            assert adapter._doctor_executable == r"D:\TelaStudio\tools\tela\bin\tela.exe"
        else:
            assert adapter._doctor_executable is None
        adapter.close()
    finally:
        if manager.entries["tela"]._adapter is not None:
            manager.entries["tela"]._adapter.close()

    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765")
    env_manager = EngineManager()
    assert env_manager.tela_url == "http://127.0.0.1:18765"
    env_adapter = env_manager.adapter("tela")
    try:
        assert env_adapter.base_url == "http://127.0.0.1:18765"
    finally:
        env_adapter.close()

    monkeypatch.delenv("TELA_ENGINE_URL", raising=False)

    class Config:
        tela_url = "http://127.0.0.1:17777"

    config_manager = EngineManager(config=Config())
    assert config_manager.tela_url == "http://127.0.0.1:17777"
    explicit = EngineManager(tela_url="http://127.0.0.1:19999", config=Config())
    assert explicit.tela_url == "http://127.0.0.1:19999"
    # Environment overrides the config object; explicit argument wins over both.
    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765")
    assert EngineManager(config=Config()).tela_url == "http://127.0.0.1:18765"
    assert (
        EngineManager(tela_url="http://127.0.0.1:19999", config=Config()).tela_url
        == "http://127.0.0.1:19999"
    )


def test_default_tela_doctor_executable_follows_workbench_root(monkeypatch, tmp_path):
    root = tmp_path / "workbench"
    monkeypatch.setenv("TELA_WORKBENCH_ROOT", str(root))
    assert default_tela_doctor_executable() == str(
        root / "tools" / "tela" / "bin" / "tela.exe"
    )
    monkeypatch.delenv("TELA_WORKBENCH_ROOT", raising=False)
    monkeypatch.setenv("TELA_DATA_ROOT", str(root))
    assert default_tela_doctor_executable() == str(
        root / "tools" / "tela" / "bin" / "tela.exe"
    )


def test_runtime_passes_tela_env_options_and_defaults_to_8765(
    tmp_path, monkeypatch
):
    from app.core.config import Settings
    from app.main import create_app

    for name in (
        "TELA_ENGINE_URL",
        "TELA_API_KEY",
        "TELA_API_KEY_HEADER",
        "TELA_DOCTOR_EXECUTABLE",
        "TELA_ENGINE_DOCTOR",
        "TELA_ALLOW_LEGACY_RENDER",
        "TELA_TELA_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)

    app = create_app(Settings(data_root=tmp_path / "tela-defaults"))
    runtime = app.state.generation
    assert runtime.engines.tela_url == "http://127.0.0.1:8765"
    assert runtime.engines.tela_allow_legacy_render is False
    assert runtime.engines.entries["tela"].enabled is False

    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765/")
    monkeypatch.setenv("TELA_API_KEY", TELA_SECRET)
    monkeypatch.setenv("TELA_DOCTOR_EXECUTABLE", r"D:\TelaStudio\tools\tela\bin\tela.exe")
    monkeypatch.setenv("TELA_ALLOW_LEGACY_RENDER", "1")
    app2 = create_app(Settings(data_root=tmp_path / "tela-env"))
    runtime2 = app2.state.generation
    assert runtime2.engines.tela_url == "http://127.0.0.1:18765"
    assert runtime2.engines.tela_allow_legacy_render is True
    runtime2.engines.enable("tela", True)
    adapter = runtime2.engines.entries["tela"].adapter
    try:
        assert isinstance(adapter, TelaAdapter)
        assert adapter._api_key == TELA_SECRET
        assert adapter._doctor_executable == r"D:\TelaStudio\tools\tela\bin\tela.exe"
        assert adapter.allow_legacy_render is True
        assert TELA_SECRET not in repr(adapter)
        assert TELA_SECRET not in repr(runtime2.engines)
    finally:
        adapter.close()

    # A doctor path on C: is ignored (never executed); no crash and no leak.
    monkeypatch.delenv("TELA_DOCTOR_EXECUTABLE", raising=False)
    monkeypatch.setenv("TELA_ALLOW_LEGACY_RENDER", "0")
    c_manager = EngineManager(tela_doctor_executable=r"C:\Data\example\tela.exe")
    c_adapter = c_manager.adapter("tela")
    try:
        assert c_adapter._doctor_executable is None
        assert c_adapter.allow_legacy_render is False
    finally:
        c_adapter.close()


def test_runtime_config_object_overrides_tela_url(tmp_path, monkeypatch):
    from app.core.config import Settings
    from app.core.db import Database
    from app.generation.runtime import GenerationRuntime

    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765")
    settings = Settings(data_root=tmp_path / "cfg")
    runtime = GenerationRuntime(
        settings, Database(settings.db_path), tela_url="http://127.0.0.1:19999"
    )
    assert runtime.engines.tela_url == "http://127.0.0.1:19999"
    assert runtime.engines.tela_allow_legacy_render is False


def test_runtime_tela_yaml_config_override_and_env_precedence(
    tmp_path, monkeypatch
):
    from app.core.config import Settings
    from app.main import create_app

    for name in ("TELA_ENGINE_URL", "TELA_API_KEY", "TELA_TELA_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "tela:\n"
        "  engine_url: http://127.0.0.1:17777\n"
        "  allow_legacy_render: true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TELA_CONFIG", str(config_path))
    app = create_app(Settings(data_root=tmp_path / "cfg-file"))
    runtime = app.state.generation
    assert runtime.engines.tela_url == "http://127.0.0.1:17777"
    assert runtime.engines.tela_allow_legacy_render is True

    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765")
    monkeypatch.setenv("TELA_ALLOW_LEGACY_RENDER", "0")
    app2 = create_app(Settings(data_root=tmp_path / "cfg-env"))
    runtime2 = app2.state.generation
    assert runtime2.engines.tela_url == "http://127.0.0.1:18765"
    assert runtime2.engines.tela_allow_legacy_render is False


def test_api_engine_responses_never_leak_tela_api_key(env):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(
                200,
                json={**HEALTH_READY, "debug": f"key={TELA_SECRET}"},
            )
        if req.url.path == "/v1/models/tela":
            return httpx.Response(200, json=MODEL_TELA)
        return httpx.Response(
            503,
            json={
                "error": {
                    "code": "service_unavailable",
                    "message": f"boom {TELA_SECRET}",
                    "param": None,
                    "type": "service_unavailable_error",
                }
            },
        )

    adapter = _mock_tela_adapter(
        handler,
        api_key=TELA_SECRET,
        doctor_runner=lambda t: {"version": "0.5.20", "ok": True},
    )
    env.runtime.engines._tela_api_key = TELA_SECRET
    _mount_tela(env, adapter)

    listed = env.get("reader", "/engines")
    assert listed.status_code == 200
    tela = _by_id(listed.json())["tela"]
    assert tela["enabled"] is True
    assert tela["health"]["ok"] is True
    assert TELA_SECRET not in listed.text
    assert TELA_SECRET not in json.dumps(tela)
    assert TELA_SECRET not in repr(adapter)
    assert TELA_SECRET not in repr(env.runtime.engines)

    probed = env.post("producer", "/engines/tela/probe")
    assert probed.status_code == 200, probed.text
    assert TELA_SECRET not in probed.text
    assert TELA_SECRET not in json.dumps(probed.json())

    freed = env.post("producer", "/engines/tela/free")
    assert freed.status_code == 200, freed.text
    assert TELA_SECRET not in freed.text


def test_tela_probe_api_reports_adapter_capabilities_and_missing_models(env):
    adapter = _mock_tela_adapter(
        _tela_routes(),
        doctor_runner=lambda t: (1, json.dumps(DOCTOR_MISSING), "missing models"),
    )
    _mount_tela(env, adapter)
    probed = env.post("producer", "/engines/tela/probe")
    assert probed.status_code == 200, probed.text
    body = probed.json()
    assert body["probe_status"] == "error"
    assert body["provisional"] is True
    capability = body["capability"]
    assert capability["verified"] is False
    assert capability["async_render"] == "yes"
    assert capability["progress"] == "yes"
    assert capability["cancel"] == "yes"
    assert capability["sync_render"] == "no"
    assert capability["features"]["legacy_render"] == "no"
    assert capability["features"]["image"] == "yes"
    assert capability["features"]["video"] == "no"
    assert capability["features"]["audio_path"] == "no"
    assert set(capability["missing"]) == {"text_encoders", "vae", "checkpoint"}
    assert "models missing" in " ".join(capability["notes"])
    assert capability["error"] and "ok=false" in capability["error"]
    assert "missing" in capability["error"]

    # Re-probing after doctor is healthy reports verified capabilities.
    healthy = _mock_tela_adapter(
        _tela_routes(),
        doctor_runner=lambda t: DOCTOR_OK,
    )
    entry = env.runtime.engines.entries["tela"]
    entry._adapter = healthy
    env.runtime.engines.adapters["tela"] = healthy
    env.runtime.engines._health.clear()
    ok = env.post("producer", "/engines/tela/probe")
    assert ok.status_code == 200, ok.text
    ok_body = ok.json()
    assert ok_body["probe_status"] == "verified"
    assert ok_body["provisional"] is False
    ok_cap = ok_body["capability"]
    assert ok_cap["verified"] is True and ok_cap["missing"] == []
    assert ok_cap["version"] == "0.5.20" and ok_cap["abi_version"] == "5"
    assert ok_cap["async_render"] == "yes"
    assert ok_cap["progress"] == "yes"
    assert ok_cap["cancel"] == "yes"
    assert ok_cap["features"]["image"] == "yes"
    assert ok_cap["features"]["video"] == "no"


def test_tela_missing_doctor_executable_probe_is_unknown_not_crash(env):
    def missing_runner(args, env_vars, timeout):
        raise FileNotFoundError(str(args[0]))

    adapter = _mock_tela_adapter(
        _tela_routes(),
        doctor_executable=r"D:\TelaStudio\tools\tela\bin\tela.exe",
        cli_runner=missing_runner,
    )
    _mount_tela(env, adapter)
    probed = env.post("producer", "/engines/tela/probe")
    assert probed.status_code == 200, probed.text
    body = probed.json()
    capability = body["capability"]
    # Health/models still work; doctor stays unknown without crashing.
    assert body["health"]["ok"] is True
    assert capability["verified"] is False
    assert capability["missing"] == []
    assert capability["features"]["image"] == "yes"
    assert capability["async_render"] == "yes"
    assert capability["cancel"] == "yes"
    assert any("doctor --json failed" in note for note in capability["notes"])
    assert body["probe_status"] == "provisional"
