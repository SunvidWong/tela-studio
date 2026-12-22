"""Glossary (fixed terminology) tests: parsing, prompt injection, validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    headers,
    set_adapters,
)

from app.audio_api import AudioAdapters, FakeTranslator, FakeTTSProvider
from app.audio_api.errors import AdapterBadOutput
from app.audio_api.glossary import (
    GlossaryError,
    merge_glossary,
    parse_glossary,
    term_present,
    validate_back_translation,
    validate_glossary_translation,
)
from app.audio_api.translation import ProviderTranslator, TranslationRequest
from app.providers.base import ModelResponse, Usage


class StubProvider:
    provider_id = "stub"
    local = True

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls: list[dict] = []

    def chat(self, messages, model, response_format=None, timeout=None, *, frames=()):
        self.calls.append(
            {
                "messages": messages,
                "model": model,
                "response_format": response_format,
                "timeout": timeout,
            }
        )
        if not self.texts:
            raise RuntimeError("no scripted response")
        text = self.texts.pop(0)
        return ModelResponse(
            text=text,
            provider_id="stub",
            model=model,
            model_snapshot="stub@1",
            request_id=f"stub-{len(self.calls)}",
            usage=Usage(4, 2),
        )


def test_glossary_parse_merge_and_term_matching():
    entries = parse_glossary(
        [
            {"source": "Ollie", "target": "奥利", "aliases": ["Ollie!", "ollie"]},
            ["Stella", "斯特拉"],
        ]
    )
    assert [entry.source for entry in entries] == ["Ollie", "Stella"]
    assert entries[0].aliases == ("Ollie!", "ollie")
    assert term_present("Hello Ollie!", "Ollie")
    assert not term_present("a collie dog", "Ollie")
    assert term_present("奥利来了", "奥利")
    assert not term_present("OLLIE", "Ollie")
    assert term_present("OLLIE", "Ollie", case_sensitive=False)

    mapping = parse_glossary({"Ollie": "奥利", "Stella": "斯特拉"})
    assert [(e.source, e.target) for e in mapping] == [("Ollie", "奥利"), ("Stella", "斯特拉")]
    merged = merge_glossary(mapping, parse_glossary({"Ollie": "欧利"}))
    assert [(e.source, e.target) for e in merged] == [("Ollie", "欧利"), ("Stella", "斯特拉")]

    for bad in (
        {"": "x"},
        {"x": ""},
        [{"source": "x"}],
        [{"source": "x", "target": "y", "aliases": "not-a-list"}],
        {"x": "y", "bad": {"target": ""}},
        "not-a-glossary",
        [["a", "b", "c"]],
    ):
        with pytest.raises(GlossaryError):
            parse_glossary(bad)
    many = [{"source": f"t{i}", "target": f"z{i}"} for i in range(201)]
    with pytest.raises(GlossaryError):
        parse_glossary(many)


def test_glossary_validation_reports_missing_targets():
    entries = parse_glossary({"Ollie": "奥利", "Stella": "斯特拉"})
    report = validate_glossary_translation(
        ["Hello Ollie!", "Stella is here", "Nothing"],
        ["你好奥利！", "斯特拉在这里", "无"],
        entries,
    )
    assert report.ok
    assert report.matched_lines == [0, 1]
    assert report.term_hits == 2
    bad = validate_glossary_translation(
        ["Hello Ollie!", "Stella is here"],
        ["你好！", "斯特拉来了"],
        entries,
    )
    assert not bad.ok
    assert len(bad.violations) == 1
    assert bad.violations[0].line_index == 0
    assert bad.violations[0].target_term == "奥利"
    assert validate_glossary_translation(
        ["Hello Ollie!"], ["你好！"], entries, mode="off"
    ).ok


def test_provider_translator_injects_glossary_and_repairs():
    provider = StubProvider(
        [
            '{"translations": ["你好！"]}',
            '{"translations": ["你好奥利！"]}',
        ]
    )
    translator = ProviderTranslator(provider, "m", adapter_mode="ollama")
    result = translator.translate(
        TranslationRequest(
            ("Hello Ollie!",),
            target_language="zh",
            source_language="en",
            glossary=parse_glossary({"Ollie": "奥利"}),
        )
    )
    assert result.translations == ("你好奥利！",)
    assert len(provider.calls) == 2
    first_system = provider.calls[0]["messages"][0]["content"]
    assert "Glossary" in first_system and "Ollie -> 奥利" in first_system
    first_body = json.loads(provider.calls[0]["messages"][1]["content"])
    assert first_body["glossary"] == [{"source": "Ollie", "target": "奥利"}]
    second_system = provider.calls[1]["messages"][0]["content"]
    assert "Previous attempt missed" in second_system
    second_body = json.loads(provider.calls[1]["messages"][1]["content"])
    assert second_body["glossary_repair"][0]["required_target"] == "奥利"
    assert result.metadata["glossary"]["consistent"] is True
    assert result.metadata["glossary"]["repair_attempts"] == 1
    assert result.usage.calls == 2

    # Still missing after repair -> enforce fails with AdapterBadOutput.
    failing = ProviderTranslator(
        StubProvider(['{"translations": ["你好！"]}', '{"translations": ["你好！"]}']),
        "m",
    )
    with pytest.raises(AdapterBadOutput):
        failing.translate(
            TranslationRequest(
                ("Hello Ollie!",),
                target_language="zh",
                glossary=parse_glossary({"Ollie": "奥利"}),
            )
        )
    # warn mode reports the violation without raising.
    warned = ProviderTranslator(
        StubProvider(['{"translations": ["你好！"]}', '{"translations": ["你好！"]}']),
        "m",
    )
    result = warned.translate(
        TranslationRequest(
            ("Hello Ollie!",),
            target_language="zh",
            glossary=parse_glossary({"Ollie": "奥利"}),
            glossary_mode="warn",
        )
    )
    assert result.metadata["glossary"]["consistent"] is False
    assert result.metadata["glossary"]["violation_count"] == 1


def test_provider_translator_backcheck(tmp_path):
    entries = parse_glossary({"Ollie": "奥利"})
    provider = StubProvider(
        [
            '{"translations": ["你好奥利！"]}',
            '{"translations": ["Hello Ollie!"]}',
        ]
    )
    translator = ProviderTranslator(provider, "m")
    result = translator.translate(
        TranslationRequest(
            ("Hello Ollie!",),
            target_language="zh",
            source_language="en",
            glossary=entries,
            backcheck=True,
        )
    )
    assert len(provider.calls) == 2
    back_body = json.loads(provider.calls[1]["messages"][1]["content"])
    assert back_body["task"] == "back_translation"
    check = result.metadata["backcheck"]
    assert check["enabled"] is True and check["skipped"] is False
    assert check["glossary_terms_retained"] == 1
    assert check["glossary_retention"] == 1.0
    assert check["mean_similarity"] >= 0.45
    assert check["passed"] is True
    assert result.usage.calls == 2

    bad_provider = StubProvider(
        [
            '{"translations": ["你好奥利！"]}',
            '{"translations": ["Goodbye!"]}',
        ]
    )
    strict = ProviderTranslator(
        bad_provider,
        "m",
        backcheck_enforce=True,
        backcheck_min_similarity=0.9,
    )
    with pytest.raises(AdapterBadOutput):
        strict.translate(
            TranslationRequest(
                ("Hello Ollie!",),
                target_language="zh",
                source_language="en",
                glossary=entries,
                backcheck=True,
            )
        )
    report = validate_back_translation(
        ["Hello Ollie!"], ["Hello Ollie!"], entries, min_similarity=0.5
    )
    assert report["passed"] is True


def test_series_glossary_endpoints_and_translate_merge(ctx):
    entries = [
        {"source": "Ollie", "target": "奥利", "aliases": ["Ollie!"]},
        {"source": "Stella", "target": "斯特拉", "case_sensitive": False},
    ]
    response = ctx.client.put(
        BASE + "/series/s1/glossary",
        json={"entries": entries},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "tela.audio.glossary.v1"
    assert body["series_id"] == "s1" and body["count"] == 2 and body["version"] == 1
    get = ctx.client.get(BASE + "/series/s1/glossary", headers=auth(ctx, "reader"))
    assert get.status_code == 200, get.text
    assert get.json()["entries"][0]["target"] == "奥利"
    assert get.json()["entries"][0]["aliases"] == ["Ollie!"]

    # Empty series returns an empty glossary.
    empty = ctx.client.get(BASE + "/series/s2/glossary", headers=auth(ctx, "reader"))
    assert empty.status_code == 200 and empty.json()["count"] == 0

    # Unknown series / scope / wrong series token.
    assert ctx.client.get(
        BASE + "/series/missing/glossary", headers=auth(ctx, "reader")
    ).status_code == 404
    assert ctx.client.put(
        BASE + "/series/s1/glossary",
        json={"entries": entries},
        headers=auth(ctx, "reader"),
    ).status_code == 403
    assert ctx.client.put(
        BASE + "/series/s1/glossary",
        json={"entries": entries},
    ).status_code == 401
    add_token(ctx, "s2_producer", ["produce", "read"], series=["s2"])
    assert ctx.client.get(
        BASE + "/series/s1/glossary", headers=auth(ctx, "s2_producer")
    ).status_code == 403
    invalid = ctx.client.put(
        BASE + "/series/s1/glossary",
        json={"entries": [{"source": "", "target": "x"}]},
        headers=auth(ctx, "producer"),
    )
    assert invalid.status_code == 422

    # Translate uses the persisted series glossary.
    translator = FakeTranslator({"Hello Ollie!": "你好奥利！"})
    set_adapters(ctx, AudioAdapters(translator=translator))
    result = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello Ollie!"],
            "target_language": "zh",
            "source_language": "en",
            "series_id": "s1",
        },
        headers=auth(ctx, "producer"),
    )
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["glossary_mode"] == "enforce"
    assert data["glossary"]["term_count"] == 2
    assert data["glossary"]["consistent"] is True
    assert data["glossary"]["matched_lines"] == [0]
    assert data["glossary"]["violations"] == []
    assert data["backcheck"]["enabled"] is False

    # Request glossary overrides the series entry.
    set_adapters(ctx, AudioAdapters(translator=FakeTranslator({"Hello Ollie!": "你好欧利！"})))
    override = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello Ollie!"],
            "target_language": "zh",
            "series_id": "s1",
            "glossary": {"Ollie": "欧利"},
        },
        headers=auth(ctx, "producer"),
    )
    assert override.status_code == 200, override.text
    assert override.json()["glossary"]["entries"][0]["target"] == "欧利"

    # Enforce fails when the fixed target is missing; warn/off report only.
    set_adapters(ctx, AudioAdapters(translator=FakeTranslator({"Hello Ollie!": "你好！"})))
    enforced = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello Ollie!"],
            "target_language": "zh",
            "glossary": {"Ollie": "奥利"},
        },
        headers=auth(ctx, "producer"),
    )
    assert enforced.status_code == 502, enforced.text
    assert enforced.json()["code"] == "adapter_invalid_output"
    warned = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello Ollie!"],
            "target_language": "zh",
            "glossary": {"Ollie": "奥利"},
            "glossary_mode": "warn",
        },
        headers=auth(ctx, "producer"),
    )
    assert warned.status_code == 200, warned.text
    assert warned.json()["glossary"]["consistent"] is False
    off = ctx.client.post(
        BASE + "/audio/translate",
        json={
            "texts": ["Hello Ollie!"],
            "target_language": "zh",
            "glossary": {"Ollie": "奥利"},
            "glossary_mode": "off",
        },
        headers=auth(ctx, "producer"),
    )
    assert off.status_code == 200, off.text
    bad_glossary = ctx.client.post(
        BASE + "/audio/translate",
        json={"texts": ["Hi"], "target_language": "zh", "glossary": {"x": ""}},
        headers=auth(ctx, "producer"),
    )
    assert bad_glossary.status_code == 422


def test_dubbing_translate_with_glossary_and_backcheck_metadata(ctx):
    voice = create_voice(ctx)
    translator = FakeTranslator(
        {
            "Hello Ollie, let us begin.": "你好奥利，我们开始吧。",
            "Great work today!": "今天做得很棒！",
        }
    )
    set_adapters(ctx, AudioAdapters(translator=translator, tts=FakeTTSProvider()))
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "source_language": "en",
            "translate": True,
            "glossary": [{"source": "Ollie", "target": "奥利"}],
            "voice_map": {"ollie": voice["id"]},
            "lines": [
                {"start_frame": 0, "end_frame": 147, "text": "Hello Ollie, let us begin.", "speaker": "ollie"},
                {"start_frame": 147, "end_frame": 294, "text": "Great work today!", "speaker": "ollie"},
            ],
        },
        headers=headers(ctx, "producer", "dub-glossary-1"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert job["translation"]["glossary"]["consistent"] is True
    assert job["translation"]["glossary"]["term_count"] == 1
    assert job["results"][0]["text"] == "你好奥利，我们开始吧。"
    assert job["translated"] is True

    # Series glossary is persisted too.
    ctx.client.put(
        BASE + "/series/s1/glossary",
        json={"entries": [{"source": "Ollie", "target": "奥利"}]},
        headers=auth(ctx, "producer"),
    )
    second = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "source_language": "en",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": [
                {"start_frame": 0, "end_frame": 147, "text": "Hello Ollie, let us begin.", "speaker": "ollie"},
            ],
        },
        headers=headers(ctx, "producer", "dub-glossary-2"),
    )
    assert second.status_code == 201, second.text
    assert second.json()["translation"]["glossary"]["term_count"] == 1
    sidecar = Path(second.json()["output"]["path"])
    payload = json.loads(sidecar.read_text(encoding="utf8"))
    assert payload["translation"]["glossary"]["consistent"] is True
