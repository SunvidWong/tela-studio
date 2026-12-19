"""W3 security integration checks: redaction, local_only and egress allowlists."""

from __future__ import annotations

import logging

import pytest
from test_agent_e2e_support import (
    create_series_episode,
    rest_env,
    write_valid_script,
)

from app.providers.base import DataEgressBlocked, ProviderError, Usage
from app.providers.fake import FakeProvider
from app.providers.routing import SeriesPolicy


def _route_body(*, local_only: bool, target_provider: str = "online"):
    return {
        "targets": [
            {
                "provider": target_provider,
                "model": "online-model",
                "price": {"input_token": 0, "output_token": 0, "call": 1},
            }
        ],
        "local_only": local_only,
        "budget": {
            "per_episode": 1_000_000,
            "per_day": 5_000_000,
            "per_call": 100_000,
        },
        "timeout": 5.0,
    }


def test_local_only_and_series_egress_allowlist_through_route_api(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        online = FakeProvider("online", ["online-model"], local=False)
        env.app.state.generation.providers.register(online)

        created = env.post(
            "admin",
            "/model-routes/review.vlm",
            json=_route_body(local_only=True),
        )
        assert created.status_code == 200, created.text
        assert created.json()["local_only"] is True
        router = env.app.state.generation.providers.build_router()
        messages = [{"role": "user", "content": "review this"}]

        # local_only route must never call an online provider.
        with pytest.raises(DataEgressBlocked):
            router.call(
                "review.vlm",
                messages,
                {"text"},
                SeriesPolicy(),
                episode=episode_id,
                estimate=Usage(input_tokens=1, output_tokens=1, calls=1),
            )
        assert online.calls == 0
        assert env.get("reader", "/usage").json()["count"] == 0

        # Even with local_only disabled, default-deny series policy blocks egress.
        updated = env.post(
            "admin",
            "/model-routes/review.vlm",
            json={**_route_body(local_only=False), "expected_version": 1},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] == 2
        router = env.app.state.generation.providers.build_router()
        with pytest.raises(DataEgressBlocked):
            router.call(
                "review.vlm",
                messages,
                {"text"},
                SeriesPolicy(),
                episode=episode_id,
                estimate=Usage(input_tokens=1, output_tokens=1, calls=1),
            )
        assert online.calls == 0

        # Allowlisted provider but disallowed data type is still blocked.
        with pytest.raises(DataEgressBlocked):
            router.call(
                "review.vlm",
                messages,
                {"text"},
                SeriesPolicy(
                    allowed_providers=frozenset({"online"}),
                    allowed_data_types=frozenset({"first_frame"}),
                ),
                episode=episode_id,
                estimate=Usage(input_tokens=1, output_tokens=1, calls=1),
            )
        assert online.calls == 0

        # Explicit per-series whitelist for provider + data type permits the fake call.
        result = router.call(
            "review.vlm",
            messages,
            {"text"},
            SeriesPolicy(
                allowed_providers=frozenset({"online"}),
                allowed_data_types=frozenset({"text"}),
            ),
            episode=episode_id,
            estimate=Usage(input_tokens=1, output_tokens=1, calls=1),
        )
        assert result.provider_id == "online" and result.model == "online-model"
        assert online.calls == 1
        usage = env.get("reader", "/usage").json()
        assert usage["count"] == 1
        item = usage["items"][0]
        assert item["provider"] == "online" and item["model"] == "online-model"
        assert item["episode"] == episode_id and item["status"] == "ok"
        assert item["data_types"] == ["text"]


def test_secrets_and_tokens_never_reach_api_payloads_or_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "sk-security-secret-24680"
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        env.app.state.generation.providers.register(
            FakeProvider(
                "leaky",
                ["leaky-model"],
                local=False,
                error=ProviderError(f"auth failed key={secret} Bearer {secret}"),
            )
        )
        responses = [
            env.get("reader", "/providers"),
            env.get("reader", "/providers/leaky/models"),
            env.post("models", "/providers/leaky/test"),
            env.get("reader", "/usage"),
            env.get("reader", "/events", params={"since": 0, "timeout": 0}),
            env.get("reader", "/series"),
        ]
        writer_token = env.tokens["writer"]
        for response in responses:
            assert response.status_code == 200, response.text
            assert secret not in response.text
            assert writer_token not in response.text
            assert "api_key" not in response.text.lower()
        provider_doc = responses[0].json()
        leaky = next(
            item for item in provider_doc["providers"] if item["id"] == "leaky"
        )
        assert leaky["ok"] is False
        assert "ProviderError" in leaky["error"]
        assert secret not in caplog.text
        assert writer_token not in caplog.text
