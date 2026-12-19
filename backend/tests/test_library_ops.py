"""Read-only Operations endpoints: disk, C: scan baseline, backups, GPU leases."""

from __future__ import annotations

import json
import time

from test_library_support import (
    BASE,
    auth,
    lib,  # noqa: F401 (pytest fixture)
    write,
)


def test_system_disk_usage_and_scopes(lib):
    response = lib.client.get(BASE + "/system/disk", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["path"] == str(lib.root.resolve())
    assert body["drive"]
    assert body["total_bytes"] > 0
    assert body["free_bytes"] >= 0
    assert body["used_bytes"] >= 0
    assert 0.0 <= body["percent_used"] <= 100.0
    assert body["read_only"] is True
    assert body["low_space"] is False
    assert body["checked_at"]

    lib.app.state.disk_min_free_bytes = body["total_bytes"] + 1
    try:
        low = lib.client.get(BASE + "/system/disk", headers=auth(lib, "reader")).json()
        assert low["low_space"] is True
        assert low["min_free_bytes"] == body["total_bytes"] + 1
    finally:
        del lib.app.state.disk_min_free_bytes

    assert lib.client.get(BASE + "/system/disk").status_code == 401
    assert (
        lib.client.get(BASE + "/system/disk", headers=auth(lib, "writer_only")).status_code
        == 403
    )


def test_system_c_scan_unknown_available_invalid_and_summaries(lib):
    root = lib.root
    empty = lib.client.get(BASE + "/system/c-scan", headers=auth(lib, "reader"))
    assert empty.status_code == 200
    body = empty.json()
    assert body["status"] == "unknown"
    assert body["source"] is None
    assert body["allowlist"] == []
    assert body["latest"] is None
    assert body["baseline"] is None
    assert body["scan_executed"] is False
    assert body["m0_final"] == {
        "present": False,
        "path": "logs/m0-final",
        "count": 0,
        "files": [],
    }

    baseline = {
        "allowlist": ["C:/pagefile.sys", "C:/Windows/Temp"],
        "scanned_at": "2026-12-19T01:02:03Z",
        "status": "pass",
        "findings": [],
    }
    write(
        root,
        "logs/zero-c-scan-baseline.json",
        json.dumps({"allowlist": ["old"], "scanned_at": "2026-12-18T00:00:00Z"}).encode(),
    )
    write(root, "config/zero-c-scan-baseline.json", json.dumps(baseline).encode())
    write(root, "logs/m0-final/summary.json", b'{"ok": true}')
    write(root, "logs/m0-final/run.log", b"SECRET-LOG-LINE-MUST-NOT-LEAK")
    write(root, "logs/m0-final/nested/ignored.txt", b"nested")

    available = lib.client.get(BASE + "/system/c-scan", headers=auth(lib, "reader"))
    assert available.status_code == 200
    body = available.json()
    assert body["status"] == "available"
    # config baseline wins over the logs fallback
    assert body["source"] == "config/zero-c-scan-baseline.json"
    assert body["allowlist"] == ["C:/pagefile.sys", "C:/Windows/Temp"]
    assert body["latest"] == {
        "scanned_at": "2026-12-19T01:02:03Z",
        "status": "pass",
        "findings_count": 0,
    }
    assert body["baseline"]["allowlist"] == body["allowlist"]
    assert body["scan_executed"] is False
    m0 = body["m0_final"]
    assert m0["present"] is True
    assert m0["count"] == 2
    assert sorted(item["name"] for item in m0["files"]) == ["run.log", "summary.json"]
    assert all("size_bytes" in item and "modified_at" in item for item in m0["files"])
    assert all(item["path"].startswith("logs/m0-final/") for item in m0["files"])
    text = json.dumps(body)
    assert "SECRET-LOG-LINE-MUST-NOT-LEAK" not in text

    # Invalid JSON keeps the endpoint read-only and reports the problem.
    write(root, "config/zero-c-scan-baseline.json", b"{not-json")
    invalid = lib.client.get(BASE + "/system/c-scan", headers=auth(lib, "reader")).json()
    assert invalid["status"] == "invalid"
    assert invalid["error"] == "invalid_json"
    assert invalid["source"] == "config/zero-c-scan-baseline.json"
    assert invalid["allowlist"] == []
    assert invalid["latest"] is None
    assert invalid["baseline"] is None

    # Oversized baselines are rejected without parsing the full document.
    write(
        root,
        "config/zero-c-scan-baseline.json",
        json.dumps({"allowlist": ["x" * 600_000]}).encode(),
    )
    too_big = lib.client.get(BASE + "/system/c-scan", headers=auth(lib, "reader")).json()
    assert too_big["status"] == "invalid"
    assert too_big["error"] == "baseline_too_large"

    # Fallback to logs/zero-c-scan-baseline.json works when config is absent.
    (root / "config" / "zero-c-scan-baseline.json").unlink()
    fallback = lib.client.get(BASE + "/system/c-scan", headers=auth(lib, "reader")).json()
    assert fallback["status"] == "available"
    assert fallback["source"] == "logs/zero-c-scan-baseline.json"
    assert fallback["allowlist"] == ["old"]

    assert lib.client.get(BASE + "/system/c-scan").status_code == 401
    assert (
        lib.client.get(
            BASE + "/system/c-scan", headers=auth(lib, "writer_only")
        ).status_code
        == 403
    )


def test_system_backups_empty_and_manifest_summary(lib):
    root = lib.root
    empty = lib.client.get(BASE + "/system/backups", headers=auth(lib, "reader"))
    assert empty.status_code == 200
    assert empty.json()["status"] == "none"
    assert empty.json()["backups"] == []
    assert empty.json()["count"] == 0

    manifest = {
        "backup_id": "b-2026-12-19",
        "created_at": "2026-12-19T02:00:00Z",
        "status": "completed",
        "db_sha256": "b" * 64,
        "target": "D:/TelaBackup",
    }
    write(
        root,
        "logs/backups/backup-2026-12-19.json",
        json.dumps(manifest).encode(),
    )
    write(root, "logs/backups/backup-broken.json", b"{broken")
    write(root, "logs/backups/notes.txt", b"not a manifest")
    write(root, "logs/other.json", b'{"not": "a backup"}')

    response = lib.client.get(BASE + "/system/backups", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "available"
    assert body["count"] == 2
    by_name = {item["name"]: item for item in body["backups"]}
    assert set(by_name) == {"backup-2026-12-19.json", "backup-broken.json"}
    good = by_name["backup-2026-12-19.json"]
    assert good["path"] == "logs/backups/backup-2026-12-19.json"
    assert good["size_bytes"] > 0
    assert good["modified_at"]
    assert good["manifest"]["backup_id"] == "b-2026-12-19"
    assert good["manifest"]["status"] == "completed"
    assert by_name["backup-broken.json"]["manifest"] is None

    assert lib.client.get(BASE + "/system/backups").status_code == 401
    assert (
        lib.client.get(
            BASE + "/system/backups", headers=auth(lib, "writer_only")
        ).status_code
        == 403
    )


def test_gpu_leases_empty_rows_filters_and_no_tokens(lib):
    empty = lib.client.get(BASE + "/gpu/leases", headers=auth(lib, "reader"))
    assert empty.status_code == 200
    assert empty.json()["leases"] == []
    assert empty.json()["counts"] == {
        "active": 0,
        "expired": 0,
        "released": 0,
        "other": 0,
    }
    assert empty.json()["active_count"] == 0

    now = time.time()
    secret_token = "gpu-super-secret-lease-token-123"
    with lib.app.state.db.write() as db:
        rows = [
            ("gl_render", "render", "shot1", 12000, "shared", 1, "active", "tok-render", now + 600, now),
            ("gl_train", "training", "job1", 80000, "exclusive", 0, "active", secret_token, now + 600, now),
            ("gl_done", "render", "shot2", 12000, "shared", 1, "released", "tok-done", now - 10, now - 100),
            ("gl_stale", "ollama", "chat", 20000, "shared", 0, "active", "tok-stale", now - 5, now - 1000),
        ]
        for row in rows:
            db.execute(
                "INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,state,"
                "lease_token,lease_expires_at,heartbeat_at,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                row,
            )

    response = lib.client.get(BASE + "/gpu/leases", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    body = response.json()
    text = json.dumps(body)
    assert secret_token not in text
    assert "tok-render" not in text and "tok-done" not in text
    assert body["total"] == 4
    assert body["count"] == 4
    assert body["counts"] == {"active": 2, "expired": 1, "released": 1, "other": 0}
    assert body["active_count"] == 2
    by_id = {item["id"]: item for item in body["leases"]}
    assert by_id["gl_train"]["mode"] == "exclusive"
    assert by_id["gl_train"]["preemptible"] is False
    assert by_id["gl_train"]["lease_token_present"] is True
    assert by_id["gl_render"]["preemptible"] is True
    assert by_id["gl_stale"]["expired"] is True
    assert by_id["gl_train"]["expired"] is False

    active = lib.client.get(
        BASE + "/gpu/leases",
        params={"active": "true"},
        headers=auth(lib, "reader"),
    ).json()
    assert {item["id"] for item in active["leases"]} == {"gl_render", "gl_train"}
    inactive = lib.client.get(
        BASE + "/gpu/leases",
        params={"active": "false"},
        headers=auth(lib, "reader"),
    ).json()
    assert {item["id"] for item in inactive["leases"]} == {"gl_done", "gl_stale"}
    training = lib.client.get(
        BASE + "/gpu/leases",
        params={"job_type": "training"},
        headers=auth(lib, "reader"),
    ).json()
    assert [item["id"] for item in training["leases"]] == ["gl_train"]
    released = lib.client.get(
        BASE + "/gpu/leases",
        params={"state": "released"},
        headers=auth(lib, "reader"),
    ).json()
    assert [item["id"] for item in released["leases"]] == ["gl_done"]
    limited = lib.client.get(
        BASE + "/gpu/leases", params={"limit": 1}, headers=auth(lib, "reader")
    ).json()
    assert len(limited["leases"]) == 1 and limited["count"] == 1

    assert lib.client.get(BASE + "/gpu/leases").status_code == 401
    assert (
        lib.client.get(
            BASE + "/gpu/leases", headers=auth(lib, "writer_only")
        ).status_code
        == 403
    )
    assert (
        lib.client.get(
            BASE + "/gpu/leases", params={"limit": 0}, headers=auth(lib, "reader")
        ).status_code
        == 422
    )
