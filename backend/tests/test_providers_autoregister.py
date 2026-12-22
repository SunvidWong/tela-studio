"""ProviderRuntime startup auto-registration (env/config driven, fake HTTP)."""

from __future__ import annotations

import asyncio
import json
import threading
import time

import httpx
import pytest
from test_generation_support import env  # noqa: F401 (pytest fixture)

from app.core.config import Settings
from app.generation.provider_runtime import ProviderRuntime
from app.main import create_app


def _ollama_tags(models):
    def handle(req):
        assert req.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": name} for name in models]})

    return handle


def test_auto_register_ollama_success_and_provider_visibility(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    payloads = []

    def handle(req):
        if req.url.path == "/api/tags":
            return _ollama_tags(["qwen3-vl:8b", "qwen3.5:27b", "qwen3.5:27b-cloud"])(req)
        assert req.url.path == "/api/chat"
        payloads.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "message": {"content": "ok"},
                "prompt_eval_count": 1,
                "eval_count": 1,
            },
        )

    transport = httpx.MockTransport(handle)
    status = env.runtime.providers.auto_register(transport=transport)
    assert status["ran"] is True
    assert status["entries"] and status["entries"][0]["id"] == "ollama"
    entry = status["entries"][0]
    assert entry["registered"] is True and entry["ok"] is True
    assert entry["source"] == "env:OLLAMA_HOST"
    assert set(entry["models"]) == {"qwen3-vl:8b", "qwen3.5:27b"}
    assert entry["vision_models"] == ["qwen3-vl:8b"]
    assert entry["error"] is None
    # cloud tags on a local host are never auto-registered
    assert "qwen3.5:27b-cloud" not in entry["models"]

    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    payload = listing.json()
    providers = {p["id"]: p for p in payload["providers"]}
    assert set(providers) == {"fake", "ollama"}
    assert providers["ollama"]["kind"] == "OllamaProvider"
    assert providers["ollama"]["local"] is True
    assert providers["ollama"]["models"] == entry["models"]
    assert payload["registration"]["ran"] is True
    assert payload["registration"]["entries"][0]["id"] == "ollama"

    models = env.get("reader", "/providers/ollama/models")
    assert models.status_code == 200
    assert models.json()["ok"] is True
    assert models.json()["models"] == entry["models"]
    tested = env.post("models", "/providers/ollama/test")
    assert tested.status_code == 200 and tested.json()["ok"] is True

    # auto-registered provider keeps the client settings from env
    assert len(payloads) == 0


def test_auto_register_ollama_allowlist_vision_and_client_env(env, monkeypatch):
    monkeypatch.setenv("TELA_OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("TELA_OLLAMA_MODELS", "qwen3.5:27b, qwen3-vl:8b")
    monkeypatch.setenv("TELA_OLLAMA_VISION_MODELS", "qwen3-vl:8b,not-in-list")
    monkeypatch.setenv("TELA_OLLAMA_THINK", "false")
    monkeypatch.setenv("TELA_OLLAMA_NUM_PREDICT", "64")
    monkeypatch.setenv("TELA_OLLAMA_OPTIONS", json.dumps({"temperature": 0.2}))
    captured = []

    def handle(req):
        if req.url.path == "/api/tags":
            return _ollama_tags(["qwen3.5:27b", "qwen3-vl:8b", "other:7b"])(req)
        captured.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "message": {"content": "ok"},
                "prompt_eval_count": 1,
                "eval_count": 1,
            },
        )

    transport = httpx.MockTransport(handle)
    status = env.runtime.providers.auto_register(transport=transport)
    entry = status["entries"][0]
    assert entry["registered"] is True
    assert entry["models"] == ["qwen3.5:27b", "qwen3-vl:8b"]
    assert entry["vision_models"] == ["qwen3-vl:8b"]

    provider = env.runtime.providers.provider("ollama")
    assert provider.think is False
    assert provider.options == {"temperature": 0.2, "num_predict": 64}
    result = provider.chat(
        [{"role": "user", "content": "hi"}], "qwen3.5:27b"
    )
    assert result.text == "ok"
    assert captured[-1]["think"] is False
    assert captured[-1]["options"] == {"temperature": 0.2, "num_predict": 64}


