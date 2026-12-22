"""Managed webhook subscriptions: CRUD, URL policy, secret handling, test send
and coexist with the legacy env/YAML webhook (all HTTP mocked)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_delivery_support import (
    BASE,
    EP,
    add_review,
    create_approved_cut,
    make_delivery_client,
    make_file,
    seed_audio_asset,
    seed_render,
)

from app.core.auth import provision
from app.core.config import Settings
from app.delivery import webhook_subscriptions as subs
from app.delivery.migrations import ensure_schema as ensure_delivery_schema
from app.main import create_app

WEBHOOK_ENV = (
    "TELA_WEBHOOK_URL",
    "TELA_WEBHOOK_EVENTS",
    "TELA_WEBHOOK_SECRET",
    "TELA_WEBHOOK_TIMEOUT",
    "TELA_WEBHOOK_RETRIES",
    "TELA_WEBHOOK_BACKOFF_SEC",
    "TELA_WEBHOOK_ALLOWED_HOSTS",
    "TELA_WEBHOOK_ALLOW_ONLINE",
)


def _clear_webhook_env(monkeypatch):
    for name in WEBHOOK_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def wh(tmp_path):
    root = tmp_path / "tela"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50001)) as client:
        with app.state.db.write() as db:
            for name, scopes in (
                ("admin", ["admin", "read"]),
                ("reader", ["read"]),
                ("producer", ["produce", "read"]),
            ):
                provision(
                    db,
                    name,
                    scopes,
                    lambda token, name=name: tokens.__setitem__(name, token),
                    rate_limit=100_000,
                    daily_write_limit=100_000,
                )
        yield SimpleNamespace(
            client=client, app=app, root=root, tokens=tokens, tmp_path=tmp_path
        )


def auth(ctx, role="admin"):
    return {"Authorization": "Bearer " + ctx.tokens[role]}


def _create(ctx, **body):
    payload = {"name": "ops-hook", "url": "http://127.0.0.1:9999/hook"}
    payload.update(body)
    response = ctx.client.post(BASE + "/webhooks", json=payload, headers=auth(ctx))
    return response


def _verify_signature(secret: str, request: httpx.Request) -> bool:
    header = request.headers.get("X-Tela-Signature", "")
    parts = dict(part.split("=", 1) for part in header.split(",") if "=" in part)
    timestamp = parts.get("t")
    if not timestamp or timestamp != request.headers.get("X-Tela-Timestamp"):
        return False
    expected = hmac.new(
        secret.encode("utf8"),
        f"{timestamp}.".encode() + request.content,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(parts.get("v1", ""), expected)


def test_subscription_crud_requires_local_admin_and_validates_url(wh, monkeypatch):
    _clear_webhook_env(monkeypatch)
    assert wh.client.get(BASE + "/webhooks").status_code == 401
    for role in ("reader", "producer"):
        assert wh.client.get(BASE + "/webhooks", headers=auth(wh, role)).status_code == 403
        denied = wh.client.post(
            BASE + "/webhooks",
            json={"name": "x", "url": "http://127.0.0.1:9999/hook"},
            headers=auth(wh, role),
        )
        assert denied.status_code == 403

    # Public host blocked by default (reuse existing egress policy).
    blocked = _create(wh, url="https://hooks.example.test/notify")
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["code"] == "webhook_target_not_allowed"
    assert blocked.json()["details"]["reason"] == "host_not_allowed"

    # Credentials / non-http schemes / bad events / extra fields rejected.
    for url in ("https://user:pass@127.0.0.1:9999/hook", "ftp://127.0.0.1/hook"):
        bad = _create(wh, url=url)
        assert bad.status_code == 422, bad.text
        assert bad.json()["code"] == "webhook_target_not_allowed"
    bad_event = _create(wh, events=["not.real"])
    assert bad_event.status_code == 422
    extra = _create(wh, bogus=True)
    assert extra.status_code == 422

    # Allowlist env allows a public host, matching the legacy webhook policy.
    monkeypatch.setenv("TELA_WEBHOOK_ALLOWED_HOSTS", "*.example.test")
    allowed = _create(wh, url="https://hooks.example.test/notify")
    assert allowed.status_code == 201, allowed.text
    doc = allowed.json()
    assert doc["id"].startswith("wh_")
    assert doc["host"] == "hooks.example.test"
    assert doc["events"] == ["episode.delivered"]
    assert doc["signed"] is True and doc["secret_present"] is True
    assert doc["secret"].startswith("whsec_")
    assert doc["secret_masked"] == "whsec_…" + doc["secret"][-4:]
    assert doc["secret_returned_once"] is True
    secret = doc["secret"]

    listed = wh.client.get(BASE + "/webhooks", headers=auth(wh)).json()
    assert listed["count"] == 1
    assert listed["legacy"]["configured"] is False
    item = listed["items"][0]
    assert "secret" not in item and "secret_returned_once" not in item
    assert item["secret_masked"] == "whsec_…" + secret[-4:]
    assert secret not in json.dumps(listed)

    detail = wh.client.get(
        f"{BASE}/webhooks/{doc['id']}", headers=auth(wh)
    )
    assert detail.status_code == 200
    assert "secret" not in detail.json()
    assert secret not in detail.text
    assert (
        wh.client.get(BASE + "/webhooks/wh_missing", headers=auth(wh)).status_code
        == 404
    )

    # Update fields + rotate secret: new secret returned once, old one gone.
    updated = wh.client.patch(
        f"{BASE}/webhooks/{doc['id']}",
        json={
            "name": "renamed",
            "events": ["episode.delivered", "report.daily"],
            "description": "ops",
            "enabled": False,
            "rotate_secret": True,
        },
        headers=auth(wh),
    )
    assert updated.status_code == 200, updated.text
    up_doc = updated.json()
    assert up_doc["name"] == "renamed"
    assert up_doc["events"] == ["episode.delivered", "report.daily"]
    assert up_doc["enabled"] is False
    assert up_doc["secret_returned_once"] is True
    assert up_doc["secret"].startswith("whsec_") and up_doc["secret"] != secret
    assert secret not in json.dumps(up_doc)
    after = wh.client.get(BASE + "/webhooks", headers=auth(wh)).json()
    assert after["items"][0]["secret_masked"] == "whsec_…" + up_doc["secret"][-4:]
    assert secret not in json.dumps(after)
    assert up_doc["secret"] not in json.dumps(after)

    # Disabled filter and event filter.
    assert wh.client.get(
        BASE + "/webhooks", params={"enabled": "false"}, headers=auth(wh)
    ).json()["count"] == 1
    assert wh.client.get(
        BASE + "/webhooks", params={"enabled": "true"}, headers=auth(wh)
    ).json()["count"] == 0
    assert wh.client.get(
        BASE + "/webhooks", params={"event": "report.daily"}, headers=auth(wh)
    ).json()["count"] == 1
    bad_filter = wh.client.get(
        BASE + "/webhooks", params={"event": "bogus.event"}, headers=auth(wh)
    )
    assert bad_filter.status_code == 422

    # URL re-validation on PATCH.
    bad_patch = wh.client.patch(
        f"{BASE}/webhooks/{doc['id']}",
        json={"url": "https://not-allowed.test/hook"},
        headers=auth(wh),
    )
    assert bad_patch.status_code == 422

    deleted = wh.client.delete(f"{BASE}/webhooks/{doc['id']}", headers=auth(wh))
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": doc["id"]}
    assert wh.client.delete(
        f"{BASE}/webhooks/{doc['id']}", headers=auth(wh)
    ).status_code == 404


def test_test_send_signature_receipts_logs_and_blocked_retry(wh, monkeypatch, caplog):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0")
    created = _create(wh)
    assert created.status_code == 201, created.text
    doc = created.json()
    secret = doc["secret"]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    wh.app.state.webhook_transport = httpx.MockTransport(handler)
    caplog.set_level(logging.INFO, logger="tela.webhook")
    tested = wh.client.post(
        f"{BASE}/webhooks/{doc['id']}/test", headers=auth(wh)
    )
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["event"] == "webhook.test"
    assert body["webhook"]["status"] == "delivered"
    assert body["webhook"]["delivered"] is True
    assert body["webhook"]["signed"] is True
    assert body["delivery_id"].startswith("whd_")
    assert body["subscription"]["last_status"] == "delivered"
    assert secret not in tested.text
    assert len(requests) == 1
    request = requests[0]
    assert _verify_signature(secret, request)
    assert request.headers["X-Tela-Subscription"] == doc["id"]
    payload = json.loads(request.content)
    assert payload["event"] == "webhook.test"
    assert payload["schema"] == subs.TEST_SCHEMA
    assert payload["subscription"] == {"id": doc["id"], "name": "ops-hook"}
    assert "secret" not in request.content.decode("utf8")
    assert secret not in caplog.text

    deliveries = wh.client.get(
        f"{BASE}/webhooks/{doc['id']}/deliveries", headers=auth(wh)
    )
    assert deliveries.status_code == 200
    items = deliveries.json()["items"]
    assert len(items) == 1
    assert items[0]["event"] == "webhook.test"
    assert items[0]["status"] == "delivered"
    assert items[0]["trigger"] == "test"
    assert secret not in json.dumps(items)

    # Failure retries once, records failed receipt and does not leak the secret.
    attempts = []

    def failing(request: httpx.Request):
        attempts.append(request)
        return httpx.Response(500, json={"error": "boom"})

    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "1")
    wh.app.state.webhook_transport = httpx.MockTransport(failing)
    failed = wh.client.post(
        f"{BASE}/webhooks/{doc['id']}/test", headers=auth(wh)
    )
    assert failed.status_code == 200
    assert failed.json()["webhook"]["status"] == "failed"
    assert failed.json()["webhook"]["attempt_count"] == 2
    assert len(attempts) == 2
    assert secret not in failed.text

    # Blocked at send time (public URL allowlist removed) is recorded too.
    monkeypatch.setenv("TELA_WEBHOOK_ALLOWED_HOSTS", "*.example.test")
    allowed = _create(wh, name="public", url="https://hooks.example.test/hook")
    assert allowed.status_code == 201
    pub = allowed.json()
    monkeypatch.delenv("TELA_WEBHOOK_ALLOWED_HOSTS")
    blocked = wh.client.post(
        f"{BASE}/webhooks/{pub['id']}/test", headers=auth(wh)
    )
    assert blocked.status_code == 200
    assert blocked.json()["webhook"]["status"] == "blocked"
    assert blocked.json()["webhook"]["delivered"] is False
    history = wh.client.get(
        f"{BASE}/webhooks/{pub['id']}/deliveries", headers=auth(wh)
    ).json()
    assert history["count"] == 1 and history["items"][0]["status"] == "blocked"
    assert "secret" not in json.dumps(history)

    assert (
        wh.client.post(
            BASE + "/webhooks/wh_missing/test", headers=auth(wh)
        ).status_code
        == 404
    )
    assert (
        wh.client.get(
            BASE + "/webhooks/wh_missing/deliveries", headers=auth(wh)
        ).status_code
        == 404
    )


def test_managed_subscription_coexists_with_legacy_webhook_on_delivery(tmp_path, monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9998/legacy")
    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "episode.delivered")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", "legacy-secret")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0")
    received: list[httpx.Request] = []

    def handler(request: httpx.Request):
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    with make_delivery_client(tmp_path) as client:
        ensure_delivery_schema(client.app.state.db)
        with client.app.state.db.write() as db:
            created = subs.create_subscription(
                db,
                None,
                subs.SubscriptionCreate(
                    name="managed-hook",
                    url="http://127.0.0.1:9999/managed",
                    events=["episode.delivered", "report.daily"],
                ),
                actor="admin",
            )
        client.app.state.webhook_transport = httpx.MockTransport(handler)
        m1 = make_file(client, "audio/m1.wav", "music-bytes")
        seed_render(client, "r1", path=make_file(client, "clips/r1.mp4"))
        cut = create_approved_cut(
            client,
            ("r1",),
            tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
        )
        seed_audio_asset(client, "m1", license_status="verified", path=m1)
        add_review(client, cut["id"], cut["version"], verdict="pass", reviewer="alice")

        first = client.post(
            f"{BASE}/episodes/{EP}/deliver",
            json={"cut_id": cut["id"], "note": "coexist"},
            headers={"Idempotency-Key": "managed-dlv-1"},
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["webhook"]["status"] == "delivered"
        assert body["webhook"]["signed"] is True
        assert body["webhooks"]["attempted"] == 1
        assert body["webhooks"]["delivered"] == 1
        receipt = body["webhooks"]["subscriptions"][0]
        assert receipt["subscription_id"] == created["id"]
        assert receipt["status"] == "delivered"
        assert receipt["signed"] is True
        assert created["secret"] not in first.text
        assert len(received) == 2
        by_path = {request.url.path: request for request in received}
        assert set(by_path) == {"/legacy", "/managed"}
        assert _verify_signature("legacy-secret", by_path["/legacy"])
        assert _verify_signature(created["secret"], by_path["/managed"])
        assert by_path["/managed"].headers["X-Tela-Subscription"] == created["id"]
        payload = json.loads(by_path["/managed"].content)
        assert payload["event"] == "episode.delivered"
        assert payload["episode"]["id"] == EP
        assert payload["delivery"]["delivery_id"] == body["delivery_id"]

        with client.app.state.db.connect() as db:
            history = subs.list_deliveries(db, created["id"])
        assert history["count"] == 1
        assert history["items"][0]["event"] == "episode.delivered"
        assert history["items"][0]["trigger"] == "delivery"
        assert created["secret"] not in json.dumps(history)

        # Replay does not resend either the legacy or managed webhook.
        replay = client.post(
            f"{BASE}/episodes/{EP}/deliver",
            json={"cut_id": cut["id"], "note": "coexist"},
            headers={"Idempotency-Key": "managed-dlv-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["webhook"]["status"] == "skipped_replay"
        assert replay.json()["webhooks"]["status"] == "skipped_replay"
        assert len(received) == 2
