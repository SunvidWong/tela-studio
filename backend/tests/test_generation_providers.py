"""Provider / model-route / usage API on top of app.providers (no network)."""
from __future__ import annotations

import pytest

from app.providers.base import ProviderError, Usage
from app.providers.fake import FakeProvider
from app.providers.routing import SeriesPolicy
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

SECRET = "sk-abcdefgh12345"
ROUTE = {
    "targets": [
        {
            "provider": "fake",
            "model": "fake-chat",
            "snapshot": "fake-chat@2026-11",
            "price": {"input_token": 1, "output_token": 2, "call": 5},
        }
    ],
    "local_only": True,
    "budget": {"per_episode": 1_000_000, "per_day": 5_000_000, "per_call": 100_000},
    "timeout": 30.0,
}


def test_providers_list_models_and_test(env):
    response = env.get("reader", "/providers")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [p["id"] for p in payload["providers"]] == ["fake"]
    fake = payload["providers"][0]
    assert set(fake) == {"id", "kind", "local", "enabled", "models", "ok", "error"}
    assert fake["kind"] == "FakeProvider" and fake["local"] is True and fake["ok"] is True
    assert fake["models"] == ["fake-chat", "fake-vl"] and fake["error"] is None
    assert "key" not in response.text.lower() and "secret" not in response.text.lower()

    models = env.get("reader", "/providers/fake/models")
    assert models.status_code == 200
    assert models.json() == {
        "provider": "fake",
        "ok": True,
        "models": ["fake-chat", "fake-vl"],
        "count": 2,
        "error": None,
    }

    tested = env.post("models", "/providers/fake/test")
    assert tested.status_code == 200, tested.text
    doc = tested.json()
    assert doc["provider"] == "fake" and doc["ok"] is True
    assert doc["error"] is None and doc["latency_ms"] >= 0 and doc["tested_at"]

    assert env.get("reader", "/providers/missing/models").status_code == 404
    assert env.post("models", "/providers/missing/test").status_code == 404

    # scopes
    assert env.client.get("/api/v1/providers").status_code == 401
    assert env.get("producer", "/providers").status_code == 403
    assert env.post("reader", "/providers/fake/test").status_code == 403
    assert env.post("models", "/providers/fake/test").status_code == 200


def test_failing_provider_degrades_without_leaking_secrets(env):
    env.runtime.providers.register(
        FakeProvider("broken", ["m"], local=False, error=ProviderError(f"upstream 500 key={SECRET}"))
    )

    class ExplodingProvider(FakeProvider):
        def list_models(self):  # pragma: no cover - exercised through the API
            raise RuntimeError(f"unreachable Bearer {SECRET}")

    env.runtime.providers.register(ExplodingProvider("exploding", ["x"], local=False))

    listing = env.get("reader", "/providers")
    assert listing.status_code == 200
    providers = {p["id"]: p for p in listing.json()["providers"]}
    assert providers["broken"]["ok"] is False and providers["broken"]["models"] == []
    assert "ProviderError" in providers["broken"]["error"]
    assert providers["exploding"]["ok"] is False
    assert "RuntimeError" in providers["exploding"]["error"]
    assert SECRET not in listing.text

    for provider_id in ("broken", "exploding"):
        models = env.get("reader", f"/providers/{provider_id}/models")
        assert models.status_code == 200
        body = models.json()
        assert body["ok"] is False and body["models"] == [] and body["count"] == 0
        assert body["error"] and SECRET not in models.text
        tested = env.post("models", f"/providers/{provider_id}/test")
        assert tested.status_code == 200
        result = tested.json()
        assert result["ok"] is False and SECRET not in tested.text
        if provider_id == "exploding":
            assert "RuntimeError" in result["error"]
        else:
            # FakeProvider.health() swallows ProviderError and reports False
            assert result["error"] is None