def test_auto_register_ollama_unreachable_is_graceful(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")

    def handle(req):
        raise httpx.ConnectError("refused")

    status = env.runtime.providers.auto_register(transport=httpx.MockTransport(handle))
    assert status["ran"] is True
    entry = status["entries"][0]
    assert entry["id"] == "ollama"
    assert entry["ok"] is False and entry["registered"] is False
    assert "unreachable" in entry["error"]
    assert env.runtime.providers.ids() == ["fake"]
    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    assert [p["id"] for p in listing.json()["providers"]] == ["fake"]
    assert listing.json()["registration"]["entries"][0]["ok"] is False


def test_auto_register_ollama_unspecified_host_maps_to_loopback_and_local(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    seen = {}

    def handle(req):
        seen["host"] = req.url.host
        return _ollama_tags(["qwen3.5:27b", "qwen3.5:27b-cloud"])(req)

    status = env.runtime.providers.auto_register(transport=httpx.MockTransport(handle))
    entry = status["entries"][0]
    assert entry["registered"] is True
    assert seen["host"] == "127.0.0.1"
    assert entry["models"] == ["qwen3.5:27b"]
    assert "qwen3.5:27b-cloud" not in entry["models"]
    provider = env.runtime.providers.provider("ollama")
    assert provider.url.host == "127.0.0.1"
    assert provider.local is True


def test_auto_register_ollama_invalid_model_list_is_graceful(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")

    def handle(req):
        return httpx.Response(200, json={"unexpected": True})

    status = env.runtime.providers.auto_register(transport=httpx.MockTransport(handle))
    entry = status["entries"][0]
    assert entry["ok"] is False and "invalid ollama model list" in entry["error"]


def test_auto_register_online_provider_missing_key_and_success(env, monkeypatch):
    spec = [
        {
            "id": "dashscope",
            "base_url": "https://dashscope.example/v1",
            "models": ["qwen-max", "qwen-vl-max"],
            "vision_models": ["qwen-vl-max"],
            "api_key_env": "TELA_TEST_DASHSCOPE_KEY",
        }
    ]
    monkeypatch.setenv("TELA_ONLINE_PROVIDERS", json.dumps(spec))
    monkeypatch.delenv("TELA_TEST_DASHSCOPE_KEY", raising=False)
    secret = "sk-super-secret-123456"

    def handle(req):
        assert req.headers["authorization"] == "Bearer " + secret
        assert req.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={"data": [{"id": "qwen-max"}, {"id": "qwen-vl-max"}, {"id": "hidden"}]},
        )

    transport = httpx.MockTransport(handle)
    first = env.runtime.providers.auto_register(transport=transport)
    entry = first["entries"][0]
    assert entry["id"] == "dashscope"
    assert entry["ok"] is False and entry["registered"] is False
    assert "credential" in entry["error"] or "missing" in entry["error"]
    assert "sk-super-secret" not in json.dumps(first)
    assert "dashscope" not in env.runtime.providers.ids()

    monkeypatch.setenv("TELA_TEST_DASHSCOPE_KEY", secret)
    second = env.runtime.providers.auto_register(transport=transport, force=True)
    entry = second["entries"][0]
    assert entry["ok"] is True and entry["registered"] is True
    assert entry["models"] == ["qwen-max", "qwen-vl-max"]
    assert entry["api_key_env"] == "TELA_TEST_DASHSCOPE_KEY"
    provider = env.runtime.providers.provider("dashscope")
    assert provider.local is False
    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    assert secret not in listing.text
    providers = {p["id"]: p for p in listing.json()["providers"]}
    assert providers["dashscope"]["local"] is False
    assert providers["dashscope"]["models"] == ["qwen-max", "qwen-vl-max"]
    tested = env.post("models", "/providers/dashscope/test")
    assert tested.status_code == 200 and tested.json()["ok"] is True


def test_auto_register_openai_compatible_shorthand(env, monkeypatch):
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_BASE_URL", "https://api.example/v1")
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_MODELS", "model-a,model-b")
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_PROVIDER_ID", "my-online")
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_API_KEY", "key-value")

    def handle(req):
        assert req.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]})

    status = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(handle)
    )
    entry = status["entries"][0]
    assert entry["id"] == "my-online"
    assert entry["registered"] is True and entry["models"] == ["model-a", "model-b"]
    assert "my-online" in env.runtime.providers.ids()


