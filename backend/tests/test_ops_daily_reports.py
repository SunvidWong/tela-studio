"""Daily operations report: lazy summary, persistence, webhook push and CLI."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_library_support import BASE, auth, lib, write  # noqa: F401

from app.delivery.migrations import ensure_schema as ensure_delivery_schema
from app.library import reports
from app.reviews.migrations import ensure_schema as ensure_reviews_schema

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


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _sql_ts() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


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


def _seed_day(
    lib,
    day: str | None = None,
    *,
    job_error: str = "gpu timeout",
    render_error: str = "engine exploded",
    review_reason: str = "color drift",
):
    stamp = _sql_ts()
    ensure_delivery_schema(lib.app.state.db)
    ensure_reviews_schema(lib.app.state.db)
    with lib.app.state.db.write() as db:
        # gen_render table is created by GenerationRuntime.init() in lifespan.
        db.execute(
            """INSERT INTO gen_render(id,shot_id,series_id,type,version,status,error,
                   created_at,updated_at,finished_at)
               VALUES('r_ok','ep1-01','s1','video',1,'succeeded',NULL,?,?,?)""",
            (stamp, stamp, stamp),
        )
        db.execute(
            """INSERT INTO gen_render(id,shot_id,series_id,type,version,status,error,
                   created_at,updated_at,finished_at)
               VALUES('r_fail','ep1-02','s1','video',1,'failed',?,?,?,?)""",
            (render_error, stamp, stamp, stamp),
        )
        db.execute(
            """INSERT INTO job(id,series_id,type,target,priority,status,error,
                   created_at,finished_at)
               VALUES('j_ok','s1','render','EP01',0,'succeeded',NULL,?,?)""",
            (stamp, stamp),
        )
        db.execute(
            """INSERT INTO job(id,series_id,type,target,priority,status,error,
                   created_at,finished_at)
               VALUES('j_fail','s1','render','EP01',0,'failed',?,?,?)""",
            (job_error, stamp, stamp),
        )
        db.execute(
            """INSERT INTO job(id,series_id,type,target,priority,status,error,
                   created_at)
               VALUES('j_queued','s1','render','EP02',0,'queued',NULL,?)""",
            (stamp,),
        )
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,
                   gate,verdict,reason,tags,evidence_json,reviewer,confidence,
                   created_at,status,mode,updated_at)
               VALUES('rv_fail','render','r_ok',1,'Q2','fail',?,'[]','{}',
                   'alice',0.9,?,'decided','manual',?)""",
            (review_reason, stamp, stamp),
        )
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,
                   gate,verdict,reason,tags,evidence_json,reviewer,confidence,
                   created_at,status,mode,updated_at)
               VALUES('rv_pending','render','r_fail',1,'Q3',NULL,NULL,'[]','{}',
                   NULL,NULL,?,'pending','manual',?)""",
            (stamp, stamp),
        )
        db.execute(
            """INSERT INTO delivery_receipt(id,episode_id,cut_id,cut_version,
                   version,manifest_path,audit_report_path,response_json,
                   created_by,created_at)
               VALUES('dlv_1','ep1','cut_1',1,1,'m.json','a.json','{}','alice',?)""",
            (stamp,),
        )
        now = datetime.now(UTC).timestamp()
        db.execute(
            """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,
                   state,lease_token,lease_expires_at,heartbeat_at,created_at)
               VALUES('gl_seed','render','EP01',14336,'shared',1,'active',
                   'tok-secret-never-returned',?,?,?)""",
            (now + 600, now, stamp),
        )
    write(lib.root, "logs/backups/backup-20261222-000000.json", b'{"status":"completed"}')


@pytest.fixture(autouse=True)
def _isolate_report_env(monkeypatch):
    _clear_webhook_env(monkeypatch)
    monkeypatch.setenv("TELA_GPU_METRICS", "off")


def test_get_daily_report_lazy_summary_does_not_persist(lib):
    _seed_day(lib)
    day = _today()
    response = lib.client.get(
        BASE + "/system/reports/daily", params={"day": day}, headers=auth(lib, "reader")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == reports.REPORT_SCHEMA
    assert body["day"] == day
    assert body["stored"] is False and body["cached"] is False
    assert body["revision"] == 0 and body["webhook"] is None
    assert body["renders"]["total"] == 2
    assert body["renders"]["succeeded_today"] == 1
    assert body["renders"]["failed_today"] == 1
    assert body["renders"]["by_status"] == {"failed": 1, "succeeded": 1}
    assert body["jobs"]["total"] == 3
    assert body["jobs"]["failed_today"] == 1
    assert body["jobs"]["succeeded_today"] == 1
    assert body["jobs"]["backlog"] == 1
    assert body["qa"]["total"] == 2
    assert body["qa"]["failed_today"] == 1
    assert body["qa"]["pending_current"] == 1
    assert body["qa"]["by_gate"] == {"Q2": 1, "Q3": 1}
    assert body["deliveries"]["total"] == 1
    assert body["deliveries"]["episodes"] == 1
    assert body["deliveries"]["items"][0]["id"] == "dlv_1"
    assert body["failures"]["by_kind"] == {"jobs": 1, "renders": 1, "reviews": 1}
    assert body["failures"]["total"] == 3
    assert {item["kind"] for item in body["failures"]["items"]} == {"job", "render", "review"}
    assert body["disk"]["available"] is True
    assert body["gpu"]["status"] == "unknown"
    assert body["gpu"]["reason"] == "disabled"
    assert body["backups"]["count"] >= 1
    assert body["backups"]["latest"]["name"] == "backup-20261222-000000.json"
    assert body["gpu_leases"]["active_count"] == 1
    assert "tok-secret-never-returned" not in response.text
    with lib.app.state.db.connect() as db:
        count = db.execute("SELECT COUNT(*) AS c FROM ops_daily_report").fetchone()["c"]
    assert count == 0

    refreshed = lib.client.get(
        BASE + "/system/reports/daily",
        params={"day": day, "refresh": "true"},
        headers=auth(lib, "reader"),
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["trigger"] == "refresh"
    assert refreshed.json()["stored"] is False

    invalid = lib.client.get(
        BASE + "/system/reports/daily",
        params={"day": "2026-99-99"},
        headers=auth(lib, "reader"),
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_day"
    assert (
        lib.client.get(BASE + "/system/reports/daily").status_code == 401
    )
    assert (
        lib.client.get(
            BASE + "/system/reports/daily",
            headers=auth(lib, "writer_only"),
        ).status_code
        == 403
    )


def test_post_daily_report_persists_and_requires_admin(lib):
    _seed_day(lib)
    day = _today()
    assert (
        lib.client.post(BASE + "/system/reports:daily", json={"day": day}).status_code
        == 401
    )
    for role in ("reader", "writer_only"):
        denied = lib.client.post(
            BASE + "/system/reports:daily",
            json={"day": day, "push": False},
            headers=auth(lib, role),
        )
        assert denied.status_code == 403, (role, denied.text)
    bad = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "bogus": 1},
        headers=auth(lib, "admin"),
    )
    assert bad.status_code == 422
    bad_day = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": "2026-13-40", "push": False},
        headers=auth(lib, "admin"),
    )
    assert bad_day.status_code == 422

    created = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "push": False},
        headers=auth(lib, "admin"),
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["stored"] is True and body["cached"] is False
    assert body["revision"] == 1
    assert body["trigger"] == "api"
    assert body["generated_by"] == "admin"
    assert body["webhook"] is None
    assert body["renders"]["total"] == 2
    assert "tok-secret-never-returned" not in created.text

    stored = lib.client.get(
        BASE + "/system/reports/daily", params={"day": day}, headers=auth(lib, "reader")
    )
    assert stored.status_code == 200
    cached = stored.json()
    assert cached["stored"] is True and cached["cached"] is True
    assert cached["revision"] == 1
    assert cached["renders"]["failed_today"] == 1

    again = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "push": False},
        headers=auth(lib, "admin"),
    )
    assert again.status_code == 200
    assert again.json()["revision"] == 2
    refreshed = lib.client.get(
        BASE + "/system/reports/daily",
        params={"day": day, "refresh": "true"},
        headers=auth(lib, "reader"),
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["stored"] is False
    assert refreshed.json()["trigger"] == "refresh"

    no_hooks = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "push": True},
        headers=auth(lib, "admin"),
    )
    assert no_hooks.status_code == 200
    webhook = no_hooks.json()["webhook"]
    assert webhook["delivered"] is False
    assert webhook["legacy"]["status"] == "not_configured"
    assert webhook["managed"]["attempted"] == 0
    stored_webhook = lib.client.get(
        BASE + "/system/reports/daily", params={"day": day}, headers=auth(lib, "reader")
    ).json()["webhook"]
    assert stored_webhook["payload_id"] == webhook["payload_id"]


def test_post_daily_report_pushes_via_managed_and_legacy_subscriptions(lib, monkeypatch):
    _seed_day(lib)
    day = _today()
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9998/legacy")
    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "report.daily")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", "legacy-report-secret")
    monkeypatch.setenv("TELA_WEBHOOK_BACKOFF_SEC", "0")
    created = lib.client.post(
        BASE + "/webhooks",
        json={
            "name": "report-hook",
            "url": "http://127.0.0.1:9999/report",
            "events": ["report.daily"],
        },
        headers=auth(lib, "admin"),
    )
    assert created.status_code == 201, created.text
    subscription = created.json()
    received: list[httpx.Request] = []

    def handler(request: httpx.Request):
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    lib.app.state.webhook_transport = httpx.MockTransport(handler)
    pushed = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "push": True},
        headers=auth(lib, "admin"),
    )
    assert pushed.status_code == 200, pushed.text
    body = pushed.json()
    assert body["webhook"]["delivered"] is True
    assert body["webhook"]["legacy"]["status"] == "delivered"
    assert body["webhook"]["managed"]["attempted"] == 1
    assert body["webhook"]["managed"]["delivered"] == 1
    receipt = body["webhook"]["managed"]["subscriptions"][0]
    assert receipt["subscription_id"] == subscription["id"]
    assert receipt["signed"] is True
    assert subscription["secret"] not in pushed.text
    assert len(received) == 2
    by_path = {request.url.path: request for request in received}
    assert set(by_path) == {"/legacy", "/report"}
    assert _verify_signature("legacy-report-secret", by_path["/legacy"])
    assert _verify_signature(subscription["secret"], by_path["/report"])
    assert by_path["/report"].headers["X-Tela-Subscription"] == subscription["id"]
    payload = json.loads(by_path["/report"].content)
    assert payload["schema"] == reports.PAYLOAD_SCHEMA
    assert payload["event"] == "report.daily"
    assert payload["day"] == day
    assert payload["id"] == body["id"]
    report = payload["report"]
    for key in (
        "renders",
        "jobs",
        "qa",
        "deliveries",
        "failures",
        "disk",
        "gpu",
        "backups",
    ):
        assert key in report
    assert report["deliveries"]["total"] == 1
    assert subscription["secret"] not in by_path["/report"].content.decode("utf8")
    stored = lib.client.get(
        BASE + "/system/reports/daily", params={"day": day}, headers=auth(lib, "reader")
    ).json()
    assert stored["webhook"]["payload_id"] == body["webhook"]["payload_id"]
    history = lib.client.get(
        f"{BASE}/webhooks/{subscription['id']}/deliveries", headers=auth(lib, "admin")
    ).json()
    assert history["count"] == 1
    assert history["items"][0]["event"] == "report.daily"
    assert history["items"][0]["trigger"] == "daily_report"
    assert history["items"][0]["status"] == "delivered"
    assert subscription["secret"] not in json.dumps(history)


def test_daily_report_cli_generates_and_persists(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TELA_GPU_METRICS", "off")
    root = tmp_path / "cli-data"
    day = _today()
    rc = reports.main(["--data-root", str(root), "--day", day])
    assert rc == 0
    body = json.loads(capsys.readouterr().out)
    assert body["day"] == day
    assert body["trigger"] == "cli"
    assert body["generated_by"] == "cli"
    assert body["stored"] is True
    assert body["revision"] == 1
    assert body["webhook"] is None
    assert {
        "renders",
        "jobs",
        "qa",
        "deliveries",
        "failures",
        "disk",
        "gpu",
        "backups",
    } <= set(body)
    assert (root / "studio.db").is_file()

    # A second CLI run updates the same day's report (revision bumps), and
    # --push without any configured subscription stays non-fatal.
    rc = reports.main(["--data-root", str(root), "--day", day, "--push"])
    assert rc == 0
    second = json.loads(capsys.readouterr().out)
    assert second["revision"] == 2
    assert second["webhook"]["delivered"] is False
    assert second["webhook"]["legacy"]["status"] == "not_configured"
    assert second["webhook"]["managed"]["attempted"] == 0


def test_daily_report_push_payload_redacts_failures_and_paths(lib, monkeypatch):
    job_error = (
        "boom at C:\\Users\\acct\\private\\run.exe api_key=supersecret123 "
        "token=abcdef123456"
    )
    render_error = (
        "failed /tmp/private/render/out.mp4 Authorization: Bearer abcdefghijkl"
    )
    review_reason = "drift at /home/acct/review.json"
    _seed_day(
        lib,
        job_error=job_error,
        render_error=render_error,
        review_reason=review_reason,
    )
    day = _today()
    created = lib.client.post(
        BASE + "/webhooks",
        json={
            "name": "report-redact",
            "url": "http://127.0.0.1:9999/report",
            "events": ["report.daily"],
        },
        headers=auth(lib, "admin"),
    )
    assert created.status_code == 201, created.text
    received: list[httpx.Request] = []

    def handler(request: httpx.Request):
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    lib.app.state.webhook_transport = httpx.MockTransport(handler)
    pushed = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": day, "push": True},
        headers=auth(lib, "admin"),
    )
    assert pushed.status_code == 200, pushed.text
    assert len(received) == 1
    payload = json.loads(received[0].content)
    assert payload["redaction"]["applied"] is True
    report = payload["report"]
    text = received[0].content.decode("utf8")
    for secret in (
        r"C:\Users\acct",
        "/tmp/private/render",
        "/home/acct/review.json",
        "supersecret123",
        "abcdef123456",
        "abcdefghijkl",
        str(lib.root),
    ):
        assert secret not in text, secret
    errors = {item["id"]: item["error"] for item in report["failures"]["items"]}
    assert errors["j_fail"] == "boom at <path> api_key=[REDACTED] token=[REDACTED]"
    assert "<path>" in errors["r_fail"] and "Bearer [REDACTED]" in errors["r_fail"]
    assert errors["rv_fail"] == "drift at <path>"
    assert report["failures"]["details_redacted"] is True
    assert report["backups"]["latest"]["path"] == "backup-20261222-000000.json"
    assert report["disk"]["path"] == lib.root.name
    assert "drive" not in report["disk"]

    # The locally stored report (admin-only) keeps the diagnostic details.
    stored = lib.client.get(
        BASE + "/system/reports/daily", params={"day": day}, headers=auth(lib, "reader")
    ).json()
    stored_errors = {
        item["id"]: item["error"] for item in stored["failures"]["items"]
    }
    assert stored_errors["j_fail"] == job_error
    assert stored_errors["r_fail"] == render_error
    assert stored_errors["rv_fail"] == review_reason


def test_past_day_report_marks_snapshot_and_preserves_existing_snapshot(lib):
    _seed_day(lib)
    past_day = (datetime.now(UTC) - timedelta(days=2)).strftime("%Y-%m-%d")
    first = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": past_day, "push": False},
        headers=auth(lib, "admin"),
    )
    assert first.status_code == 200, first.text
    doc = first.json()
    assert doc["snapshot"]["is_current_day"] is False
    assert doc["snapshot"]["captured_at"]
    for key in ("disk", "gpu", "gpu_leases", "backups"):
        assert doc[key]["snapshot_at"] == doc["snapshot"]["captured_at"]
        assert doc[key]["snapshot_is_current_day"] is False
    assert doc["jobs"]["backlog_snapshot_at"] == doc["snapshot"]["captured_at"]
    assert doc["jobs"]["backlog_snapshot_is_current_day"] is False
    assert doc["qa"]["pending_current_snapshot_at"] == doc["snapshot"]["captured_at"]
    assert doc["qa"]["pending_current_snapshot_is_current_day"] is False
    assert "preserved" not in doc["snapshot"]

    sentinel = "2026-01-01T01:02:03Z"
    with lib.app.state.db.write() as db:
        row = db.execute(
            "SELECT summary_json FROM ops_daily_report WHERE day=?", (past_day,)
        ).fetchone()
        stored = json.loads(row["summary_json"])
        stored["disk"]["free_bytes"] = 123456
        stored["disk"]["snapshot_at"] = sentinel
        stored["backups"]["count"] = 77
        stored["backups"]["snapshot_at"] = sentinel
        stored["jobs"]["backlog"] = 9
        stored["jobs"]["backlog_snapshot_at"] = sentinel
        stored["qa"]["pending_current"] = 8
        stored["qa"]["pending_current_snapshot_at"] = sentinel
        stored["snapshot"]["captured_at"] = sentinel
        db.execute(
            "UPDATE ops_daily_report SET summary_json=? WHERE day=?",
            (json.dumps(stored, ensure_ascii=False), past_day),
        )

    second = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": past_day, "push": False},
        headers=auth(lib, "admin"),
    )
    assert second.status_code == 200, second.text
    rebuilt = second.json()
    assert rebuilt["revision"] == 2
    assert rebuilt["disk"]["free_bytes"] == 123456
    assert rebuilt["disk"]["snapshot_at"] == sentinel
    assert rebuilt["backups"]["count"] == 77
    assert rebuilt["jobs"]["backlog"] == 9
    assert rebuilt["qa"]["pending_current"] == 8
    assert rebuilt["snapshot"]["captured_at"] == sentinel
    assert rebuilt["snapshot"]["preserved"] is True
    assert rebuilt["snapshot"]["preserved_from_generated_at"] == doc["generated_at"]
    assert {"disk", "gpu", "gpu_leases", "backups"} <= set(
        rebuilt["snapshot"]["preserved_fields"]
    )

    today = lib.client.post(
        BASE + "/system/reports:daily",
        json={"day": _today(), "push": False},
        headers=auth(lib, "admin"),
    )
    assert today.status_code == 200, today.text
    today_doc = today.json()
    assert today_doc["snapshot"]["is_current_day"] is True
    assert today_doc["disk"]["snapshot_is_current_day"] is True
    assert not today_doc["snapshot"].get("preserved")
