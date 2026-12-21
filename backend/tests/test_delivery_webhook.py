"""Tests for delivery webhook notifications (mocked HTTP transport)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging

import httpx
import pytest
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

from app.delivery import webhook
from app.delivery.webhook import (
    build_delivery_payload,
    check_webhook_target,
    dispatch_webhook,
    load_webhook_config,
)


def _clear_webhook_env(monkeypatch):
    for name in (
        "TELA_WEBHOOK_URL",
        "TELA_WEBHOOK_EVENTS",
        "TELA_WEBHOOK_SECRET",
        "TELA_WEBHOOK_TIMEOUT",
        "TELA_WEBHOOK_RETRIES",
        "TELA_WEBHOOK_BACKOFF_SEC",
        "TELA_WEBHOOK_ALLOWED_HOSTS",
        "TELA_WEBHOOK_ALLOW_ONLINE",
    ):
        monkeypatch.delenv(name, raising=False)


def _sample_delivery_response():
    return {
        "delivery_id": "dlv_123",
        "episode_id": EP,
        "series_id": "s1",
        "version": 2,
        "cut": {"id": "cut_1", "version": 3},
        "mode": "strict",
        "degraded": False,
        "include_stems": True,
        "note": "ship it",
        "request_params": {
            "mode": "strict",
            "burn_in": True,
            "include_stems": True,
            "force_reassemble": False,
            "note": "ship it",
        },
        "video": {
            "path": "/data/EP01_full_subs.mp4",
            "sha256": "abc",
            "real": True,
            "degraded": False,
            "burned_in": True,
            "width": 1376,
            "height": 768,
        },
        "deliverables": {
            "manifest": {
                "relative": "EP01_manifest.json",
                "path": "/data/EP01_manifest.json",
                "sha256": "m",
                "size_bytes": 10,
            },
            "audit_report": {
                "relative": "EP01_audit_report.json",
                "path": "/data/EP01_audit_report.json",
                "sha256": "a",
                "size_bytes": 20,
            },
            "stems": [
                {
                    "relative": "stems/dialogue.wav",
                    "stem_path": "/data/stems/dialogue.wav",
                    "metadata_path": "/data/stems/dialogue.json",
                    "sha256": "s",
                    "placeholder": False,
                }
            ],
        },
        "checksums": {
            "algorithm": "sha256",
            "path": "/data/EP01_checksums.json",
            "files": {"EP01_manifest.json": "m", "EP01_audit_report.json": "a"},
            "verification": {"checked": 2, "drifted": 0, "ok": True},
        },
        "gates": [{"gate": "q3_review", "passed": True, "detail": {}}],
        "warnings": [],
        "audit_report": {"schema": "tela.delivery.delivery_audit.v1"},
    }


def test_webhook_not_configured_does_nothing(monkeypatch):
    _clear_webhook_env(monkeypatch)
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(200, json={"ok": True})

    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=httpx.MockTransport(handler),
    )
    assert receipt["configured"] is False
    assert receipt["status"] == "not_configured"
    assert called == []


def test_webhook_host_policy_blocks_public_and_allows_allowlist_or_opt_in(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "https://hooks.example.test/notify?token=abc")

    def handler(request):
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    def resolver(host, port):
        return ["93.184.216.34"]
    config = load_webhook_config(None)
    decision = check_webhook_target(config)
    assert decision["allowed"] is False
    assert decision["reason"] == "host_not_allowed"
    blocked = dispatch_webhook(
        None, "episode.delivered", {"event": "episode.delivered"}, transport=transport
    )
    assert blocked["status"] == "blocked"
    assert blocked["delivered"] is False
    assert blocked["host"] == "hooks.example.test"
    assert "TELA_WEBHOOK_ALLOWED_HOSTS" in blocked["hint"]

    monkeypatch.setenv("TELA_WEBHOOK_ALLOWED_HOSTS", "*.example.test")
    delivered = dispatch_webhook(
        None, "episode.delivered", {"event": "episode.delivered"}, transport=transport
    )
    assert delivered["status"] == "delivered"
    assert delivered["target_policy"] == "allowlist"

    monkeypatch.delenv("TELA_WEBHOOK_ALLOWED_HOSTS")
    monkeypatch.setenv("TELA_WEBHOOK_ALLOW_ONLINE", "1")
    delivered_online = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=transport,
        resolver=resolver,
    )
    assert delivered_online["status"] == "delivered"
    assert delivered_online["target_policy"] == "online_opt_in"


def test_webhook_rejects_credentials_and_bad_scheme(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "https://user:pass@127.0.0.1/hook")
    decision = check_webhook_target(load_webhook_config(None))
    assert decision["allowed"] is False
    assert decision["reason"] == "invalid_url"
    monkeypatch.setenv("TELA_WEBHOOK_URL", "ftp://127.0.0.1/hook")
    assert check_webhook_target(load_webhook_config(None))["reason"] == "invalid_url"
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    assert check_webhook_target(load_webhook_config(None))["allowed"] is True


def test_webhook_payload_signature_and_secret_not_logged(monkeypatch, caplog):
    _clear_webhook_env(monkeypatch)
    secret = "super-secret-webhook-key"
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", secret)
    captured = {}

    def handler(request: httpx.Request):
        captured["request"] = request
        return httpx.Response(200, json={"ok": True})

    caplog.set_level(logging.INFO, logger="tela.webhook")
    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        build_delivery_payload(_sample_delivery_response()),
        transport=httpx.MockTransport(handler),
    )
    assert receipt["status"] == "delivered"
    assert receipt["delivered"] is True
    assert receipt["signed"] is True
    assert receipt["attempt_count"] == 1
    assert receipt["status_code"] == 200
    request = captured["request"]
    assert request.method == "POST"
    assert str(request.url) == "http://127.0.0.1:9999/hook"
    body = request.content
    payload = json.loads(body)
    assert payload["event"] == "episode.delivered"
    assert payload["timestamp"].endswith("Z")
    assert payload["episode"] == {"id": EP, "series_id": "s1"}
    assert payload["delivery"]["delivery_id"] == "dlv_123"
    assert payload["delivery"]["version"] == 2
    assert payload["delivery"]["cut_id"] == "cut_1"
    assert payload["delivery"]["deliverables"]["manifest"]["sha256"] == "m"
    assert payload["delivery"]["deliverables"]["stems"][0]["relative"] == "stems/dialogue.wav"
    assert payload["delivery"]["checksums"]["file_count"] == 2
    assert payload["audit"]["artifact"]["sha256"] == "a"
    sent_at = request.headers["X-Tela-Timestamp"]
    assert sent_at == receipt["sent_at"]
    assert sent_at.endswith("Z")
    assert payload["timestamp"].endswith("Z")
    expected_signature = hmac.new(
        secret.encode("utf8"), f"{sent_at}.".encode() + body, hashlib.sha256
    ).hexdigest()
    assert request.headers["X-Tela-Signature"] == f"t={sent_at},v1={expected_signature}"
    assert request.headers["X-Tela-Event"] == "episode.delivered"
    assert request.headers["X-Tela-Delivery"] == "dlv_123"
    assert secret not in json.dumps(receipt)
    assert secret not in caplog.text
    assert "hooks" not in caplog.text or "127.0.0.1" in caplog.text


def test_webhook_retries_5xx_with_backoff_then_succeeds(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "2")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0.25")
    statuses = iter([500, 503, 200])
    calls = []
    sleeps = []

    def handler(request):
        status = next(statuses)
        calls.append(status)
        return httpx.Response(status, json={"ok": status == 200})

    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=httpx.MockTransport(handler),
        sleeper=sleeps.append,
    )
    assert calls == [500, 503, 200]
    assert receipt["status"] == "delivered"
    assert receipt["attempt_count"] == 3
    assert [item["status_code"] for item in receipt["attempts"]] == [500, 503, 200]
    assert sleeps == [0.25, 0.5]


def test_webhook_retries_timeout_then_fails_without_leaking_secret(monkeypatch, caplog):
    _clear_webhook_env(monkeypatch)
    secret = "do-not-log-me-secret"
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook?key=" + secret)
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "1")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0.01")
    calls = []
    sleeps = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    caplog.set_level(logging.WARNING, logger="tela.webhook")
    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=httpx.MockTransport(handler),
        sleeper=sleeps.append,
    )
    assert len(calls) == 2
    assert receipt["status"] == "failed"
    assert receipt["delivered"] is False
    assert receipt["error"] == "timeout"
    assert receipt["attempt_count"] == 2
    assert all(item["error"] == "timeout" for item in receipt["attempts"])
    assert sleeps == [0.01]
    assert secret not in json.dumps(receipt)
    assert secret not in caplog.text
    assert "webhook delivery failed" in caplog.text


def test_webhook_4xx_is_not_retried(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "3")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(400, json={"error": "bad"})

    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )
    assert len(calls) == 1
    assert receipt["status"] == "failed"
    assert receipt["status_code"] == 400
    assert receipt["attempt_count"] == 1


def test_webhook_event_filter(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "episode.delivered")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200)

    receipt = dispatch_webhook(
        None,
        "resolve_bridge.completed",
        {"event": "resolve_bridge.completed"},
        transport=httpx.MockTransport(handler),
    )
    assert receipt["status"] == "event_not_subscribed"
    assert calls == []

    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "*")
    delivered = dispatch_webhook(
        None,
        "resolve_bridge.completed",
        {"event": "resolve_bridge.completed"},
        transport=httpx.MockTransport(handler),
    )
    assert delivered["status"] == "delivered"
    assert len(calls) == 1


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def test_deliver_endpoint_sends_webhook_once_and_skips_replay(dclient, monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", "integration-secret")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0")
    received = []

    def handler(request: httpx.Request):
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    dclient.app.state.webhook_transport = httpx.MockTransport(handler)
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
    )
    seed_audio_asset(dclient, "m1", license_status="verified", path=m1)
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")

    first = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
        headers={"Idempotency-Key": "dlv-hook-1"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["webhook"]["status"] == "delivered"
    assert body["webhook"]["event"] == "episode.delivered"
    assert body["webhook"]["signed"] is True
    assert len(received) == 1
    payload = json.loads(received[0].content)
    assert payload["event"] == "episode.delivered"
    assert payload["episode"]["id"] == EP
    assert payload["delivery"]["delivery_id"] == body["delivery_id"]
    assert payload["delivery"]["version"] == 1
    assert payload["delivery"]["note"] == "ship it"
    assert payload["audit"]["artifact"]["sha256"] == body["deliverables"]["audit_report"]["sha256"]
    assert "integration-secret" not in received[0].content.decode("utf8")

    # Same Idempotency-Key replays the cached response and does not re-notify.
    replay_key = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
        headers={"Idempotency-Key": "dlv-hook-1"},
    )
    assert replay_key.status_code == 200
    assert replay_key.json()["webhook"]["status"] == "skipped_replay"
    assert len(received) == 1

    # Receipt replay without a key also does not re-notify.
    replay_receipt = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
    )
    assert replay_receipt.status_code == 200
    assert replay_receipt.json()["idempotent_replay"] is True
    assert replay_receipt.json()["webhook"]["status"] == "skipped_replay"
    assert len(received) == 1


def test_webhook_allow_online_resolves_and_blocks_private_or_link_local(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "https://hooks.example.test/hook")
    monkeypatch.setenv("TELA_WEBHOOK_ALLOW_ONLINE", "1")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    for blocked_ip in ("169.254.169.254", "127.0.0.1", "10.0.0.5", "::ffff:169.254.169.254"):
        receipt = dispatch_webhook(
            None,
            "episode.delivered",
            {"event": "episode.delivered"},
            transport=transport,
            resolver=lambda host, port, ip=blocked_ip: [ip],
        )
        assert receipt["status"] == "blocked"
        assert receipt["reason"] == "host_resolves_to_blocked_address"
    assert calls == []

    def failing_resolver(host, port):
        raise OSError("dns down")

    failed = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=transport,
        resolver=failing_resolver,
    )
    assert failed["status"] == "blocked"
    assert failed["reason"] == "dns_resolution_failed"

    allowed = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=transport,
        resolver=lambda host, port: ["93.184.216.34"],
    )
    assert allowed["status"] == "delivered"
    assert allowed["target_policy"] == "online_opt_in"

    # IPv4-mapped link-local literal is rejected even with ALLOW_ONLINE.
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://[::ffff:169.254.169.254]/hook")
    literal = check_webhook_target(load_webhook_config(None))
    assert literal["allowed"] is False
    assert literal["reason"] == "host_not_allowed"


def test_webhook_total_time_budget_caps_retries(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "5")
    monkeypatch.setenv("TELA_WEBHOOK_TIMEOUT", "30")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "10")
    monkeypatch.setenv("TELA_WEBHOOK_MAX_TOTAL_SEC", "0.5")
    ticks = {"t": 0.0}

    def fake_clock():
        ticks["t"] += 0.2
        return ticks["t"]

    monkeypatch.setattr(webhook.time, "monotonic", fake_clock)
    calls = []
    sleeps = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("timeout", request=request)

    receipt = dispatch_webhook(
        None,
        "episode.delivered",
        {"event": "episode.delivered"},
        transport=httpx.MockTransport(handler),
        sleeper=sleeps.append,
    )
    assert receipt["status"] == "failed"
    assert receipt["budget_exhausted"] is True
    assert receipt["max_total_sec"] == 0.5
    assert receipt["attempt_count"] < 6
    assert len(calls) == receipt["attempt_count"]
    assert len(sleeps) <= 1


def test_deliver_webhook_failure_persisted_to_outbox_and_resend(dclient, monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", "outbox-secret")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0")
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "1")
    outcomes = {"status": 500}
    received = []

    def handler(request):
        received.append(request)
        return httpx.Response(outcomes["status"], json={"ok": outcomes["status"] == 200})

    dclient.app.state.webhook_transport = httpx.MockTransport(handler)
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
    )
    seed_audio_asset(dclient, "m1", license_status="verified", path=m1)
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    delivered = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    assert body["webhook"]["status"] == "failed"
    assert body["webhook"]["attempt_count"] == 2
    outbox_id = body["webhook"]["outbox_id"]
    assert outbox_id

    listed = dclient.get(f"{BASE}/webhooks/outbox", params={"status": "failed"}).json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == outbox_id
    assert listed["items"][0]["episode_id"] == EP
    assert "outbox-secret" not in json.dumps(listed)

    # Simulate a stale outbox payload timestamp (old event) before resending.
    with dclient.app.state.db.write() as db:
        row = db.execute(
            "SELECT payload_json FROM webhook_outbox WHERE id=?", (outbox_id,)
        ).fetchone()
        stored_payload = json.loads(row["payload_json"])
        original_id = stored_payload["id"]
        stored_payload["timestamp"] = "2020-01-01T00:00:00Z"
        db.execute(
            "UPDATE webhook_outbox SET payload_json=? WHERE id=?",
            (json.dumps(stored_payload), outbox_id),
        )
    received.clear()
    outcomes["status"] = 200
    resent = dclient.post(f"{BASE}/webhooks/outbox/{outbox_id}/resend")
    assert resent.status_code == 200, resent.text
    resent_body = resent.json()
    assert resent_body["webhook"]["status"] == "delivered"
    assert resent_body["item"]["status"] == "delivered"
    assert resent_body["item"]["delivered_at"]
    assert len(received) == 1
    resend_request = received[0]
    sent_at = resend_request.headers["X-Tela-Timestamp"]
    assert sent_at != "2020-01-01T00:00:00Z"
    assert resent_body["webhook"]["sent_at"] == sent_at
    resent_payload = json.loads(resend_request.content)
    assert resent_payload["id"] == original_id
    assert resent_payload["timestamp"] == "2020-01-01T00:00:00Z"
    assert resend_request.headers["X-Tela-Delivery"] == original_id
    parts = dict(
        item.split("=", 1)
        for item in resend_request.headers["X-Tela-Signature"].split(",")
    )
    assert parts["t"] == sent_at
    expected = hmac.new(
        b"outbox-secret",
        f"{sent_at}.".encode() + resend_request.content,
        hashlib.sha256,
    ).hexdigest()
    assert parts["v1"] == expected
    again = dclient.post(f"{BASE}/webhooks/outbox/{outbox_id}/resend")
    assert again.status_code == 409
    assert again.json()["code"] == "webhook_already_delivered"
    assert "outbox-secret" not in json.dumps(resent_body)


def test_replay_webhook_receipt_unconfigured_matches_dispatch_shape(monkeypatch):
    _clear_webhook_env(monkeypatch)
    config_receipt = webhook.replay_webhook_receipt(None, "episode.delivered")
    assert config_receipt == {
        "configured": False,
        "event": "episode.delivered",
        "signed": False,
        "status": "not_configured",
        "delivered": False,
    }


def _insert_outbox_row(client, row_id, episode_id, *, status="failed", payload=None):
    from app.delivery.migrations import ensure_schema

    ensure_schema(client.app.state.db)
    payload = payload or {
        "schema": "tela.webhook.delivery.v1",
        "event": "episode.delivered",
        "id": f"dlv_{row_id}",
        "timestamp": "2020-01-01T00:00:00Z",
        "episode": {"id": episode_id},
    }
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT INTO webhook_outbox(
                   id,episode_id,event,payload_json,status,attempts,last_status_code,
                   last_error,receipt_json,created_at,updated_at,delivered_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row_id,
                episode_id,
                "episode.delivered",
                json.dumps(payload),
                status,
                1,
                500,
                "http_500",
                "{}",
                "2026-12-22T00:00:00Z",
                "2026-12-22T00:00:00Z",
                None,
            ),
        )


def test_webhook_outbox_series_scope_and_resend_auth(dclient, monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200)

    dclient.app.state.webhook_transport = httpx.MockTransport(handler)
    with dclient.app.state.db.write() as db:
        db.execute(
            "INSERT INTO series(id,name,width,height,frame_count,fps,audio_policy) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s2", "Other", 1376, 768, 294, 24, "native"),
        )
        db.execute(
            "INSERT INTO episode(id,series_id,status) VALUES(?,?,?)",
            ("EP02", "s2", "planned"),
        )
    _insert_outbox_row(dclient, "whk_own", EP)
    _insert_outbox_row(dclient, "whk_other", "EP02")

    listed = dclient.get(f"{BASE}/webhooks/outbox").json()
    ids = {item["id"] for item in listed["items"]}
    assert "whk_own" in ids
    assert "whk_other" not in ids
    assert listed["count"] == 1

    denied_list = dclient.get(
        f"{BASE}/webhooks/outbox", params={"episode_id": "EP02"}
    )
    assert denied_list.status_code == 403
    denied_resend = dclient.post(f"{BASE}/webhooks/outbox/whk_other/resend")
    assert denied_resend.status_code == 403
    assert calls == []

    own = dclient.post(f"{BASE}/webhooks/outbox/whk_own/resend")
    assert own.status_code == 200, own.text
    assert own.json()["webhook"]["status"] == "delivered"
    assert len(calls) == 1


def test_webhook_outbox_resend_in_progress_guard(dclient, monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    _insert_outbox_row(dclient, "whk_sending", EP, status="sending")
    response = dclient.post(f"{BASE}/webhooks/outbox/whk_sending/resend")
    assert response.status_code == 409
    assert response.json()["code"] == "webhook_resend_in_progress"


def test_resolve_bridge_webhook_builder_shape():
    payload = webhook.build_resolve_bridge_payload(
        {
            "episode_id": EP,
            "series_id": "s1",
            "format": "fcpxml",
            "version": 1,
            "path": "/data/EP01.fcpxml",
            "sha256": "fcpx",
            "resolve_bridge": {
                "status": "available",
                "ok": True,
                "project": {"name": "tela_proj"},
                "timeline": {"name": "EP01_tl"},
                "receipt_artifact_id": "art_1",
                "receipt_url": "/api/v1/episodes/EP01/artifacts/art_1/content",
                "receipt_path": "/data/receipt.json",
            },
        }
    )
    assert payload["event"] == "resolve_bridge.completed"
    assert payload["id"] == "art_1"
    assert payload["episode"]["id"] == EP
    assert payload["resolve_bridge"]["project"]["name"] == "tela_proj"
    assert payload["export"]["format"] == "fcpxml"
    assert payload["timestamp"].endswith("Z")