def test_model_routes_versioning_and_permissions(admin_env):
    env = admin_env
    empty = env.get("admin_reader", "/model-routes")
    assert empty.status_code == 200
    assert empty.json() == {"routes": [], "count": 0}

    created = env.post("admin", "/model-routes/prompt.write", json=ROUTE)
    assert created.status_code == 200, created.text
    route = created.json()
    assert route["task"] == "prompt.write" and route["version"] == 1
    assert route["targets"] == [
        {
            "provider": "fake",
            "model": "fake-chat",
            "snapshot": "fake-chat@2026-11",
            "price": {"input_token": 1, "output_token": 2, "second": 0, "call": 5},
        }
    ]
    assert route["local_only"] is True and route["timeout"] == 30.0
    assert route["budget"] == ROUTE["budget"]
    assert route["updated_by"] == "admin" and route["updated_at"]

    fetched = env.get("admin_reader", "/model-routes/prompt.write")
    assert fetched.status_code == 200 and fetched.json() == route
    assert env.get("admin_reader", "/model-routes").json()["count"] == 1
    assert env.get("admin_reader", "/model-routes/missing.task").status_code == 404

    # updating an existing route requires the current expected_version
    missing_version = env.post("admin", "/model-routes/prompt.write", json=ROUTE)
    assert missing_version.status_code == 422
    assert missing_version.json()["code"] == "expected_version_required"
    updated_body = {
        **ROUTE,
        "local_only": False,
        "expected_version": 1,
        "targets": [
            {"provider": "fake", "model": "fake-vl", "price": {"call": 3}},
            {"provider": "fake", "model": "fake-chat"},
        ],
    }
    updated = env.post("admin", "/model-routes/prompt.write", json=updated_body)
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2 and updated.json()["local_only"] is False
    assert [t["model"] for t in updated.json()["targets"]] == ["fake-vl", "fake-chat"]
    stale = env.post("admin", "/model-routes/prompt.write", json={**ROUTE, "expected_version": 1})
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 2

    # creating a new task route: expected_version must be 0/None
    stale_create = env.post(
        "admin", "/model-routes/script.generate", json={**ROUTE, "expected_version": 4}
    )
    assert stale_create.status_code == 409 and stale_create.json()["code"] == "stale_version"
    new_task = env.post(
        "admin", "/model-routes/script.generate", json={**ROUTE, "expected_version": 0}
    )
    assert new_task.status_code == 200 and new_task.json()["version"] == 1

    # PATCH /model-routes updates an existing route by task in the body
    patched = env.patch(
        "admin",
        "/model-routes",
        json={"task": "prompt.write", "expected_version": 2, **ROUTE, "local_only": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["version"] == 3
    patch_missing_version = env.patch(
        "admin", "/model-routes", json={"task": "prompt.write", **ROUTE}
    )
    assert patch_missing_version.status_code == 422
    patch_stale = env.patch(
        "admin", "/model-routes", json={"task": "prompt.write", "expected_version": 2, **ROUTE}
    )
    assert patch_stale.status_code == 409 and patch_stale.json()["code"] == "stale_version"
    patch_unknown = env.patch(
        "admin", "/model-routes", json={"task": "unknown.task", **ROUTE}
    )
    assert patch_unknown.status_code == 404
    bad_task = env.patch(
        "admin",
        "/model-routes",
        json={"task": "Bad Task!", "expected_version": 1, **ROUTE},
    )
    assert bad_task.status_code == 422

    # validation
    for body in [
        {**ROUTE, "targets": []},
        {**ROUTE, "targets": [{"provider": "fake"}]},
        {**ROUTE, "targets": [{"provider": "fake", "model": "m", "price": {"call": -1}}]},
        {**ROUTE, "extra": True},
        {**ROUTE, "timeout": 0},
    ]:
        response = env.post("admin", "/model-routes/validation.task", json=body)
        assert response.status_code == 422, (body, response.text)
    assert env.post("admin", "/model-routes/BadTask", json=ROUTE).status_code == 422

    # permissions: only admin (loopback) may change routes
    assert env.post("writer", "/model-routes/prompt.write", json=ROUTE).status_code == 403
    assert env.post("reader", "/model-routes/prompt.write", json=ROUTE).status_code == 403
    assert env.patch("writer", "/model-routes", json={"task": "prompt.write", **ROUTE}).status_code == 403
    assert env.client.post("/api/v1/model-routes/prompt.write", json=ROUTE).status_code == 401
    assert env.get("reader", "/model-routes").status_code == 200


def test_admin_route_change_from_non_loopback_is_forbidden(env):
    env.provision("admin", ["admin", "read"])
    assert env.post("admin", "/model-routes/prompt.write", json=ROUTE).status_code == 403
    assert env.patch(
        "admin", "/model-routes", json={"task": "prompt.write", **ROUTE}
    ).status_code == 403


def test_routes_map_converts_to_provider_task_routes(admin_env):
    env = admin_env
    assert env.post("admin", "/model-routes/review.vlm", json=ROUTE).status_code == 200
    mapping = env.runtime.providers.routes_map()
    route = mapping["review.vlm"]
    assert route.local_only is True and route.timeout == 30.0
    assert route.budget.per_episode == 1_000_000 and route.budget.per_call == 100_000
    target = route.targets[0]
    assert (target.provider, target.model) == ("fake", "fake-chat")
    assert target.snapshot == "fake-chat@2026-11"
    assert (target.price.input_token, target.price.output_token, target.price.call) == (1, 2, 5)


def test_provider_router_call_and_usage_ledger_mirror(admin_env):
    env = admin_env
    route_body = {
        **ROUTE,
        "targets": [
            {"provider": "fake", "model": "fake-chat", "price": {"input_token": 1, "output_token": 2, "call": 5}}
        ],
    }
    assert env.post("admin", "/model-routes/review.vlm", json=route_body).status_code == 200
    router = env.runtime.providers.build_router()
    result = router.call(
        "review.vlm",
        [{"role": "user", "content": "hello"}],
        {"text"},
        SeriesPolicy(),
        episode="e1",
        estimate=Usage(input_tokens=4, output_tokens=3, calls=1),
    )
    assert result.provider_id == "fake" and result.model == "fake-chat"
    assert result.text == "ok"

    usage = env.get("admin_reader", "/usage")
    assert usage.status_code == 200, usage.text
    doc = usage.json()
    assert doc["source"] == "provider_call_ledger"
    assert doc["mirrored_table"] == "provider_call"
    assert doc["mirrored"] == 1 and doc["count"] == 1
    item = doc["items"][0]
    # FakeProvider default usage: 2 input tokens, 1 output token, 1 call
    assert item["provider"] == "fake" and item["model"] == "fake-chat"
    assert item["task"] == "unknown" and item["episode"] == "e1" and item["status"] == "ok"
    assert item["usage"] == {"input_tokens": 2, "output_tokens": 1, "seconds": 0, "calls": 1}
    assert item["model_snapshot"] == "fake-chat" and item["request_id"] == "fake-1"
    assert item["data_types"] == ["text"] and item["content_hash"]
    # price: 1*2 + 2*1 + 5*1 = 9 microcredits
    assert item["cost_microcredits"] == 9 and item["cost"] == 9 / 1_000_000
    assert doc["totals"]["records"] == 1 and doc["totals"]["cost_microcredits"] == 9
    assert doc["totals"]["input_tokens"] == 2 and doc["totals"]["output_tokens"] == 1
    assert doc["totals"]["settled_records"] == 1 and doc["totals"]["pending_records"] == 0

    # mirror into the core provider_call table (idempotent on re-query)
    core_rows = env.db_rows("SELECT * FROM provider_call ORDER BY rowid")
    assert len(core_rows) == 1
    row = core_rows[0]
    assert row["provider"] == "fake" and row["model"] == "fake-chat"
    assert row["request_id"] == "fake-1" and row["status"] == "ok"
    assert row["task"] == "unknown" and row["series_id"] is None
    assert row["data_types_json"] == '["text"]'
    assert row["cost"] == 9 / 1_000_000
    again = env.get("admin_reader", "/usage").json()
    assert again["mirrored"] == 0 and again["count"] == 1
    assert len(env.db_rows("SELECT * FROM provider_call")) == 1

    # a second, annotated call (series + task + latency + seconds billing)
    call_id = env.runtime.providers.record_call(
        task="prompt.write",
        provider="fake",
        model="fake-chat",
        episode="e2",
        series_id="a",
        usage=Usage(input_tokens=10, output_tokens=20, seconds=2, calls=1),
        cost_microcredits=123,
        data_types=("text", "agent_ticket"),
        content_hash="abc123",
        request_id="req-2",
        latency_ms=42,
    )
    assert call_id

    filtered = env.get("admin_reader", "/usage", params={"task": "prompt.write"}).json()
    assert filtered["count"] == 1 and filtered["mirrored"] == 1
    assert filtered["items"][0]["call_id"] == call_id
    assert filtered["items"][0]["series_id"] == "a"
    assert filtered["items"][0]["episode"] == "e2"
    assert filtered["items"][0]["usage"]["seconds"] == 2
    assert filtered["items"][0]["latency_ms"] == 42
    assert filtered["items"][0]["data_types"] == ["agent_ticket", "text"]
    assert filtered["totals"] == {
        "records": 1,
        "input_tokens": 10,
        "output_tokens": 20,
        "seconds": 2,
        "cost_microcredits": 123,
        "settled_records": 1,
        "pending_records": 0,
    }
    assert env.get("admin_reader", "/usage", params={"episode": "e1"}).json()["count"] == 1
    assert env.get("admin_reader", "/usage", params={"episode": "e2"}).json()["count"] == 1
    assert env.get("admin_reader", "/usage", params={"provider": "fake"}).json()["count"] == 2
    assert env.get("admin_reader", "/usage", params={"provider": "other"}).json()["count"] == 0
    assert env.get("admin_reader", "/usage", params={"status": "failed"}).json()["count"] == 0

    mirrored_rows = {
        r["id"]: r for r in env.db_rows("SELECT * FROM provider_call ORDER BY rowid")
    }
    assert len(mirrored_rows) == 2
    annotated = mirrored_rows[call_id]
    assert annotated["task"] == "prompt.write" and annotated["series_id"] == "a"
    assert annotated["cost"] == pytest.approx(123 / 1_000_000)
    assert annotated["data_types_json"] == '["agent_ticket", "text"]'
    assert annotated["request_id"] == "req-2"

    # usage requires read scope
    assert env.get("writer", "/usage").status_code == 200
    assert env.get("producer", "/usage").status_code == 403
    assert env.client.get("/api/v1/usage").status_code == 401