def test_online_provider_probes_run_concurrently(env, monkeypatch):
    barrier = threading.Barrier(2)
    specs = [
        {
            "id": "p1",
            "base_url": "https://one.example/v1",
            "models": ["m"],
            "api_key_env": "TELA_TEST_P1_KEY",
        },
        {
            "id": "p2",
            "base_url": "https://two.example/v1",
            "models": ["m"],
            "api_key_env": "TELA_TEST_P2_KEY",
        },
    ]
    monkeypatch.setenv("TELA_ONLINE_PROVIDERS", json.dumps(specs))
    monkeypatch.setenv("TELA_TEST_P1_KEY", "k1")
    monkeypatch.setenv("TELA_TEST_P2_KEY", "k2")

    def handle(req):
        # Sequential probing would deadlock here until the barrier times out.
        barrier.wait(timeout=2.0)
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    status = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(handle)
    )
    assert [entry["id"] for entry in status["entries"]] == ["p1", "p2"]
    assert all(entry["registered"] for entry in status["entries"])
    assert set(env.runtime.providers.ids()) == {"fake", "p1", "p2"}


def test_auto_register_disabled_and_idempotent(env, monkeypatch):
    calls = {"n": 0}

    def handle(req):
        calls["n"] += 1
        return _ollama_tags(["m"])(req)

    monkeypatch.setenv("TELA_PROVIDER_AUTOREGISTER", "off")
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    disabled = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(handle)
    )
    assert disabled["enabled"] is False and disabled["ran"] is False
    assert calls["n"] == 0
    assert env.runtime.providers.ids() == ["fake"]

    fresh = ProviderRuntime(
        env.app.state.db, db_path=str(env.app.state.db.path)
    )
    monkeypatch.delenv("TELA_PROVIDER_AUTOREGISTER")
    status = fresh.auto_register(transport=httpx.MockTransport(handle))
    assert status["entries"][0]["registered"] is True
    assert calls["n"] == 1
    # second call without force does not probe again
    again = fresh.auto_register(transport=httpx.MockTransport(handle))
    assert again == status
    assert calls["n"] == 1
    fresh.close()


def test_lifespan_calls_auto_register_and_no_config_is_noop(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    calls = []
    original = ProviderRuntime.auto_register

    def spy(self, **kwargs):
        calls.append(kwargs)
        return original(self, **kwargs)

    monkeypatch.setattr(ProviderRuntime, "auto_register", spy)
    app = create_app(Settings(data_root=tmp_path / "noop"))
    with TestClient(app):
        pass
    assert len(calls) == 1
    assert app.state.generation.providers.ids() == ["fake"]
    status = app.state.generation.providers.registration_status()
    assert status["ran"] is False and status["entries"] == []
    assert status["reason"] == "no provider config env"


@pytest.mark.asyncio
async def test_lifespan_auto_register_does_not_block_event_loop(tmp_path, monkeypatch):
    from app.core.config import Settings
    from app.main import create_app

    gate = threading.Event()
    started = threading.Event()
    ticks = {"n": 0}

    def slow_auto_register(self, **kwargs):
        started.set()
        gate.wait(timeout=3)
        return self.registration_status()

    monkeypatch.setattr(ProviderRuntime, "auto_register", slow_auto_register)
    app = create_app(Settings(data_root=tmp_path / "nonblocking"))

    async def release():
        await asyncio.sleep(0.05)
        gate.set()

    async def ticker():
        while not gate.is_set():
            ticks["n"] += 1
            await asyncio.sleep(0.005)

    releaser = asyncio.create_task(release())
    tick_task = asyncio.create_task(ticker())
    t0 = time.monotonic()
    async with app.router.lifespan_context(app):
        pass
    elapsed = time.monotonic() - t0
    await releaser
    await tick_task
    assert started.is_set()
    assert ticks["n"] > 0, "event loop was blocked by auto_register"
    assert elapsed < 1.5
