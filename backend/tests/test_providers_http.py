import json

import httpx
import pytest

from app.providers.base import (
    ModelNotAllowed,
    ProviderError,
    ProviderNotConfigured,
    ProviderTimeout,
    ReconciliationRequired,
    Usage,
)
from app.providers.ollama import OllamaProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.providers.secrets import SecretRef

MSG = [{"role": "user", "content": "描述"}]
FMT = {
    "type": "json_schema",
    "json_schema": {"name": "reply", "schema": {"type": "object"}},
}
PNG = b"\x89PNG\r\n\x1a\n"


def test_secret(tmp_path, monkeypatch):
    root = tmp_path / "金鑰 測試"
    root.mkdir()
    ref = SecretRef("TELA_TEST", root)
    monkeypatch.delenv(ref.name, raising=False)
    with pytest.raises(ProviderNotConfigured):
        ref.resolve()
    (root / ref.name).write_text("file-value\n")
    assert ref.resolve() == "file-value"
    monkeypatch.setenv(ref.name, "environment-value")
    assert ref.resolve() == "environment-value"
    assert "environment-value" not in str(ref)
    with pytest.raises(ProviderNotConfigured):
        SecretRef("../bad", root).resolve()
    (tmp_path / "outside").write_text("outside")
    (root / "link").symlink_to(tmp_path / "outside")
    with pytest.raises(ProviderNotConfigured):
        SecretRef("link", root).resolve()


def test_ollama(tmp_path):
    def handle(req):
        if req.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "v"}, {"name": "hidden"}]}
            )
        assert req.url.path == "/api/chat"
        data = json.loads(req.content)
        assert data["format"] == {"type": "object"} and data["keep_alive"] == "1m"
        assert len(data["messages"][0]["images"]) == 2
        return httpx.Response(
            200,
            json={
                "message": {"content": "ok"}, "model": "v", "prompt_eval_count": 4, "eval_count": 3
            },
        )

    p = OllamaProvider(
        ["v"],
        vision_models=["v"],
        keep_alive="1m",
        transport=httpx.MockTransport(handle),
    )
    assert p.list_models() == ["v"] and p.test_connection()
    assert not p.capabilities("v").video
    frame = tmp_path / "畫面 一.png"
    frame.write_bytes(PNG)
    assert p.chat(MSG, "v", FMT, frames=[frame, frame]).usage == Usage(4, 3)
    with pytest.raises(ModelNotAllowed):
        p.chat(MSG, "bad")
    with pytest.raises(ProviderError):
        p.chat(MSG, "v", frames=[b"mp4"])
    assert not OllamaProvider(["v"], base_url="https://remote.invalid").local


def online(monkeypatch, handle):
    monkeypatch.setenv("TELA_TEST", "dummy-secret")
    return OpenAICompatibleProvider(
        ["v"],
        vision_models=["v"],
        api_key_ref=SecretRef("TELA_TEST"),
        base_url="https://example.invalid/v1",
        transport=httpx.MockTransport(handle),
    )


def test_online(monkeypatch, tmp_path):
    def handle(req):
        assert req.headers["authorization"] == "Bearer dummy-secret"
        assert req.url.path == "/v1/chat/completions"
        data = json.loads(req.content)
        assert data["response_format"] == FMT
        assert data["messages"][0]["content"][1]["image_url"]["url"].startswith(
            "data:image/png;base64,"
        )
        return httpx.Response(
            200,
            json={
                "model": "v-1",
                "id": "rid",
                "usage": {"prompt_tokens": 1, "completion_tokens": 4},
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    frame = tmp_path / "畫面 一.png"
    frame.write_bytes(PNG)
    result = online(monkeypatch, handle).chat(MSG, "v", FMT, frames=[frame])
    assert (result.request_id, result.model_snapshot, result.usage) == (
        "rid",
        "v-1",
        Usage(1, 4),
    )


@pytest.mark.parametrize("kind", ["timeout", "http", "invalid"])
def test_errors(monkeypatch, caplog, kind):
    def handle(req):
        if kind == "timeout":
            raise httpx.ReadTimeout("dummy-secret")
        return httpx.Response(500 if kind == "http" else 200, text="dummy-secret")

    for p in [
        online(monkeypatch, handle),
        OllamaProvider(["v"], transport=httpx.MockTransport(handle)),
    ]:
        assert not p.health()
        with pytest.raises(
            ReconciliationRequired if kind == "timeout" else ProviderError
        ) as exc:
            p.chat(MSG, "v")
        if kind == "timeout":
            assert isinstance(exc.value, ProviderTimeout)
        assert "dummy-secret" not in str(exc.value) + caplog.text


def test_cloud_tag_is_not_local():
    with pytest.raises(ModelNotAllowed):
        OllamaProvider(["v:cloud"]).capabilities("v:cloud")


def test_missing_usage_retains_hold(monkeypatch):
    from app.providers.ledger import InMemoryLedger, Price
    from app.providers.router import ProviderRouter
    from app.providers.routing import SeriesPolicy, Target, TaskRoute

    p = online(
        monkeypatch,
        lambda req: httpx.Response(
            200, json={"model": "v", "choices": [{"message": {"content": "ok"}}]}
        ),
    )
    target = Target(p.provider_id, "v", price=Price(input_token=2))
    router = ProviderRouter(
        {p.provider_id: p}, {"test": TaskRoute((target,))}, InMemoryLedger()
    )
    with pytest.raises(ReconciliationRequired):
        router.call(
            "test",
            MSG,
            {"text"},
            SeriesPolicy({p.provider_id}, {"text"}),
            episode="1",
            estimate=Usage(5),
        )
    assert router.ledger.usage() == 10
