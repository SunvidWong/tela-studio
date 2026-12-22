"""Local Strata provider, auto-registration, translation/VLM wiring (fake HTTP)."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import httpx
import pytest
from test_generation_support import env  # noqa: F401 (pytest fixture)

from app.audio_api.errors import AdapterEgressBlocked
from app.audio_api.translation import (
    ProviderTranslator,
    TranslationRequest,
    UnconfiguredTranslator,
    build_translation_adapter,
)
from app.core.config import Settings
from app.providers.base import ProviderError, ProviderNotConfigured, Usage
from app.providers.routing import RouteResolver, SeriesPolicy, Target, TaskRoute
from app.providers.secrets import SecretRef
from app.providers.strata import (
    StrataKeyRef,
    StrataProvider,
    is_lan_or_loopback_host,
    normalize_strata_base_url,
    probe_strata_models,
    read_strata_env,
    strata_configured,
)
from app.reviews.vlm_runner import LazyVlmRunner

MSG = [{"role": "user", "content": "你好"}]
FMT = {
    "type": "json_schema",
    "json_schema": {"name": "reply", "schema": {"type": "object"}},
}
PNG = b"\x89PNG\r\n\x1a\n"
MODEL = "qwen4-35b-a3b-ultra"
STRATA_MODELS_PAYLOAD = {
    "object": "list",
    "data": [
        {
            "id": MODEL,
            "object": "model",
            "owned_by": "strata",
            "architecture": {
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
            },
        },
        {"id": "text-only-model", "object": "model", "owned_by": "strata"},
    ],
}


def _write_json(path, data, mtime=None):
    path.write_text(json.dumps(data), encoding="utf8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def test_strata_provider_chat_vision_local_and_reasoning(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_STRATA_TEST_KEY", "dummy-secret")
    seen = {}

    def handle(req):
        assert req.headers["authorization"] == "Bearer dummy-secret"
        if req.url.path == "/v1/models":
            return httpx.Response(200, json=STRATA_MODELS_PAYLOAD)
        assert req.url.path == "/v1/chat/completions"
        data = json.loads(req.content)
        seen["payload"] = data
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "model": MODEL,
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "ok",
                            "reasoning_content": "thinking briefly",
                        },
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    provider = StrataProvider(
        [MODEL],
        base_url="http://127.0.0.1:8083",
        api_key_ref=SecretRef("TELA_STRATA_TEST_KEY", tmp_path),
        vision_models=[MODEL],
        transport=httpx.MockTransport(handle),
    )
    assert provider.local is True
    assert provider.url.host == "127.0.0.1"
    assert provider.list_models() == [MODEL]
    assert provider.test_connection() is True
    frame = tmp_path / "畫面 一.png"
    frame.write_bytes(PNG)
    result = provider.chat(MSG, MODEL, FMT, frames=[frame])
    assert result.text == "ok"
    assert result.usage == Usage(5, 7)
    assert result.model_snapshot == MODEL
    assert result.request_id == "chatcmpl-1"
    assert result.raw["thinking_present"] is True
    assert result.raw["thinking_chars"] == len("thinking briefly")
    payload = seen["payload"]
    assert payload["response_format"] == FMT
    assert payload["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )


def test_strata_provider_host_classification_and_url_normalization():
    assert normalize_strata_base_url("0.0.0.0:8083") == "http://127.0.0.1:8083"
    assert normalize_strata_base_url("http://127.0.0.1:8081/v1") == (
        "http://127.0.0.1:8081/v1"
    )
    with pytest.raises(ProviderError):
        normalize_strata_base_url("http://user:pass@127.0.0.1:8083")
    with pytest.raises(ProviderError):
        normalize_strata_base_url("ftp://127.0.0.1:8083")

    for host in ("127.0.0.1", "localhost", "::1", "127.0.0.1", "192.168.1.5", "host.local"):
        assert is_lan_or_loopback_host(host) is True
    for host in ("8.8.8.8", "api.example.com", ""):
        assert is_lan_or_loopback_host(host) is False

    public = StrataProvider(
        [MODEL],
        base_url="https://strata.example/v1",
        api_key_ref=StrataKeyRef(api_key_env="TELA_STRATA_TEST_KEY_PUBLIC"),
    )
    assert public.local is False
    loopback = StrataProvider(
        [MODEL],
        base_url="0.0.0.0:8083",
        api_key_ref=StrataKeyRef(api_key_env="TELA_STRATA_TEST_KEY_LOCAL"),
    )
    assert loopback.local is True and loopback.url.host == "127.0.0.1"


def test_strata_key_ref_sources_rotation_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_STRATA_API_KEY", "env-secret-value")
    ref = StrataKeyRef(secret_root=tmp_path)
    assert ref.resolve() == "env-secret-value"
    assert ref.describe() == "env:TELA_STRATA_API_KEY"
    assert "env-secret-value" not in repr(ref)

    monkeypatch.delenv("TELA_STRATA_API_KEY")
    (tmp_path / "TELA_STRATA_API_KEY").write_text("secret-file-value\n", encoding="utf8")
    assert StrataKeyRef(secret_root=tmp_path).resolve() == "secret-file-value"

    plain = tmp_path / "key.txt"
    plain.write_text("plain-key\n", encoding="utf8")
    assert StrataKeyRef(api_key_file=str(plain)).resolve() == "plain-key"

    instance_file = tmp_path / "instance.json"
    _write_json(instance_file, {"port": 8083, "api_key": "instance-key"})
    assert StrataKeyRef(api_key_file=str(instance_file)).resolve() == "instance-key"

    state_file = tmp_path / "state.json"
    _write_json(
        state_file,
        {"serving": {"apiKey": "sk-state-secret"}, "setup": {"complete": True}},
    )
    state_ref = StrataKeyRef(state_file=str(state_file))
    assert state_ref.resolve() == "sk-state-secret"
    assert state_ref.describe() == "file:TELA_STRATA_STATE_FILE"
    assert state_ref.instance_port() is None

    # Directory mode: newest valid instance JSON wins; invalid files are skipped.
    instances = tmp_path / "native-instances"
    instances.mkdir()
    _write_json(instances / "old.json", {"port": 18501, "api_key": "old-key"}, 1000)
    _write_json(instances / "new.json", {"port": 8083, "api_key": "new-key"}, 2000)
    (instances / "bad.json").write_text("{not-json", encoding="utf8")
    os.utime(instances / "bad.json", (3000, 3000))
    _write_json(instances / "nokey.json", {"port": 8083}, 4000)
    dir_ref = StrataKeyRef(instance_dir=str(instances))
    assert dir_ref.resolve() == "new-key"
    assert dir_ref.instance_port() == 8083
    assert dir_ref.describe() == "dir:TELA_STRATA_INSTANCE_DIR"
    assert "new-key" not in repr(dir_ref)

    # Engine reload writes a newer key; the next resolve follows it without restart.
    _write_json(
        instances / "rotated.json", {"port": 8083, "api_key": "rotated-key"}, 5000
    )
    assert dir_ref.resolve() == "rotated-key"

    missing = StrataKeyRef(api_key_file=str(tmp_path / "nope.json"))
    with pytest.raises(ProviderNotConfigured):
        missing.resolve()
    bad_file = tmp_path / "bad-key.txt"
    bad_file.write_text("not ascii \u00e9\n", encoding="utf8")
    with pytest.raises(ProviderNotConfigured):
        StrataKeyRef(api_key_file=str(bad_file)).resolve()
    empty_dir = tmp_path / "empty-instances"
    empty_dir.mkdir()
    with pytest.raises(ProviderNotConfigured):
        StrataKeyRef(instance_dir=str(empty_dir)).resolve()


def test_read_strata_env_base_url_instance_port_and_validation(tmp_path, monkeypatch):
    instances = tmp_path / "native-instances"
    instances.mkdir()
    _write_json(instances / "a.json", {"port": 8083, "api_key": "k"})
    monkeypatch.setenv("TELA_STRATA_INSTANCE_DIR", str(instances))
    monkeypatch.setenv("TELA_STRATA_MODELS", "model-a, model-b")
    monkeypatch.setenv("TELA_STRATA_VISION_MODELS", "model-b")
    monkeypatch.setenv("TELA_STRATA_TIMEOUT", "120")
    monkeypatch.setenv("TELA_STRATA_RETRIES", "2")
    monkeypatch.setenv("TELA_STRATA_PROBE_TIMEOUT", "1.5")
    cfg = read_strata_env()
    assert cfg["base_url"] == "http://127.0.0.1:8083"
    assert cfg["models"] == ["model-a", "model-b"]
    assert cfg["vision_models"] == ["model-b"]
    assert cfg["timeout"] == 120.0 and cfg["retries"] == 2
    assert cfg["probe_timeout"] == 1.5
    assert cfg["api_key"].resolve() == "k"
    assert strata_configured() == (True, "env:TELA_STRATA_INSTANCE_DIR")

    monkeypatch.setenv("TELA_PROVIDER_STRATA_BASE_URL", "0.0.0.0:8081/v1")
    assert read_strata_env()["base_url"] == "http://127.0.0.1:8081/v1"

    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8081/v1")
    assert read_strata_env()["base_url"] == "http://127.0.0.1:8081/v1"

    monkeypatch.setenv("TELA_STRATA_TIMEOUT", "nope")
    with pytest.raises(ProviderError):
        read_strata_env()
    monkeypatch.delenv("TELA_STRATA_TIMEOUT")
    monkeypatch.setenv("TELA_STRATA_RETRIES", "99")
    with pytest.raises(ProviderError):
        read_strata_env()
    monkeypatch.delenv("TELA_STRATA_RETRIES")
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "ftp://bad")
    with pytest.raises(ProviderError):
        read_strata_env()


def test_read_strata_env_defaults_to_lan_share_8080(monkeypatch):
    monkeypatch.setenv("TELA_STRATA_API_KEY", "default-url-key")
    cfg = read_strata_env()
    assert cfg["base_url"] == "http://127.0.0.1:8080/v1"

    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8080/v1")
    assert read_strata_env()["base_url"] == "http://127.0.0.1:8080/v1"


def test_auto_register_strata_default_lan_share_discovers_models(env, monkeypatch):
    monkeypatch.setenv("TELA_STRATA_API_KEY", "lan-share-secret")
    seen = []

    def handle(req):
        seen.append((req.url.host, req.url.port, req.url.path, req.headers.get("authorization")))
        assert req.headers["authorization"] == "Bearer lan-share-secret"
        return httpx.Response(200, json=STRATA_MODELS_PAYLOAD)

    status = env.runtime.providers.auto_register(transport=httpx.MockTransport(handle))
    entry = status["entries"][0]
    assert entry["id"] == "strata"
    assert entry["source"] == "env:TELA_STRATA_API_KEY"
    assert entry["registered"] is True and entry["ok"] is True
    assert entry["models"] == [MODEL, "text-only-model"]
    assert entry["vision_models"] == [MODEL]
    assert entry["discovered_models"] == [MODEL, "text-only-model"]
    assert entry["api_key_source"] == "env:TELA_STRATA_API_KEY"
    assert "lan-share-secret" not in json.dumps(status)
    assert seen == [("127.0.0.1", 8080, "/v1/models", "Bearer lan-share-secret")]
    provider = env.runtime.providers.provider("strata")
    assert provider.local is True
    assert provider.url.host == "127.0.0.1" and provider.url.port == 8080
    listing = env.get("reader", "/providers")
    assert "lan-share-secret" not in listing.text
    providers = {p["id"]: p for p in listing.json()["providers"]}
    assert providers["strata"]["local"] is True
    assert providers["strata"]["models"] == [MODEL, "text-only-model"]


def test_probe_strata_models_errors_do_not_leak_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_STRATA_TEST_KEY", "probe-secret-value")
    ref = SecretRef("TELA_STRATA_TEST_KEY", tmp_path)

    def check(handler, expected):
        transport = httpx.MockTransport(handler)
        with pytest.raises(ProviderError) as exc:
            probe_strata_models(
                "http://127.0.0.1:8083/v1", ref, transport=transport, timeout=1.0
            )
        assert expected in str(exc.value)
        assert "probe-secret-value" not in str(exc.value)

    def unauthorized(req):
        assert req.headers["authorization"] == "Bearer probe-secret-value"
        return httpx.Response(401, json={"error": {"message": "Invalid API key"}})

    check(unauthorized, "strata HTTP 401")
    check(lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")), "unreachable")
    check(lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "timed out")
    check(lambda req: httpx.Response(200, json={"unexpected": True}), "invalid strata model list")

    seen = {}

    def ok(req):
        seen["path"] = req.url.path
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json=STRATA_MODELS_PAYLOAD)

    found = probe_strata_models(
        "http://127.0.0.1:8081/v1",
        ref,
        transport=httpx.MockTransport(ok),
        timeout=1.0,
    )
    assert seen == {"path": "/v1/models", "auth": "Bearer probe-secret-value"}
    assert found == [
        {"id": MODEL, "vision": True},
        {"id": "text-only-model", "vision": False},
    ]


def test_auto_register_strata_state_file_vision_and_visibility(env, monkeypatch):
    state_file = env.tmp_path / "state.json"
    _write_json(state_file, {"serving": {"apiKey": "sk-strata-state-secret"}})
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8081/v1")
    monkeypatch.setenv("TELA_STRATA_STATE_FILE", str(state_file))
    monkeypatch.setenv("TELA_STRATA_MODELS", MODEL)
    calls = []

    def handle(req):
        calls.append((req.url.path, req.headers.get("authorization")))
        assert req.headers["authorization"] == "Bearer sk-strata-state-secret"
        assert req.url.path == "/v1/models"
        return httpx.Response(200, json=STRATA_MODELS_PAYLOAD)

    status = env.runtime.providers.auto_register(transport=httpx.MockTransport(handle))
    assert status["ran"] is True
    assert len(status["entries"]) == 1
    entry = status["entries"][0]
    assert entry["id"] == "strata"
    assert entry["kind"] == "StrataProvider"
    assert entry["source"] == "env:TELA_STRATA_BASE_URL"
    assert entry["registered"] is True and entry["ok"] is True
    assert entry["models"] == [MODEL]
    assert entry["vision_models"] == [MODEL]
    assert entry["discovered_models"] == [MODEL, "text-only-model"]
    assert entry["api_key_source"] == "file:TELA_STRATA_STATE_FILE"
    assert "sk-strata-state-secret" not in json.dumps(status)

    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    assert "sk-strata-state-secret" not in listing.text
    payload = listing.json()
    providers = {p["id"]: p for p in payload["providers"]}
    assert set(providers) == {"fake", "strata"}
    assert providers["strata"]["kind"] == "StrataProvider"
    assert providers["strata"]["local"] is True
    assert providers["strata"]["models"] == [MODEL]
    assert payload["registration"]["entries"][0]["id"] == "strata"

    models = env.get("reader", "/providers/strata/models")
    assert models.status_code == 200 and models.json()["ok"] is True
    assert models.json()["models"] == [MODEL]
    tested = env.post("models", "/providers/strata/test")
    assert tested.status_code == 200 and tested.json()["ok"] is True
    assert calls


def test_auto_register_strata_instance_dir_derives_port_and_rotates_key(env, monkeypatch):
    instances = env.tmp_path / "native-instances"
    instances.mkdir()
    instance = instances / "inst.json"
    _write_json(instance, {"port": 8083, "api_key": "instance-secret-1"})
    monkeypatch.setenv("TELA_STRATA_INSTANCE_DIR", str(instances))
    seen = []

    def handle(req):
        seen.append(
            (
                req.url.host,
                req.url.port,
                req.url.path,
                req.headers.get("authorization"),
            )
        )
        if req.url.path == "/v1/models":
            return httpx.Response(
                200, json={"data": [{"id": MODEL, "owned_by": "strata"}]}
            )
        return httpx.Response(
            200,
            json={
                "id": "rid",
                "model": MODEL,
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            },
        )

    transport = httpx.MockTransport(handle)
    status = env.runtime.providers.auto_register(transport=transport)
    entry = status["entries"][0]
    assert entry["id"] == "strata" and entry["registered"] is True
    assert entry["source"] == "env:TELA_STRATA_INSTANCE_DIR"
    assert entry["models"] == [MODEL]
    assert entry["vision_models"] == []
    assert entry["api_key_source"] == "dir:TELA_STRATA_INSTANCE_DIR"
    assert "instance-secret-1" not in json.dumps(status)
    assert ("127.0.0.1", 8083, "/v1/models", "Bearer instance-secret-1") in seen

    provider = env.runtime.providers.provider("strata")
    assert provider.local is True
    calls = []

    def chat_handle(req):
        calls.append(req.headers["authorization"])
        return httpx.Response(
            200,
            json={
                "id": "rid2",
                "model": MODEL,
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            },
        )

    provider.transport = httpx.MockTransport(chat_handle)
    result = provider.chat(MSG, MODEL)
    assert result.text == "ok" and calls == ["Bearer instance-secret-1"]
    _write_json(instance, {"port": 8083, "api_key": "instance-secret-2"})
    result = provider.chat(MSG, MODEL)
    assert result.text == "ok" and calls == [
        "Bearer instance-secret-1",
        "Bearer instance-secret-2",
    ]


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (
            lambda req: httpx.Response(200, json={"data": [{"id": MODEL}]}),
            "not available",
        ),
        (
            lambda req: httpx.Response(200, json={"unexpected": True}),
            "invalid strata model list",
        ),
        (lambda req: httpx.Response(401, json={"error": "nope"}), "strata HTTP 401"),
        (lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")), "unreachable"),
        (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "timed out"),
    ],
)
def test_auto_register_strata_failures_are_graceful(env, monkeypatch, handler, expected):
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8083/v1")
    monkeypatch.setenv("TELA_STRATA_API_KEY", "failure-secret-value")
    monkeypatch.setenv("TELA_STRATA_MODELS", "missing-model")
    status = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(handler)
    )
    entry = status["entries"][0]
    assert entry["id"] == "strata"
    assert entry["ok"] is False and entry["registered"] is False
    assert expected in entry["error"]
    assert "failure-secret-value" not in json.dumps(status)
    assert "strata" not in env.runtime.providers.ids()
    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    assert "failure-secret-value" not in listing.text
    assert listing.json()["registration"]["entries"][0]["ok"] is False


def test_auto_register_strata_missing_key_and_public_host(env, monkeypatch):
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8083/v1")
    monkeypatch.setenv("TELA_STRATA_MODELS", MODEL)
    monkeypatch.setenv("TELA_STRATA_API_KEY_ENV", "TELA_TEST_MISSING_STRATA_KEY")

    def handle(req):  # pragma: no cover - must not be called without a key
        raise AssertionError("network call made without key")

    status = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(handle), force=True
    )
    entry = status["entries"][0]
    assert entry["id"] == "strata" and entry["registered"] is False
    assert "missing" in entry["error"] or "key" in entry["error"]
    assert "strata" not in env.runtime.providers.ids()

    monkeypatch.delenv("TELA_STRATA_API_KEY_ENV", raising=False)
    monkeypatch.setenv("TELA_STRATA_API_KEY", "public-secret")
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "https://strata.example/v1")
    status = env.runtime.providers.auto_register(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"data": [{"id": MODEL}]})
        ),
        force=True,
    )
    entry = status["entries"][0]
    assert entry["registered"] is True
    provider = env.runtime.providers.provider("strata")
    assert provider.local is False
    listing = env.get("reader", "/providers")
    assert "public-secret" not in listing.text
    providers = {p["id"]: p for p in listing.json()["providers"]}
    assert providers["strata"]["local"] is False


def test_translation_adapter_strata_mode_lan_is_local(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    _write_json(state_file, {"serving": {"apiKey": "translate-secret-value"}})
    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "strata")
    monkeypatch.setenv("TELA_TRANSLATION_MODEL", MODEL)
    monkeypatch.setenv("TELA_TRANSLATION_LOCAL_ONLY", "1")
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8081/v1")
    monkeypatch.setenv("TELA_STRATA_STATE_FILE", str(state_file))
    seen = {}

    def handle(req):
        seen["auth"] = req.headers["authorization"]
        seen["path"] = req.url.path
        payload = json.loads(req.content)
        seen["format"] = payload.get("response_format")
        seen["model"] = payload.get("model")
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-strata",
                "model": MODEL,
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"translations": ["你好，世界！"]}',
                        }
                    }
                ],
            },
        )

    adapter = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    assert isinstance(adapter, ProviderTranslator)
    assert adapter.adapter_mode == "strata"
    assert adapter.provider_id == "strata"
    assert adapter.endpoint_local is True and adapter.local is True
    result = adapter.translate(
        TranslationRequest(("Hello, world!",), target_language="zh", source_language="en")
    )
    assert result.translations == ("你好，世界！",)
    assert result.provider == "strata"
    assert result.model == MODEL
    assert result.model_snapshot == MODEL
    assert result.usage == Usage(10, 5)
    assert result.metadata["adapter_mode"] == "strata"
    assert result.metadata["placeholder"] is False
    assert seen == {
        "auth": "Bearer translate-secret-value",
        "path": "/v1/chat/completions",
        "format": {"type": "json_object"},
        "model": MODEL,
    }


def test_translation_adapter_strata_mode_model_fallback_and_public_egress(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "strata")
    monkeypatch.setenv("TELA_STRATA_MODELS", MODEL)
    monkeypatch.setenv("TELA_STRATA_API_KEY", "public-translate-key")
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "https://strata.example/v1")
    monkeypatch.delenv("TELA_TRANSLATION_MODEL", raising=False)
    adapter = build_translation_adapter(Settings(data_root=tmp_path))
    assert isinstance(adapter, ProviderTranslator)
    assert adapter.model == MODEL
    assert adapter.endpoint_local is False
    with pytest.raises(AdapterEgressBlocked):
        adapter.translate(TranslationRequest(("Hello!",), target_language="zh"))

    monkeypatch.setenv("TELA_TRANSLATION_ALLOW_ONLINE", "1")
    seen = {}

    def handle(req):
        seen["path"] = req.url.path
        return httpx.Response(
            200,
            json={
                "id": "rid",
                "model": MODEL,
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [
                    {"message": {"role": "assistant", "content": '{"translations": ["你好！"]}'}}
                ],
            },
        )

    allowed = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    result = allowed.translate(TranslationRequest(("Hello!",), target_language="zh"))
    assert result.translations == ("你好！",)
    assert seen["path"] == "/v1/chat/completions"

    monkeypatch.delenv("TELA_TRANSLATION_MODEL", raising=False)
    monkeypatch.delenv("TELA_STRATA_MODELS", raising=False)
    missing = build_translation_adapter(Settings(data_root=tmp_path))
    assert isinstance(missing, UnconfiguredTranslator)


def test_vlm_runner_constructs_local_strata_provider(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    _write_json(state_file, {"serving": {"apiKey": "vlm-secret"}})
    monkeypatch.setenv("TELA_STRATA_BASE_URL", "http://127.0.0.1:8081/v1")
    monkeypatch.setenv("TELA_STRATA_STATE_FILE", str(state_file))
    runner = LazyVlmRunner(SimpleNamespace())
    provider = runner._construct_provider("strata", MODEL)
    assert isinstance(provider, StrataProvider)
    assert provider.local is True
    assert provider.provider_id == "strata"
    assert list(provider.vision_models) == [MODEL]
    resolver = RouteResolver(
        {"strata": provider},
        {
            "review.vlm": TaskRoute(
                (Target("strata", MODEL),), local_only=True
            )
        },
    )
    resolved = list(
        resolver.resolve(
            "review.vlm", SeriesPolicy(), {"text", "first_frame"}
        )
    )
    assert len(resolved) == 1 and resolved[0][2] is provider
    assert provider.local is True
