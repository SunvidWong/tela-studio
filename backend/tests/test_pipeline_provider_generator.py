"""script:generate provider runtime wiring: fake provider, retries, fallback."""

from __future__ import annotations

import copy
import json

from test_agent_e2e_support import (
    TARGET_SENTENCE,
    create_series_episode,
    rest_env,
    storyboard_payload,
)
from test_pipeline_support import ScriptedGenerator, good_candidate

from app.providers.base import ModelResponse, ProviderError, Usage
from app.providers.fake import FakeProvider


def _route(env, provider_id="fake", model="fake-chat"):
    response = env.post(
        "admin",
        "/model-routes/script.generate",
        json={
            "targets": [{"provider": provider_id, "model": model}],
            "local_only": True,
            "expected_version": 0,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _valid_payload(shots):
    return storyboard_payload(
        shots, targets=(TARGET_SENTENCE,), characters=("ollie", "pinch")
    )


def _broken_payload(shots):
    payload = _valid_payload(shots)
    broken = copy.deepcopy(payload)
    broken["segments"][0]["beats"][1]["start_frame"] = 100
    return broken


class ScriptedProvider(FakeProvider):
    """FakeProvider returning scripted texts/exceptions per chat call."""

    def __init__(self, provider_id: str, items):
        super().__init__(provider_id, ["scripted-model"], local=True)
        self.items = list(items)
        self.calls = 0
        self.messages = []

    def chat(self, messages, model, response_format=None, timeout=None, *, frames=()):
        self.capabilities(model)
        self.calls += 1
        self.messages.append(messages)
        index = min(self.calls - 1, len(self.items) - 1)
        item = self.items[index]
        if isinstance(item, Exception):
            raise item
        if not isinstance(item, str):
            item = json.dumps(item)
        return ModelResponse(
            item,
            self.provider_id,
            model,
            model,
            f"scripted-{self.calls}",
            Usage(10, 20),
        )


def _generate(env, episode_id, *, expected_version=0, key=None):
    return env.post(
        "writer",
        f"/episodes/{episode_id}/script:generate",
        json={
            "expected_version": expected_version,
            "outline": "Ollie and Pinch greet each other.",
            "target_sentences": [TARGET_SENTENCE],
        },
        key=key,
    )


def test_script_generate_uses_configured_fake_provider(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _route(env)
        fake = env.app.state.generation.providers.provider("fake")
        payload = _valid_payload(base["shots"])
        fake.text = json.dumps(payload)

        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "accepted"
        assert body["version"] == 1
        assert body["source"] == "generated"
        assert body["generator"] == "provider:fake"
        assert body["model"] == "fake-chat"
        assert body["author_agent"] == "writer"
        assert body["attempts"] == [
            {"attempt": 1, "ok": True, "problem_codes": []}
        ]
        assert body["validation"]["valid"] is True
        assert len(body["script"]["segments"]) == 2
        assert fake.calls == 1

        # Usage is flushed to the provider runtime ledger after commit.
        usage = env.get("reader", "/usage", params={"task": "script.generate"})
        assert usage.status_code == 200, usage.text
        doc = usage.json()
        assert doc["count"] == 1
        item = doc["items"][0]
        assert item["provider"] == "fake" and item["model"] == "fake-chat"
        assert item["task"] == "script.generate"
        assert item["episode"] == episode_id
        assert item["usage"]["input_tokens"] == 2

        # Immutable version + diff remain intact across generated versions.
        assert env.get(
            "reader", f"/episodes/{episode_id}/script/versions"
        ).json()[0]["generator"] == "provider:fake"
        second = _generate(env, episode_id, expected_version=1)
        assert second.status_code == 200, second.text
        assert second.json()["version"] == 2
        diff = env.get(
            "reader",
            f"/episodes/{episode_id}/script/diff",
            params={"from_version": 1, "to_version": 2},
        )
        assert diff.status_code == 200
        assert diff.json()["identical"] is True


def test_script_generate_retries_with_provider_feedback_then_succeeds(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        provider = ScriptedProvider(
            "scripted",
            [
                _broken_payload(base["shots"]),
                _valid_payload(base["shots"]),
            ],
        )
        env.app.state.generation.providers.register(provider)
        _route(env, "scripted", "scripted-model")

        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "accepted"
        assert body["generator"] == "provider:scripted"
        assert body["model"] == "scripted-model"
        assert [attempt["ok"] for attempt in body["attempts"]] == [False, True]
        assert body["attempts"][0]["problem_codes"] == ["timeline_gap"]
        assert provider.calls == 2
        # The prior validation error is fed back to the provider on retry.
        second_user = provider.messages[1][1]["content"]
        assert "timeline_gap" in second_user
        assert "feedback" in second_user


def test_script_generate_succeeds_on_third_attempt_after_two_failures(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        provider = ScriptedProvider(
            "scripted",
            [
                "not valid json at all",
                ProviderError("temporary upstream failure"),
                _valid_payload(base["shots"]),
            ],
        )
        env.app.state.generation.providers.register(provider)
        _route(env, "scripted", "scripted-model")

        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "accepted"
        assert [attempt["ok"] for attempt in body["attempts"]] == [
            False,
            False,
            True,
        ]
        assert body["attempts"][0]["problem_codes"] == ["generator_error"]
        assert body["attempts"][1]["problem_codes"] == ["generator_error"]
        assert provider.calls == 3
        assert "generator_error" in provider.messages[1][1]["content"]
        assert "generator_error" in provider.messages[2][1]["content"]
        assert body["version"] == 1
        assert len(
            env.get("reader", f"/episodes/{episode_id}/script/versions").json()
        ) == 1


def test_script_generate_rejected_after_more_than_two_retries(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        provider = ScriptedProvider(
            "scripted",
            [_broken_payload(base["shots"])],
        )
        env.app.state.generation.providers.register(provider)
        _route(env, "scripted", "scripted-model")

        response = _generate(env, episode_id)
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "generation_rejected"
        details = body["details"]
        assert details["status"] == "rejected"
        assert details["generator"] == "provider:scripted"
        assert len(details["attempts"]) == 3
        assert all(not attempt["ok"] for attempt in details["attempts"])
        assert any(problem["code"] == "timeline_gap" for problem in details["problems"])
        assert provider.calls == 3
        assert env.get("reader", f"/episodes/{episode_id}/script/versions").json() == []
        assert env.get(
            "reader", f"/episodes/{episode_id}"
        ).json()["current_script_version"] == 0


def test_script_generate_provider_error_exhausts_retries(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        provider = ScriptedProvider(
            "scripted",
            [ProviderError("backend unavailable")],
        )
        env.app.state.generation.providers.register(provider)
        _route(env, "scripted", "scripted-model")

        response = _generate(env, episode_id)
        assert response.status_code == 422
        details = response.json()["details"]
        assert details["status"] == "rejected"
        assert len(details["attempts"]) == 3
        assert {problem["code"] for problem in details["problems"]} == {
            "generator_error"
        }
        assert provider.calls == 3


def test_script_generate_falls_back_to_deterministic_without_route(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["generator"] == "deterministic-fake"
        assert body["model"] == "fake-storyboard-v1"
        assert body["status"] == "accepted"
        assert body["attempts"] == [
            {"attempt": 1, "ok": True, "problem_codes": []}
        ]


def test_script_generate_ignores_online_only_route_and_falls_back(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        online = FakeProvider("online", ["online-model"], local=False, text="online")
        env.app.state.generation.providers.register(online)
        _route(env, "online", "online-model")

        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["generator"] == "deterministic-fake"
        assert online.calls == 0


def test_script_generate_prefers_injected_generator_over_provider(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        fake = env.app.state.generation.providers.provider("fake")
        fake.text = json.dumps(_valid_payload(base["shots"]))
        _route(env)
        injected = ScriptedGenerator([good_candidate])
        env.app.state.storyboard_generator = injected

        response = _generate(env, episode_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["generator"] == "scripted-fake"
        assert body["model"] == "scripted-v0"
        assert fake.calls == 0
        assert len(injected.calls) == 1
