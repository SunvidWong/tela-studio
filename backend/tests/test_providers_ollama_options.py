"""OllamaProvider think/options/timeout/retry pass-through (fake transport)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.providers.base import ProviderError, ProviderTimeout
from app.providers.ollama import (
    OllamaProvider,
    normalize_ollama_options,
    read_ollama_env,
)

MSG = [{"role": "user", "content": "hi"}]


def _response(content="ok", **extra):
    message = {"content": content, **extra.pop("message_extra", {})}
    return httpx.Response(
        200,
        json={
            "model": "v",
            "message": message,
            "prompt_eval_count": 2,
            "eval_count": 3,
            **extra,
        },
    )


def test_think_and_options_defaults_and_per_call_override():
    payloads: list[dict] = []

    def handle(req):
        payloads.append(json.loads(req.content))
        return _response()

    provider = OllamaProvider(
        ["v"],
        think=True,
        options={"temperature": 0.2, "num_ctx": 4096, "num_predict": 128},
        transport=httpx.MockTransport(handle),
    )
    provider.chat(MSG, "v")
    assert payloads[-1]["think"] is True
    assert payloads[-1]["options"] == {
        "temperature": 0.2,
        "num_ctx": 4096,
        "num_predict": 128,
    }

    provider.chat(MSG, "v", think=False, options={"num_predict": 16, "stop": ["\n"]})
    assert payloads[-1]["think"] is False
    assert payloads[-1]["options"] == {
        "temperature": 0.2,
        "num_ctx": 4096,
        "num_predict": 16,
        "stop": ["\n"],
    }
    # provider defaults are not mutated by a per-call override
    provider.chat(MSG, "v")
    assert payloads[-1]["think"] is True
    assert payloads[-1]["options"]["num_predict"] == 128


def test_think_and_options_omitted_when_unset():
    payloads: list[dict] = []

    def handle(req):
        payloads.append(json.loads(req.content))
        return _response()

    provider = OllamaProvider(["v"], transport=httpx.MockTransport(handle))
    provider.chat(MSG, "v")
    assert "think" not in payloads[-1]
    assert "options" not in payloads[-1]

    provider.chat(MSG, "v", options={"num_ctx": 2048})
    assert "think" not in payloads[-1]
    assert payloads[-1]["options"] == {"num_ctx": 2048}


def test_thinking_response_is_parsed_as_metadata():
    def handle(req):
        return _response(message_extra={"thinking": "step by step"})

    provider = OllamaProvider(["v"], transport=httpx.MockTransport(handle))
    result = provider.chat(MSG, "v", think=True)
    assert result.text == "ok"
    assert result.raw["thinking_present"] is True
    assert result.raw["thinking_chars"] == len("step by step")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"think": "maybe"},
        {"options": {"temperature": 5}},
        {"options": {"num_ctx": "big"}},
        {"options": {"num_ctx": True}},
        {"options": {"stop": {"bad": 1}}},
        {"options": ["not", "a", "dict"]},
    ],
)
def test_invalid_think_or_options_rejected(kwargs):
    with pytest.raises(ProviderError):
        OllamaProvider(["v"], **kwargs)


def test_invalid_per_call_options_and_unknown_extras():
    provider = OllamaProvider(
        ["v"], transport=httpx.MockTransport(lambda req: _response())
    )
    with pytest.raises(ProviderError):
        provider.chat(MSG, "v", options={"temperature": -1})
    with pytest.raises(ProviderError):
        provider.chat(MSG, "v", bogus=1)


def test_normalize_options_passthrough_unknown_scalars():
    assert normalize_ollama_options({"temperature": 0.1, "mirostat": 2, "flag": True}) == {
        "temperature": 0.1,
        "mirostat": 2,
        "flag": True,
    }
    assert normalize_ollama_options({}) is None
    with pytest.raises(ProviderError):
        normalize_ollama_options({"temperature": float("nan")})


def test_timeout_retries_and_http_503_retry():
    calls = {"n": 0}

    def flaky(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("refused")
        return _response()

    provider = OllamaProvider(
        ["v"],
        retries=1,
        retry_backoff=0,
        transport=httpx.MockTransport(flaky),
    )
    assert provider.chat(MSG, "v").text == "ok"
    assert calls["n"] == 2

    statuses = {"n": 0}

    def busy(req):
        statuses["n"] += 1
        if statuses["n"] == 1:
            return httpx.Response(503, json={"error": "busy"})
        return _response()

    provider = OllamaProvider(
        ["v"],
        retries=1,
        retry_backoff=0,
        transport=httpx.MockTransport(busy),
    )
    assert provider.chat(MSG, "v").text == "ok"
    assert statuses["n"] == 2

    # 5xx (non 502/503) is not retried
    count = {"n": 0}

    def broken(req):
        count["n"] += 1
        return httpx.Response(500, text="boom")

    provider = OllamaProvider(
        ["v"],
        retries=2,
        retry_backoff=0,
        transport=httpx.MockTransport(broken),
    )
    with pytest.raises(ProviderError):
        provider.chat(MSG, "v")
    assert count["n"] == 1


def test_timeout_exhausts_retries():
    calls = {"n": 0}

    def slow(req):
        calls["n"] += 1
        raise httpx.ConnectTimeout("slow")

    provider = OllamaProvider(
        ["v"],
        retries=1,
        retry_backoff=0,
        transport=httpx.MockTransport(slow),
    )
    with pytest.raises(ProviderTimeout):
        provider.chat(MSG, "v")
    assert calls["n"] == 2


def test_post_read_timeout_is_not_retried_to_avoid_duplicate_billing():
    calls = {"n": 0}

    def slow(req):
        calls["n"] += 1
        raise httpx.ReadTimeout("slow")

    provider = OllamaProvider(
        ["v"],
        retries=2,
        retry_backoff=0,
        transport=httpx.MockTransport(slow),
    )
    with pytest.raises(ProviderTimeout):
        provider.chat(MSG, "v")
    assert calls["n"] == 1


def test_get_read_timeout_is_retried():
    calls = {"n": 0}

    def flaky_tags(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"models": [{"name": "v"}]})

    provider = OllamaProvider(
        ["v"],
        retries=1,
        retry_backoff=0,
        transport=httpx.MockTransport(flaky_tags),
    )
    assert provider.list_models() == ["v"]
    assert calls["n"] == 2


def test_ollama_provider_maps_unspecified_host_to_loopback():
    for raw, expected_host in (
        ("http://0.0.0.0:11434", "127.0.0.1"),
        ("0.0.0.0:11434", "127.0.0.1"),
        ("http://[::]:11434", "127.0.0.1"),
    ):
        provider = OllamaProvider(["v"], base_url=raw)
        assert provider.url.host == expected_host
        assert provider.local is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"retries": -1},
        {"retries": 11},
        {"retries": True},
        {"timeout": 0},
        {"retry_backoff": -1},
    ],
)
def test_invalid_client_settings_rejected(kwargs):
    with pytest.raises(ProviderError):
        OllamaProvider(["v"], **kwargs)


def test_read_ollama_env_prefix_fallback_and_overrides(monkeypatch):
    monkeypatch.setenv("TELA_OLLAMA_THINK", "0")
    monkeypatch.setenv("TELA_OLLAMA_NUM_PREDICT", "64")
    monkeypatch.setenv("TELA_OLLAMA_OPTIONS", json.dumps({"temperature": 0.3}))
    monkeypatch.setenv("TELA_OLLAMA_TIMEOUT", "90")
    monkeypatch.setenv("TELA_OLLAMA_RETRIES", "2")
    monkeypatch.setenv("TELA_OLLAMA_RETRY_BACKOFF", "0.25")
    settings = read_ollama_env("TELA_OLLAMA")
    assert settings == {
        "think": False,
        "options": {"temperature": 0.3, "num_predict": 64},
        "timeout": 90.0,
        "retries": 2,
        "retry_backoff": 0.25,
    }

    monkeypatch.setenv("TELA_VLM_THINK", "1")
    monkeypatch.setenv("TELA_VLM_NUM_CTX", "8192")
    merged = read_ollama_env("TELA_VLM", fallback_prefix="TELA_OLLAMA")
    assert merged["think"] is True
    assert merged["options"] == {
        "temperature": 0.3,
        "num_predict": 64,
        "num_ctx": 8192,
    }

    monkeypatch.setenv("TELA_OLLAMA_OPTIONS", "not-json")
    with pytest.raises(ProviderError):
        read_ollama_env("TELA_OLLAMA")
    monkeypatch.setenv("TELA_OLLAMA_OPTIONS", "{}")
    monkeypatch.setenv("TELA_OLLAMA_TIMEOUT", "nope")
    with pytest.raises(ProviderError):
        read_ollama_env("TELA_OLLAMA")


def test_vlm_runner_passes_ollama_env(monkeypatch):
    from app.reviews.vlm_runner import LazyVlmRunner

    monkeypatch.setenv("TELA_OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("TELA_VLM_THINK", "0")
    monkeypatch.setenv("TELA_VLM_OPTIONS", json.dumps({"num_predict": 32, "temperature": 0.1}))
    monkeypatch.setenv("TELA_VLM_MAX_FRAMES", "2")
    monkeypatch.setenv("TELA_VLM_TIMEOUT", "600")
    runner = LazyVlmRunner(SimpleNamespace())
    provider = runner._construct_provider("ollama", "qwen3-vl:8b")
    assert provider is not None
    assert provider.think is False
    assert provider.options == {"num_predict": 32, "temperature": 0.1}
    assert provider.vision_models == frozenset({"qwen3-vl:8b"})
