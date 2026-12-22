"""OpenAPI summary + aggregate system status endpoints."""

from __future__ import annotations

import json

from test_library_support import (
    BASE,
    add_token,
    auth,
    lib,  # noqa: F401 (pytest fixture)
)

from app.library import ops


def _job_row(
    db,
    job_id,
    *,
    series_id="s1",
    job_type="render",
    target="shot_1",
    status="succeeded",
    error=None,
    created_at="2026-12-22T00:00:00+00:00",
):
    db.execute(
        "INSERT INTO job(id,series_id,type,target,priority,status,retry_count,error,"
        "created_at,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            job_id,
            series_id,
            job_type,
            target,
            0,
            status,
            0,
            error,
            created_at,
            created_at,
            created_at,
        ),
    )


# ------------------------------------------------------------------ OpenAPI


def test_openapi_summary_pure_function_counts_groups_and_digest():
    schema = {
        "openapi": "3.1.0",
        "info": {"title": "Demo", "version": "1.2.3"},
        "paths": {
            "/api/v1/alpha/{item_id}": {
                "get": {"tags": ["alpha"], "responses": {}},
                "post": {"tags": ["alpha"], "deprecated": True, "responses": {}},
            },
            "/api/v1/beta": {"get": {"responses": {}}},
            "/health": {"get": {"tags": ["meta"], "responses": {}}},
            "/api/v1/alpha/{item_id}/child": {"delete": {"responses": {}}},
        },
        "components": {
            "schemas": {"A": {}, "B": {}},
            "securitySchemes": {"HTTPBearer": {"type": "http"}},
        },
    }
    summary = ops.openapi_summary(schema)
    assert summary["title"] == "Demo"
    assert summary["version"] == "1.2.3"
    assert summary["openapi"] == "3.1.0"
    assert summary["path_count"] == 4
    assert summary["operation_count"] == 5
    assert summary["method_path_count"] == 5
    assert summary["deprecated_operations"] == 1
    assert summary["schema_count"] == 2
    assert summary["security_schemes"] == ["HTTPBearer"]
    groups = {item["group"]: item for item in summary["groups"]}
    assert groups["alpha"]["paths"] == 2
    assert groups["alpha"]["operations"] == 3
    assert groups["alpha"]["methods"] == {"GET": 1, "POST": 1, "DELETE": 1}
    assert groups["beta"]["operations"] == 1
    assert groups["health"]["operations"] == 1
    assert summary["tags"] == [
        {"tag": "alpha", "operations": 2},
        {"tag": "meta", "operations": 1},
    ]
    assert isinstance(summary["schema_sha256"], str)
    assert len(summary["schema_sha256"]) == 64
    # Digest is stable for equal content and changes with the schema.
    assert ops.openapi_summary(json.loads(json.dumps(schema)))["schema_sha256"] == summary[
        "schema_sha256"
    ]
    changed = json.loads(json.dumps(schema))
    changed["paths"]["/api/v1/beta"]["post"] = {"responses": {}}
    assert ops.openapi_summary(changed)["schema_sha256"] != summary["schema_sha256"]
    # Tolerates an empty/invalid document without raising.
    empty = ops.openapi_summary({})
    assert empty["path_count"] == 0 and empty["operation_count"] == 0


