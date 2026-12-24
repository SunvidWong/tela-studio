"""Multilingual translation + dubbing (translator adapters, routes, tests)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    headers,
    set_adapters,
)

from app.audio_api import (
    AudioAdapters,
    FakeTranslator,
    FakeTTSProvider,
    ProviderTranslator,
    UnconfiguredTranslator,
    build_audio_adapters,
    build_translation_adapter,
)
from app.audio_api.adapters import TTSRequest, TTSResult
from app.audio_api.errors import (
    AdapterBadOutput,
    AdapterEgressBlocked,
    AdapterInputTooLarge,
    AdapterNotConfigured,
    AdapterTimeout,
)
from app.audio_api.translation import (
    TranslationRequest,
    TranslationResult,
    _extract_translations,
)
from app.core.config import Settings
from app.providers.base import ModelResponse, Usage
from app.providers.ollama import OllamaProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.providers.secrets import SecretRef

OLLIE = [
    "Hello!",
    "Look! A little starfish.",
    "Say it with me! Starfish!",
]
ZH = ["你好！", "看！一只小海星。", "跟我一起说！海星！"]


def _set_translator(ctx, translator, *, tts=None):
    set_adapters(ctx, AudioAdapters(translator=translator, tts=tts or FakeTTSProvider()))


def test_translate_endpoint_fake_translator_usage_and_validation(ctx):
    _set_translator(
        ctx,
        FakeTranslator(
            {"Hello!": "你好！"},
            prefix="[zh] ",
        ),
    )
    response = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello!", "Look! A little starfish."],
            "source_language": "en",
            "target_language": "zh",
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "tela.audio.translation.v1"
    assert body["count"] == 2
    assert body["translations"] == [
        {"index": 0, "source_text": "Hello!", "text": "你好！"},
        {
            "index": 1,
            "source_text": "Look! A little starfish.",
            "text": "[zh] Look! A little starfish.",
        },
    ]
    assert body["provider"] == "fake-translator"
    assert body["placeholder"] is True
    assert body["adapter_mode"] == "mock"
    assert body["usage"]["calls"] == 1
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM provider_call WHERE task='dialogue.translate'"
        ).fetchall()
    assert len(rows) == 1 and rows[0]["provider"] == "fake-translator"

    # scopes
    assert ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh"},
        headers=auth(ctx, "reader"),
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh"},
    ).status_code == 401

    for payload in (
        {"texts": [], "target_language": "zh"},
        {"texts": ["Hi"], "target_language": "z"},
        {"texts": ["Hi"], "target_language": "zh", "extra": 1},
        {"texts": ["x" * 4001], "target_language": "zh"},
        {"texts": ["Hi"] * 201, "target_language": "zh"},
        {"texts": ["   "], "target_language": "zh"},
    ):
        bad = ctx.client.post(
            BASE + "/audio/translate",
            json=payload,
            headers=auth(ctx, "producer"),
        )
        assert bad.status_code == 422, (payload, bad.text)
    long_source = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh", "source_language": "e"},
        headers=auth(ctx, "producer"),
    )
    assert long_source.status_code == 422


@pytest.mark.parametrize(
    "translator,status,code",
    [
        (None, 503, "adapter_not_configured"),
        (UnconfiguredTranslator("translation model not configured"), 503, "adapter_not_configured"),
        (FakeTranslator(error=AdapterBadOutput(detail="bad json")), 502, "adapter_invalid_output"),
        (FakeTranslator(error=AdapterTimeout(detail="slow")), 504, "provider_timeout"),
        (FakeTranslator(error=RuntimeError("boom")), 502, "translation_failed"),
    ],
)
def test_translate_endpoint_error_mapping(ctx, translator, status, code):
    _set_translator(ctx, translator)
    response = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hello!"], "target_language": "zh"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


class StubProvider:
    provider_id = "stub"
    local = True

    def __init__(self, texts, *, usage=None):
        self.texts = list(texts)
        self.usage = usage or Usage(4, 2)
        self.calls = []

    def chat(self, messages, model, response_format=None, timeout=None, *, frames=()):
        self.calls.append(
            {
                "messages": messages,
                "model": model,
                "response_format": response_format,
                "timeout": timeout,
                "frames": frames,
            }
        )
        text = self.texts.pop(0)
        return ModelResponse(
            text=text,
            provider_id="stub",
            model=model,
            model_snapshot="stub@1",
            request_id=f"stub-{len(self.calls)}",
            usage=self.usage,
        )


def test_extract_translations_json_variants_and_errors():
    assert _extract_translations('{"translations": ["一", "二"]}', 2) == ["一", "二"]
    assert _extract_translations('```json\n{"lines": ["a"]}\n```', 1) == ["a"]
    assert _extract_translations('["a", {"translation": "b"}]', 2) == ["a", "b"]
    assert _extract_translations('{"translations": [{"text": "b"}]}', 1) == ["b"]
    assert _extract_translations('Here: {"translations": ["z"]} done', 1) == ["z"]
    for raw, expected in (
        ("", 1),
        ("not json", 1),
        ('{"translations": []}', 1),
        ('{"translations": ["a"]}', 2),
        ('{"translations": ["a", ""]}', 2),
        ('{"foo": ["a"]}', 1),
        ("[1]", 1),
    ):
        with pytest.raises(AdapterBadOutput):
            _extract_translations(raw, expected)


def test_provider_translator_batches_and_accumulates_usage():
    provider = StubProvider(
        ['{"translations": ["uno", "dos"]}', '{"translations": ["tres"]}'],
        usage=Usage(3, 2, seconds=1),
    )
    translator = ProviderTranslator(
        provider,
        "text-model",
        timeout=30,
        adapter_mode="ollama",
        batch_max_lines=2,
    )
    result = translator.translate(
        TranslationRequest(
            ("one", "two", "three"),
            target_language="es",
            source_language="en",
            context="Ollie the duckling",
        )
    )
    assert result.translations == ("uno", "dos", "tres")
    assert result.usage == Usage(6, 4, seconds=2, calls=2)
    assert result.metadata["batches"] == 2
    assert result.metadata["request_ids"] == ["stub-1", "stub-2"]
    assert result.metadata["placeholder"] is False
    assert result.metadata["adapter_mode"] == "ollama"
    assert len(provider.calls) == 2
    first = provider.calls[0]
    assert first["response_format"] == {"type": "json_object"}
    assert first["timeout"] == 30
    user = json.loads(first["messages"][1]["content"])
    assert user["lines"] == ["one", "two"]
    assert user["target_language"].startswith("es (Spanish)")
    assert user["source_language"] == "English"
    assert user["context"] == "Ollie the duckling"
    assert "JSON" in first["messages"][0]["content"]

    with pytest.raises(AdapterBadOutput):
        ProviderTranslator(StubProvider(["oops"]), "m").translate(
            TranslationRequest(("one",), target_language="es")
        )
    with pytest.raises(AdapterBadOutput):
        ProviderTranslator(StubProvider([]), "m").translate(
            TranslationRequest((), target_language="es")
        )


def test_provider_translator_with_ollama_passes_think_options_and_format():
    payloads: list[dict] = []

    def handle(req):
        payloads.append(json.loads(req.content))
        lines = json.loads(payloads[-1]["messages"][1]["content"])["lines"]
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "message": {"content": json.dumps({"translations": ["你好！"] * len(lines)})},
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )

    provider = OllamaProvider(
        ["qwen3.5:27b"],
        transport=httpx.MockTransport(handle),
        options={"temperature": 0.9},
    )
    translator = ProviderTranslator(
        provider,
        "qwen3.5:27b",
        timeout=45,
        think=False,
        options={"temperature": 0.1, "num_predict": 128},
        adapter_mode="ollama",
    )
    result = translator.translate(
        TranslationRequest(("Hello!",), target_language="zh", source_language="en")
    )
    assert result.translations == ("你好！",)
    assert result.provider == "ollama"
    assert result.model_snapshot == "qwen3.5:27b"
    assert result.usage == Usage(10, 5)
    assert result.metadata["placeholder"] is False
    payload = payloads[-1]
    assert payload["format"] == "json"
    assert payload["think"] is False
    assert payload["options"] == {"temperature": 0.1, "num_predict": 128}
    assert "Hello!" in payload["messages"][1]["content"]
    assert "zh (Chinese)" in payload["messages"][1]["content"]


def test_build_translation_adapter_modes(monkeypatch, tmp_path):
    for name in (
        "TELA_TRANSLATION_ADAPTER_MODE",
        "TELA_TRANSLATION_MODEL",
        "TELA_TRANSLATION_BASE_URL",
        "TELA_TRANSLATION_THINK",
        "TELA_TRANSLATION_NUM_PREDICT",
        "TELA_TRANSLATION_API_KEY",
        "TELA_TRANSLATION_API_KEY_ENV",
        "TELA_TRANSLATION_ALLOW_ONLINE",
        "TELA_TRANSLATION_LOCAL_ONLY",
        "TELA_TRANSLATION_MAX_CHARS",
        "TELA_TRANSLATION_MAX_BATCHES",
        "TELA_TRANSLATION_BATCH_MAX_CHARS",
        "TELA_TRANSLATION_BATCH_MAX_LINES",
        "TELA_OPENAI_COMPATIBLE_BASE_URL",
        "TELA_OPENAI_COMPATIBLE_API_KEY",
        "TELA_OPENAI_COMPATIBLE_API_KEY_ENV",
        "TELA_AUDIO_ALLOW_ONLINE",
        "TELA_OLLAMA_URL",
        "OLLAMA_HOST",
        "TELA_OLLAMA_OPTIONS",
        "TELA_OLLAMA_THINK",
        "TELA_OLLAMA_TEMPERATURE",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(data_root=tmp_path)
    default = build_translation_adapter(settings)
    assert isinstance(default, FakeTranslator)
    assert isinstance(build_audio_adapters(settings).translator, FakeTranslator)

    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "bogus")
    with pytest.raises(ValueError):
        build_translation_adapter(Settings(data_root=tmp_path))

    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "ollama")
    monkeypatch.delenv("TELA_TRANSLATION_MODEL", raising=False)
    missing = build_translation_adapter(Settings(data_root=tmp_path))
    assert isinstance(missing, UnconfiguredTranslator)
    with pytest.raises(AdapterNotConfigured):
        missing.translate(TranslationRequest(("Hi",), target_language="zh"))

    monkeypatch.setenv("TELA_TRANSLATION_MODEL", "qwen3.5:27b")
    monkeypatch.setenv("TELA_TRANSLATION_BASE_URL", "127.0.0.1:11434")
    monkeypatch.setenv("TELA_TRANSLATION_NUM_PREDICT", "64")
    default_think = build_translation_adapter(Settings(data_root=tmp_path))
    assert isinstance(default_think, ProviderTranslator)
    assert default_think.think is None
    monkeypatch.setenv("TELA_TRANSLATION_THINK", "0")
    configured = build_translation_adapter(Settings(data_root=tmp_path))
    assert isinstance(configured, ProviderTranslator)
    assert configured.provider_id == "ollama-translate"
    assert configured.model == "qwen3.5:27b"
    assert configured.think is False
    assert configured.options == {"temperature": 0.1, "num_predict": 64}

    # openai-compatible mode works through the same ProviderTranslator
    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "openai-compatible")
    monkeypatch.setenv("TELA_TRANSLATION_BASE_URL", "https://api.example/v1")
    monkeypatch.setenv("TELA_TRANSLATION_API_KEY", "online-key")
    monkeypatch.delenv("TELA_TRANSLATION_NUM_PREDICT")
    seen = {}

    def handle(req):
        seen["auth"] = req.headers["authorization"]
        seen["path"] = req.url.path
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "id": "chatcmpl-1",
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                "choices": [
                    {"message": {"content": '{"translations": ["Hola!"]}'}}
                ],
            },
        )

    online = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    assert isinstance(online, ProviderTranslator)
    assert online.adapter_mode == "openai-compatible"
    assert online.endpoint_local is False
    with pytest.raises(AdapterEgressBlocked):
        online.translate(TranslationRequest(("Hello!",), target_language="es"))
    monkeypatch.setenv("TELA_TRANSLATION_ALLOW_ONLINE", "1")
    online = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    assert isinstance(online, ProviderTranslator)
    result = online.translate(TranslationRequest(("Hello!",), target_language="es"))
    assert result.translations == ("Hola!",)
    assert result.usage == Usage(7, 3)
    assert seen == {"auth": "Bearer online-key", "path": "/v1/chat/completions"}


def _translated_tts(durations, recorded):
    def _duration(request: TTSRequest) -> float:
        recorded.append(
            {"text": request.text, "language": request.language, "index": request.index}
        )
        return durations.get(request.text, 1.0)

    return _duration


def test_dubbing_job_translate_true_uses_translated_text_for_tts(ctx):
    voice = create_voice(ctx)
    recorded: list[dict] = []
    durations = {"你好！": 0.8, "看！一只小海星。": 1.5, "跟我一起说！海星！": 1.8}
    _set_translator(
        ctx,
        FakeTranslator(dict(zip(OLLIE, ZH, strict=True)), prefix="[zh] "),
        tts=FakeTTSProvider(durations=_translated_tts(durations, recorded)),
    )
    body = {
        "episode_id": "ep1",
        "script_version": 3,
        "target_language": "zh",
        "source_language": "en",
        "translate": True,
        "voice_map": {"ollie": voice["id"]},
        "lines": [
            {"start_frame": 0, "end_frame": 72, "text": OLLIE[0], "speaker": "ollie"},
            {"start_frame": 96, "end_frame": 192, "text": OLLIE[1], "speaker": "ollie"},
            {"start_frame": 192, "end_frame": 294, "text": OLLIE[2], "speaker": "ollie"},
        ],
    }
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=body,
        headers=headers(ctx, "producer", "dub-translate-zh"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert job["target_language"] == "zh"
    assert job["translated"] is True
    assert job["translation"]["provider"] == "fake-translator"
    assert job["translation"]["source_language"] == "en"
    assert job["translation"]["target_language"] == "zh"
    assert job["translation"]["placeholder"] is True
    assert [r["text"] for r in job["results"]] == ZH
    assert [r["source_text"] for r in job["results"]] == OLLIE
    assert all(r["translated"] is True for r in job["results"])
    assert [r["final_text"] for r in job["results"]] == ZH
    assert [r["status"] for r in job["results"]] == ["ok", "ok", "ok"]
    # TTS actually received the translated text + target language
    assert [item["text"] for item in recorded] == ZH
    assert [item["language"] for item in recorded] == ["zh", "zh", "zh"]

    assert job["output"]["metadata"]["translated"] is True
    assert job["output"]["metadata"]["translation"]["provider"] == "fake-translator"
    sidecar = Path(job["output"]["path"])
    payload = json.loads(sidecar.read_text(encoding="utf8"))
    assert payload["translated"] is True
    assert payload["translation"]["line_count"] == 3
    assert [line["source_text"] for line in payload["lines"]] == OLLIE
    assert [line["text"] for line in payload["lines"]] == ZH

    types = event_types(ctx)
    assert "dubbing.translated" in types
    assert types.index("dubbing.translated") < types.index("dubbing.done")
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT task, provider, model FROM provider_call ORDER BY rowid"
        ).fetchall()
    assert [row["task"] for row in rows] == [
        "dialogue.translate",
        "tts.synthesize",
        "tts.synthesize",
        "tts.synthesize",
    ]


def test_episode_dub_translate_uses_storyboard_lines(ctx):
    voice = create_voice(ctx)
    _set_translator(ctx, FakeTranslator(prefix="[es] "))
    response = ctx.client.post(
        BASE + "/episodes/ep1/dub",
        json={
            "script_version": 1,
            "target_language": "es",
            "source_language": "en",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
        },
        headers=headers(ctx, "producer", "ep-dub-es"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert job["translated"] is True
    assert [r["source_text"] for r in job["results"]] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert [r["text"] for r in job["results"]] == [
        "[es] Hello Ollie, let us begin.",
        "[es] Great work today!",
    ]
    assert job["translation"]["target_language"] == "es"


def test_dubbing_translate_fatal_and_nonfatal_errors(ctx):
    voice = create_voice(ctx)
    lines = [{"start_frame": 0, "end_frame": 147, "text": "Hello!", "speaker": "ollie"}]

    # fatal config error -> 503 and the job insert is rolled back
    set_adapters(ctx, AudioAdapters(tts=FakeTTSProvider()))
    fatal = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
        },
        headers=auth(ctx, "producer"),
    )
    assert fatal.status_code == 503, fatal.text
    assert fatal.json()["code"] == "adapter_not_configured"
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0] == 0

    # non-fatal translation failure -> 201 failed job, TTS never called
    tts = FakeTTSProvider()
    _set_translator(ctx, FakeTranslator(error=AdapterBadOutput(detail="bad json")), tts=tts)
    failed = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
        },
        headers=auth(ctx, "producer"),
    )
    assert failed.status_code == 201, failed.text
    job = failed.json()
    assert job["status"] == "failed"
    assert "translation_failed: adapter_invalid_output" in job["error"]
    assert tts.calls == 0
    assert "dubbing.failed" in event_types(ctx)


def test_lipsync_stub_reports_missing_backends_and_install_options(ctx):
    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"job_id": "dub_x", "episode_id": "ep1"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 501
    payload = response.json()
    assert payload["code"] == "lipsync_planned"
    details = payload["details"]
    assert details["planned"] is True and details["milestone"] == "P1"
    assert details["reason"] == "lipsync_backend_unavailable"
    assert details["backend_configured"] is False
    assert {item["component"] for item in details["missing_components"]} == {
        "model_weights",
        "comfyui_custom_node",
        "tela_adapter",
    }
    assert {item["backend"] for item in details["install_options"]} == {
        "wav2lip",
        "latentsync",
        "musetalk",
        "infinitetalk",
    }
    assert details["docs"] == "docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md"
    assert (Path(__file__).resolve().parents[2] / details["docs"]).is_file()
    assert "Wav2Lip" in details["detail"]
    # generic API response: host paths / host names stay in the report only
    assert "E:\\" not in response.text and "D:\\" not in response.text
    assert "internal-host" not in details["detail"]
    assert "internal-host" not in json.dumps(details["missing_components"])
    assert ctx.client.post(
        BASE + "/audio/lipsync", json={}, headers=auth(ctx, "reader")
    ).status_code == 403


def test_online_translation_key_fallback_matches_base_url(monkeypatch, tmp_path):
    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "openai-compatible")
    monkeypatch.setenv("TELA_TRANSLATION_MODEL", "online-model")
    monkeypatch.setenv("TELA_TRANSLATION_ALLOW_ONLINE", "1")
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_BASE_URL", "https://api.example/v1")
    monkeypatch.setenv("TELA_OPENAI_COMPATIBLE_API_KEY", "fallback-key")
    monkeypatch.delenv("TELA_TRANSLATION_BASE_URL", raising=False)
    monkeypatch.delenv("TELA_TRANSLATION_API_KEY", raising=False)
    monkeypatch.delenv("TELA_TRANSLATION_API_KEY_ENV", raising=False)
    monkeypatch.delenv("TELA_OPENAI_COMPATIBLE_API_KEY_ENV", raising=False)
    seen = {}

    def handle(req):
        seen["auth"] = req.headers["authorization"]
        seen["path"] = req.url.path
        return httpx.Response(
            200,
            json={
                "model": "online-model",
                "id": "cmpl-fallback",
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
                "choices": [
                    {"message": {"content": '{"translations": ["Hola!"]}'}}
                ],
            },
        )

    adapter = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    assert isinstance(adapter, ProviderTranslator)
    result = adapter.translate(TranslationRequest(("Hello!",), target_language="es"))
    assert result.translations == ("Hola!",)
    assert seen == {
        "auth": "Bearer fallback-key",
        "path": "/v1/chat/completions",
    }

    # Explicit TELA_TRANSLATION_BASE_URL keeps the TELA_TRANSLATION_API_KEY default.
    monkeypatch.setenv("TELA_TRANSLATION_BASE_URL", "https://translation.example/v1")
    monkeypatch.setenv("TELA_TRANSLATION_API_KEY", "explicit-key")
    seen.clear()
    explicit = build_translation_adapter(
        Settings(data_root=tmp_path), transport=httpx.MockTransport(handle)
    )
    explicit.translate(TranslationRequest(("Hello!",), target_language="es"))
    assert seen["auth"] == "Bearer explicit-key"


def test_translate_endpoint_egress_and_local_only_policy(ctx):
    _set_translator(ctx, FakeTranslator())
    remote_provider = OpenAICompatibleProvider(
        ["online-model"],
        base_url="https://api.example/v1",
        api_key_ref=SecretRef("TELA_TEST_TRANSLATE_KEY"),
    )
    blocked = ProviderTranslator(
        remote_provider,
        "online-model",
        adapter_mode="openai-compatible",
        allow_online=False,
    )
    _set_translator(ctx, blocked)
    response = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hello!"], "target_language": "es"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "adapter_egress_blocked"

    # Local-only persisted route blocks remote translators even when online is allowed.
    allowed = ProviderTranslator(
        remote_provider,
        "online-model",
        adapter_mode="openai-compatible",
        allow_online=True,
    )
    _set_translator(ctx, allowed)
    route = ctx.client.post(
        BASE + "/model-routes/dialogue.translate",
        json={
            "targets": [
                {
                    "provider": "ollama",
                    "model": "local-model",
                    "price": {"call": 0},
                }
            ],
            "local_only": True,
            "budget": {"per_episode": None, "per_day": None, "per_call": None},
            "timeout": 30.0,
        },
        headers=auth(ctx, "admin"),
    )
    assert route.status_code == 200, route.text
    response = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hello!"], "target_language": "es"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "adapter_egress_blocked"

    # A local translator still works under the local_only policy.
    _set_translator(ctx, FakeTranslator())
    ok = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hello!"], "target_language": "es"},
        headers=auth(ctx, "producer"),
    )
    assert ok.status_code == 200, ok.text


def test_translate_endpoint_total_chars_batch_limits_and_series(ctx, monkeypatch):
    translator = FakeTranslator(prefix="[zh] ")
    _set_translator(ctx, translator)
    too_big = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["x" * 4000] * 6, "target_language": "zh"},
        headers=auth(ctx, "producer"),
    )
    assert too_big.status_code == 413, too_big.text
    body = too_big.json()
    assert body["code"] == "payload_too_large"
    assert "translation input too large" in body["details"]["detail"]
    assert translator.calls == 0

    monkeypatch.setenv("TELA_TRANSLATION_MAX_CHARS", "500")
    over_env_limit = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["y" * 600], "target_language": "zh"},
        headers=auth(ctx, "producer"),
    )
    assert over_env_limit.status_code == 413
    assert over_env_limit.json()["code"] == "payload_too_large"
    assert translator.calls == 0
    monkeypatch.delenv("TELA_TRANSLATION_MAX_CHARS")

    monkeypatch.setenv("TELA_TRANSLATION_BATCH_MAX_CHARS", "200")
    monkeypatch.setenv("TELA_TRANSLATION_MAX_BATCHES", "1")
    too_many_batches = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["a" * 150, "b" * 150], "target_language": "zh"},
        headers=auth(ctx, "producer"),
    )
    assert too_many_batches.status_code == 413
    assert too_many_batches.json()["code"] == "payload_too_large"
    monkeypatch.delenv("TELA_TRANSLATION_BATCH_MAX_CHARS")
    monkeypatch.delenv("TELA_TRANSLATION_MAX_BATCHES")

    missing = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh", "series_id": "missing"},
        headers=auth(ctx, "producer"),
    )
    assert missing.status_code == 404
    with_series = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh", "series_id": "s1"},
        headers=auth(ctx, "producer"),
    )
    assert with_series.status_code == 200, with_series.text
    assert with_series.json()["series_id"] == "s1"
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT series_id FROM provider_call WHERE task='dialogue.translate' "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    assert row["series_id"] == "s1"

    add_token(ctx, "s2_producer_tx", ["produce", "read"], series=["s2"])
    wrong_series = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh", "series_id": "s1"},
        headers=auth(ctx, "s2_producer_tx"),
    )
    assert wrong_series.status_code == 403


def test_translate_endpoint_generic_error_detail_is_sanitized(ctx):
    _set_translator(ctx, FakeTranslator(error=RuntimeError("super-secret-internal")))
    response = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hello!"], "target_language": "zh"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 502
    body = response.json()
    assert body["code"] == "translation_failed"
    assert body["details"]["detail"] == "RuntimeError"
    assert "super-secret-internal" not in response.text


def test_provider_translator_enforces_caps_and_egress_gates():
    provider = StubProvider(['{"translations": ["a"]}'])
    translator = ProviderTranslator(
        provider, "m", max_total_chars=10, max_batches=2
    )
    with pytest.raises(AdapterInputTooLarge):
        translator.translate(TranslationRequest(("x" * 11,), target_language="es"))
    assert provider.calls == []

    provider = StubProvider(
        [
            '{"translations": ["a"]}',
            '{"translations": ["b"]}',
            '{"translations": ["c"]}',
        ]
    )
    translator = ProviderTranslator(
        provider,
        "m",
        batch_max_lines=1,
        max_batches=2,
        max_total_chars=100,
    )
    with pytest.raises(AdapterInputTooLarge):
        translator.translate(
            TranslationRequest(("one", "two", "three"), target_language="es")
        )
    assert provider.calls == []

    remote = ProviderTranslator(
        StubProvider([]),
        "m",
        allow_online=False,
    )
    remote.endpoint_local = False
    with pytest.raises(AdapterEgressBlocked):
        remote.translate(TranslationRequest(("one",), target_language="es"))
    remote.local_only = True
    remote.allow_online = True
    with pytest.raises(AdapterEgressBlocked):
        remote.translate(TranslationRequest(("one",), target_language="es"))


class RealishTTSProvider:
    provider_id = "command-real-tts"
    model = "real-tts"
    local = True

    def __init__(self):
        self.calls = 0

    def synthesize(self, request: TTSRequest):  # pragma: no cover - must not run
        self.calls += 1
        raise AssertionError("real TTS must not synthesize mock translations")


class WorkingRealTTSProvider:
    provider_id = "command-real-tts"
    model = "real-tts"
    local = True

    def __init__(self):
        self.calls = 0
        self.texts: list[str] = []

    def synthesize(self, request: TTSRequest) -> TTSResult:
        self.calls += 1
        self.texts.append(request.text)
        return TTSResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot="real-tts@local",
            request_id=f"real-{self.calls}",
            duration_sec=1.0,
            audio=b"RIFF" + b"\x00" * 128,
            usage=Usage(seconds=1, calls=1),
            metadata={
                "placeholder": False,
                "adapter_mode": "command",
                "audio_format": "wav",
            },
        )


def test_dubbing_mock_translation_with_real_tts_rejected(ctx):
    voice = create_voice(ctx)
    real_tts = RealishTTSProvider()
    set_adapters(
        ctx,
        AudioAdapters(
            translator=FakeTranslator(prefix="[zh] "),
            tts=real_tts,
        ),
    )
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": [
                {"start_frame": 0, "end_frame": 72, "text": "Hello!", "speaker": "ollie"}
            ],
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 503, response.text
    body = response.json()
    assert body["code"] == "translation_adapter_not_configured"
    assert real_tts.calls == 0
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0] == 0


def test_dubbing_real_provider_translator_with_real_tts_and_default_think_omitted(
    ctx, monkeypatch
):
    voice = create_voice(ctx)
    payloads: list[dict] = []

    def handle(req):
        payloads.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "message": {"content": json.dumps({"translations": ["你好！"]})},
                "prompt_eval_count": 5,
                "eval_count": 2,
            },
        )

    monkeypatch.setenv("TELA_TRANSLATION_ADAPTER_MODE", "ollama")
    monkeypatch.setenv("TELA_TRANSLATION_MODEL", "qwen3.5:27b")
    monkeypatch.setenv("TELA_TRANSLATION_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.delenv("TELA_TRANSLATION_THINK", raising=False)
    translator = build_translation_adapter(
        Settings(data_root=ctx.tmp_path), transport=httpx.MockTransport(handle)
    )
    assert isinstance(translator, ProviderTranslator)
    assert translator.think is None
    real_tts = WorkingRealTTSProvider()
    _set_translator(ctx, translator, tts=real_tts)
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "source_language": "en",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": [
                {"start_frame": 0, "end_frame": 72, "text": "Hello!", "speaker": "ollie"}
            ],
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert job["translated"] is True
    assert job["translation"]["placeholder"] is False
    assert job["output"]["metadata"]["placeholder"] is False
    assert real_tts.calls == 1 and real_tts.texts == ["你好！"]
    assert "think" not in payloads[-1]


class LockCheckingTranslator(FakeTranslator):
    def __init__(self, db_path: str, **kwargs):
        super().__init__(**kwargs)
        self.db_path = db_path
        self.write_lock_free: list[bool] = []

    def translate(self, request: TranslationRequest) -> TranslationResult:
        conn = sqlite3.connect(self.db_path, timeout=0.05)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
            self.write_lock_free.append(True)
        except sqlite3.OperationalError:
            self.write_lock_free.append(False)
        finally:
            conn.close()
        return super().translate(request)


def test_dubbing_translation_outside_write_transaction_and_idempotent_replay(ctx):
    voice = create_voice(ctx)
    probe = LockCheckingTranslator(str(ctx.app.state.db.path), prefix="[zh] ")
    _set_translator(ctx, probe, tts=FakeTTSProvider())
    body = {
        "episode_id": "ep1",
        "script_version": 1,
        "target_language": "zh",
        "translate": True,
        "voice_map": {"ollie": voice["id"]},
        "lines": [
            {"start_frame": 0, "end_frame": 72, "text": "Hello!", "speaker": "ollie"}
        ],
    }
    headers_key = headers(ctx, "producer", "translate-no-lock")
    first = ctx.client.post(BASE + "/dubbing/jobs", json=body, headers=headers_key)
    assert first.status_code == 201, first.text
    assert probe.calls == 1
    assert probe.write_lock_free == [True], "translation ran inside a write transaction"

    replay = ctx.client.post(BASE + "/dubbing/jobs", json=body, headers=headers_key)
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]
    # Idempotent replay is served before translation: no second LLM call.
    assert probe.calls == 1
    assert probe.write_lock_free == [True]


def test_dubbing_translation_total_chars_cap_rejects_before_llm(ctx):
    voice = create_voice(ctx)
    translator = FakeTranslator(prefix="[zh] ")
    _set_translator(ctx, translator, tts=FakeTTSProvider())
    lines = [
        {
            "start_frame": index * 26,
            "end_frame": (index + 1) * 26,
            "text": "a" * 2000,
            "speaker": "ollie",
        }
        for index in range(11)
    ]
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 413, response.text
    assert response.json()["code"] == "payload_too_large"
    assert translator.calls == 0
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0] == 0