def test_openapi_summary_endpoint_matches_real_app_and_scopes(lib):
    assert lib.client.get(BASE + "/system/openapi-summary").status_code == 401
    denied = lib.client.get(
        BASE + "/system/openapi-summary", headers=auth(lib, "writer_only")
    )
    assert denied.status_code == 403
    response = lib.client.get(
        BASE + "/system/openapi-summary", headers=auth(lib, "reader")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    schema = lib.app.openapi()
    operation_count = sum(
        1
        for item in schema["paths"].values()
        for method in item
        if method in ("get", "post", "put", "patch", "delete", "options", "head")
    )
    assert body["title"] == "Tela Studio"
    assert body["openapi"] == "3.1.0"
    assert body["path_count"] == len(schema["paths"])
    assert body["operation_count"] == operation_count
    assert body["method_path_count"] == operation_count
    assert body["schema_count"] == len(schema["components"]["schemas"])
    assert "HTTPBearer" in body["security_schemes"]
    groups = {item["group"]: item for item in body["groups"]}
    assert groups["system"]["operations"] >= 10
    assert groups["system"]["paths"] >= 10
    # The summary route itself is already part of the counted document.
    assert groups["system"]["methods"].get("GET", 0) >= 1
    assert "/api/v1/system/openapi-summary" in schema["paths"]
    # The data root path must never leak through the summary.
    assert str(lib.root) not in response.text
    # Admin can read too.
    assert (
        lib.client.get(
            BASE + "/system/openapi-summary", headers=auth(lib, "admin")
        ).status_code
        == 200
    )


# ------------------------------------------------------------ system status


def test_system_status_aggregates_sections_and_recent_activity(lib, monkeypatch):
    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    with lib.app.state.db.write() as db:
        _job_row(db, "job_r_done", status="succeeded", created_at="2026-12-22T01:00:00+00:00")
        _job_row(
            db,
            "job_r_fail",
            status="failed",
            error="engine exploded",
            created_at="2026-12-22T02:00:00+00:00",
        )
        _job_row(db, "job_train", job_type="training", status="running")
        _job_row(db, "job_s2", series_id="s2", status="cancelled", created_at="2026-12-22T03:00:00+00:00")

    assert lib.client.get(BASE + "/system/status").status_code == 401
    assert (
        lib.client.post(BASE + "/system/status", headers=auth(lib, "reader")).status_code
        == 405
    )
    assert (
        lib.client.get(BASE + "/system/status", headers=auth(lib, "writer_only")).status_code
        == 403
    )
    response = lib.client.get(BASE + "/system/status", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["read_only"] is True
    assert body["service"] == {"status": "ok"}
    assert body["disk"]["path"] == str(lib.root.resolve())
    assert body["gpu"]["status"] == "unknown"  # no nvidia-smi on the test host
    assert "processes" in body["gpu"]
    assert body["gpu_history"]["status"] == "empty"
    assert body["c_scan"]["status"] == "unknown"
    assert body["c_scan"]["scan_executed"] is False
    assert body["c_scan_history"]["status"] == "empty"
    assert body["backups"]["status"] == "none"
    jobs = body["jobs"]
    assert jobs["total"] == 4
    assert jobs["by_status"] == {"succeeded": 1, "failed": 1, "running": 1, "cancelled": 1}
    assert jobs["active"] == 1
    assert [item["id"] for item in jobs["recent_renders"]] == [
        "job_s2",
        "job_r_fail",
        "job_r_done",
    ]
    assert jobs["recent_renders"][1]["error"] == "engine exploded"
    assert [item["id"] for item in jobs["recent_failures"]] == ["job_s2", "job_r_fail"]

    # recent_limit caps both slices (and 0 disables them).
    limited = lib.client.get(
        BASE + "/system/status",
        params={"recent_limit": 1},
        headers=auth(lib, "reader"),
    ).json()
    assert [item["id"] for item in limited["jobs"]["recent_renders"]] == ["job_s2"]
    assert [item["id"] for item in limited["jobs"]["recent_failures"]] == ["job_s2"]
    none = lib.client.get(
        BASE + "/system/status",
        params={"recent_limit": 0},
        headers=auth(lib, "reader"),
    ).json()
    assert none["jobs"]["recent_renders"] == [] and none["jobs"]["recent_failures"] == []
    assert (
        lib.client.get(
            BASE + "/system/status",
            params={"recent_limit": 51},
            headers=auth(lib, "reader"),
        ).status_code
        == 422
    )

    # A series-scoped token only sees its own jobs.
    add_token(lib, "s1reader", ["read"], series=["s1"])
    scoped = lib.client.get(
        BASE + "/system/status", headers=auth(lib, "s1reader")
    ).json()
    assert scoped["jobs"]["total"] == 3
    assert [item["id"] for item in scoped["jobs"]["recent_renders"]] == [
        "job_r_fail",
        "job_r_done",
    ]
    assert all(item["series_id"] == "s1" for item in scoped["jobs"]["recent_renders"])
    assert all(item["id"] != "job_s2" for item in scoped["jobs"]["recent_failures"])


def test_system_status_does_not_hold_db_while_collecting_gpu(lib, monkeypatch):
    """P2-5 regression: GPU/scan snapshot is collected before the DB is opened."""

    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    events: list[str] = []
    in_snapshot = {"value": False}
    original_status = ops.system_status
    original_jobs = ops.system_jobs_summary
    db = lib.app.state.db
    original_connect = db.connect

    def status_spy(*args, **kwargs):
        in_snapshot["value"] = True
        events.append("snapshot_start")
        result = original_status(*args, **kwargs)
        events.append("snapshot_end")
        in_snapshot["value"] = False
        return result

    def jobs_spy(*args, **kwargs):
        events.append("jobs")
        return original_jobs(*args, **kwargs)

    def connect_spy():
        if in_snapshot["value"]:
            events.append("db_inside_snapshot")
        return original_connect()

    monkeypatch.setattr(ops, "system_status", status_spy)
    monkeypatch.setattr(ops, "system_jobs_summary", jobs_spy)
    monkeypatch.setattr(db, "connect", connect_spy)
    response = lib.client.get(BASE + "/system/status", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    assert "db_inside_snapshot" not in events
    assert events.index("snapshot_start") < events.index("snapshot_end") < events.index("jobs")
    body = response.json()
    assert body["jobs"]["total"] == 0
    assert body["status"] == "ok"
