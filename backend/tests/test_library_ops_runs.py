"""Admin-triggered operations execution: C: scan / backup HTTP endpoints.

These endpoints run the existing Windows PowerShell scripts as fixed argv
behind admin scope.  Tests inject ``app.state.ops_runner`` so no PowerShell or
filesystem scan/backup actually runs.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from test_library_support import (
    BASE,
    auth,
    lib,  # noqa: F401 (pytest fixture)
    write,
)


def _result(returncode=0, stdout="", stderr="", *, timed_out=False, duration=0.01):
    return SimpleNamespace(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration=duration,
    )


def _wait_run(lib, run_id, *, timeout=5.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = lib.client.get(
            f"{BASE}/system/ops/runs/{run_id}", headers=auth(lib, "reader")
        )
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] != "running":
            return last
        time.sleep(0.01)
    raise AssertionError(f"ops run did not finish in time: {last}")


def test_ops_run_endpoints_require_admin_and_not_reader(lib):
    for path, body in (
        ("/system/c-scan:run", {"hours": 1}),
        ("/system/disk/scan", {"hours": 1}),
        ("/system/backups:run", {"force": False}),
    ):
        assert lib.client.post(BASE + path, json=body).status_code == 401
        denied = lib.client.post(
            BASE + path, json=body, headers=auth(lib, "reader")
        )
        assert denied.status_code == 403, (path, denied.text)
        assert denied.json()["code"] == "forbidden"
    # Reads stay available to read scope.
    runs = lib.client.get(BASE + "/system/ops/runs", headers=auth(lib, "reader"))
    assert runs.status_code == 200, runs.text
    assert runs.json()["runs"] == []
    assert (
        lib.client.get(BASE + "/system/ops/runs", headers=auth(lib, "writer_only")).status_code
        == 403
    )


def test_c_scan_run_success_receipt_and_query(lib, monkeypatch):
    calls = []

    def fake_runner(argv, *, timeout, data_root):
        calls.append({"argv": list(argv), "timeout": timeout, "data_root": data_root})
        return _result(
            returncode=0,
            stdout="Tela Studio M0：zero-c-scan\nVERDICT: CLEAN — 沒有新檔\n",
        )

    lib.app.state.ops_runner = fake_runner
    response = lib.client.post(
        BASE + "/system/c-scan:run",
        json={"hours": 12, "max_list": 25},
        headers=auth(lib, "admin"),
    )
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert accepted["kind"] == "c_scan"
    assert accepted["status"] in ("running", "completed")
    assert accepted["params"] == {"hours": 12, "max_list": 25, "update_baseline": False}
    run_id = accepted["run_id"]

    done = _wait_run(lib, run_id)
    assert done["status"] == "completed"
    assert done["outcome"] == "clean"
    assert done["returncode"] == 0
    assert done["actor"] == "admin"
    assert done["finished_at"] and done["duration_sec"] is not None
    assert "VERDICT: CLEAN" in done["stdout_tail"]

    call = calls[0]
    argv = call["argv"]
    assert argv[0] in ("powershell.exe", "pwsh") or argv[0]
    for token in ("-NoProfile", "-ExecutionPolicy", "Bypass", "-File"):
        assert token in argv
    assert argv[argv.index("-File") + 1].endswith("zero-c-scan.ps1")
    assert argv[argv.index("-Root") + 1] == str(lib.root.resolve())
    assert argv[argv.index("-Hours") + 1] == "12"
    assert argv[argv.index("-MaxList") + 1] == "25"
    assert "-NoBaselineUpdate" in argv
    assert "-Baseline" not in argv
    assert call["data_root"] == lib.root.resolve()
    assert call["timeout"] == 900.0

    # Receipt is persisted under logs/ops-runs and readable after a restart
    # (simulated by replacing the in-memory registry).
    import json

    receipt = lib.root / "logs" / "ops-runs" / f"{run_id}.json"
    assert receipt.is_file()
    stored = json.loads(receipt.read_text(encoding="utf8"))
    assert stored["run_id"] == run_id and stored["status"] == "completed"
    assert stored["outcome"] == "clean"
    assert stored["receipt_path"] == f"logs/ops-runs/{run_id}.json"

    lib.app.state.ops_run_registry = {"runs": {}, "active": {}, "lock": threading.Lock()}
    reloaded = lib.client.get(
        f"{BASE}/system/ops/runs/{run_id}", headers=auth(lib, "reader")
    )
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["outcome"] == "clean"

    listed = lib.client.get(
        BASE + "/system/ops/runs?kind=c_scan&limit=5", headers=auth(lib, "reader")
    ).json()
    assert listed["count"] == 1 and listed["runs"][0]["run_id"] == run_id


def test_c_scan_run_update_baseline_and_findings(lib, monkeypatch):
    calls = []

    def fake_runner(argv, *, timeout, data_root):
        calls.append(list(argv))
        return _result(returncode=2, stdout="VERDICT: FOUND — 2 個檔案\n")

    lib.app.state.ops_runner = fake_runner
    response = lib.client.post(
        BASE + "/system/disk/scan",
        json={"hours": 24, "update_baseline": True},
        headers=auth(lib, "admin"),
    )
    assert response.status_code == 202, response.text
    done = _wait_run(lib, response.json()["run_id"])
    assert done["status"] == "completed"
    assert done["outcome"] == "findings"
    assert done["returncode"] == 2
    assert "-NoBaselineUpdate" not in calls[0]


def test_c_scan_run_failure_records_error(lib):
    lib.app.state.ops_runner = lambda argv, *, timeout, data_root: _result(
        returncode=1, stdout="", stderr="FAIL: 無法編譯掃描器"
    )
    response = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert response.status_code == 202
    done = _wait_run(lib, response.json()["run_id"])
    assert done["status"] == "failed"
    assert done["outcome"] == "error"
    assert "code 1" in done["error"]
    assert "無法編譯掃描器" in done["stderr_tail"]
    assert (lib.root / "logs" / "ops-runs" / f"{done['run_id']}.json").is_file()


def test_c_scan_run_script_missing_and_timeout(lib, monkeypatch):
    monkeypatch.setenv("TELA_CSCAN_SCRIPT", str(lib.tmp_path / "does-not-exist.ps1"))
    missing = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert missing.status_code == 503, missing.text
    assert missing.json()["code"] == "ops_script_not_found"
    monkeypatch.delenv("TELA_CSCAN_SCRIPT")

    lib.app.state.ops_runner = lambda argv, *, timeout, data_root: _result(
        returncode=None, stdout="partial", timed_out=True
    )
    response = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert response.status_code == 202
    done = _wait_run(lib, response.json()["run_id"])
    assert done["status"] == "timeout"
    assert done["outcome"] == "timeout"
    assert done["timed_out"] is True


def test_backup_run_pass_skip_degraded_and_verify_only(lib, monkeypatch):
    script = lib.tmp_path / "backup-fake.ps1"
    script.write_bytes(b"# fake script\n")
    monkeypatch.setenv("TELA_BACKUP_SCRIPT", str(script))
    calls = []
    results = [
        _result(
            returncode=0,
            stdout=(
                "backup_id=20261222-010101\n"
                "target=D:\\\\<backup-root>\\<tela-root>\\20261222-010101\n"
                f"receipt={lib.root / 'logs' / 'backups' / 'backup-20261222-010101.json'}\n"
                "[backup] RESULT: PASS\n"
            ),
        ),
        _result(returncode=0, stdout="[backup] RESULT: SKIP\n"),
        _result(returncode=1, stdout="[backup] RESULT: DEGRADED\n", stderr="warn"),
    ]

    def fake_runner(argv, *, timeout, data_root):
        calls.append(list(argv))
        return results.pop(0)

    lib.app.state.ops_runner = fake_runner

    first = lib.client.post(
        BASE + "/system/backups:run", headers=auth(lib, "admin")
    )
    assert first.status_code == 202, first.text
    done = _wait_run(lib, first.json()["run_id"])
    assert done["kind"] == "backup" and done["action"] == "backup"
    assert done["status"] == "completed"
    assert done["outcome"] == "completed"
    assert done["backup_receipt"].endswith("backup-20261222-010101.json")
    argv = calls[0]
    assert argv[argv.index("-File") + 1] == str(script.resolve())
    assert argv[argv.index("-Root") + 1] == str(lib.root.resolve())
    assert "-Force" not in argv and "-VerifyOnly" not in argv
    assert "-Hours" not in argv

    second = lib.client.post(
        BASE + "/system/backups:run",
        json={"force": True},
        headers=auth(lib, "admin"),
    )
    done = _wait_run(lib, second.json()["run_id"])
    assert done["status"] == "completed" and done["outcome"] == "skipped"
    assert "-Force" in calls[1]

    third = lib.client.post(
        BASE + "/system/backups:run",
        json={"verify_only": True},
        headers=auth(lib, "admin"),
    )
    done = _wait_run(lib, third.json()["run_id"])
    assert done["action"] == "backup_verify"
    assert done["status"] == "failed" and done["outcome"] == "degraded"
    assert "-VerifyOnly" in calls[2]

    listed = lib.client.get(
        BASE + "/system/ops/runs", params={"kind": "backup"}, headers=auth(lib, "reader")
    ).json()
    assert listed["count"] == 3
    assert {item["outcome"] for item in listed["runs"]} == {
        "completed",
        "skipped",
        "degraded",
    }
    # Ops run receipts (logs/ops-runs/backup-*.json) are not backup manifests.
    backups = lib.client.get(BASE + "/system/backups", headers=auth(lib, "reader")).json()
    assert backups["status"] == "none" and backups["backups"] == []


def test_ops_run_concurrency_conflict_and_body_validation(lib):
    release = threading.Event()
    entered = threading.Event()

    def blocking_runner(argv, *, timeout, data_root):
        entered.set()
        assert release.wait(5)
        return _result(returncode=0, stdout="VERDICT: CLEAN\n")

    lib.app.state.ops_runner = blocking_runner
    first = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert first.status_code == 202
    assert entered.wait(5)
    # The in-flight run has a durable running receipt before the child finishes.
    running_receipt = lib.root / first.json()["receipt_path"]
    assert running_receipt.is_file()
    running_doc = json.loads(running_receipt.read_text(encoding="utf8"))
    assert running_doc["status"] == "running"
    running_get = lib.client.get(
        f"{BASE}/system/ops/runs/{first.json()['run_id']}", headers=auth(lib, "reader")
    )
    assert running_get.status_code == 200
    assert running_get.json()["status"] == "running"
    second = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "ops_run_in_progress"
    assert second.json()["details"]["run_id"] == first.json()["run_id"]

    # A different kind is independent.
    lib.app.state.ops_runner = lambda argv, *, timeout, data_root: _result(
        returncode=0, stdout="[backup] RESULT: PASS\n"
    )
    backup = lib.client.post(
        BASE + "/system/backups:run", headers=auth(lib, "admin")
    )
    assert backup.status_code == 202
    _wait_run(lib, backup.json()["run_id"])

    release.set()
    done = _wait_run(lib, first.json()["run_id"])
    assert done["status"] == "completed" and done["outcome"] == "clean"
    done_doc = json.loads(running_receipt.read_text(encoding="utf8"))
    assert done_doc["status"] == "completed" and done_doc["outcome"] == "clean"

    # Strict request schema: unknown fields / out-of-range values are 422.
    assert (
        lib.client.post(
            BASE + "/system/c-scan:run",
            json={"hours": 1, "paths": ["C:/"]},
            headers=auth(lib, "admin"),
        ).status_code
        == 422
    )
    assert (
        lib.client.post(
            BASE + "/system/c-scan:run",
            json={"hours": 0},
            headers=auth(lib, "admin"),
        ).status_code
        == 422
    )
    assert (
        lib.client.post(
            BASE + "/system/backups:run",
            json={"skip_restore_verify": True},
            headers=auth(lib, "admin"),
        ).status_code
        == 422
    )

    # Unknown / malformed run ids are 404 (never path traversal).
    for bad in ("nope", "bad..name", "c_scan-20990101-000000-abcdef"):
        response = lib.client.get(
            f"{BASE}/system/ops/runs/{bad}", headers=auth(lib, "reader")
        )
        assert response.status_code == 404, (bad, response.text)
        assert response.json()["code"] == "ops_run_not_found"
    traversal = lib.client.get(
        f"{BASE}/system/ops/runs/..%2F..%2Fetc%2Fpasswd", headers=auth(lib, "reader")
    )
    assert traversal.status_code == 404


def test_ops_run_timeout_override_and_output_scrub(lib, monkeypatch):
    monkeypatch.setenv("TELA_BACKUP_TIMEOUT", "30")
    seen = {}

    def fake_runner(argv, *, timeout, data_root):
        seen["timeout"] = timeout
        return _result(
            returncode=0,
            stdout="[backup] RESULT: PASS\napi_key=SUPER-SECRET-VALUE\n" + ("x" * 9000),
        )

    lib.app.state.ops_runner = fake_runner
    response = lib.client.post(
        BASE + "/system/backups:run", headers=auth(lib, "admin")
    )
    assert response.status_code == 202
    done = _wait_run(lib, response.json()["run_id"])
    assert seen["timeout"] == 30.0
    assert len(done["stdout_tail"]) <= 4000
    # Output is only a bounded tail and no secret pattern from the script env
    # leaks via argv (argv contains only fixed flags + validated params).
    assert all("SUPER-SECRET" not in str(token) for token in done["argv"])
    assert "SUPER-SECRET-VALUE" not in str(done["params"])


def test_ops_argv_preserves_cjk_space_paths():
    from app.library import ops as ops_module

    root = Path("/tmp/中文 空格/P 工作台")
    script = root / "app" / "scripts" / "windows" / "zero-c-scan.ps1"
    scan_argv = ops_module._ops_argv(
        "c_scan",
        script,
        root,
        {"hours": 3, "max_list": 7, "update_baseline": False},
    )
    assert scan_argv[scan_argv.index("-File") + 1] == str(script)
    assert scan_argv[scan_argv.index("-Root") + 1] == str(root)
    assert scan_argv[scan_argv.index("-Hours") + 1] == "3"
    assert scan_argv[scan_argv.index("-MaxList") + 1] == "7"
    assert "-NoBaselineUpdate" in scan_argv
    backup_script = root / "app" / "scripts" / "windows" / "backup-tela-workbench.ps1"
    backup_argv = ops_module._ops_argv(
        "backup",
        backup_script,
        root,
        {"force": False, "verify_only": True},
    )
    assert backup_argv[backup_argv.index("-Root") + 1] == str(root)
    assert "-VerifyOnly" in backup_argv and "-Force" not in backup_argv
    # argv is always a list of separate tokens (never a shell-split string).
    assert all(isinstance(token, str) for token in scan_argv + backup_argv)
    # Tokens containing spaces are exactly the intact script/root path args
    # (the path separator differs between POSIX and Windows).
    assert [token for token in scan_argv if " " in token] == [str(script), str(root)]
    assert [token for token in backup_argv if " " in token] == [str(backup_script), str(root)]


def test_ops_script_lookup_ignores_data_root_scripts(lib):
    planted = write(
        lib.root, "scripts/windows/zero-c-scan.ps1", b"# planted by data_root writer\n"
    )
    seen = []

    def fake_runner(argv, *, timeout, data_root):
        seen.append(list(argv))
        return _result(returncode=0, stdout="VERDICT: CLEAN\n")

    lib.app.state.ops_runner = fake_runner
    response = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert response.status_code == 202, response.text
    done = _wait_run(lib, response.json()["run_id"])
    assert Path(done["script"]).resolve() != planted.resolve()
    assert Path(done["script"]).as_posix().endswith("scripts/windows/zero-c-scan.ps1")
    assert not str(Path(done["script"]).resolve()).startswith(str(lib.root.resolve()))
    assert seen


def test_startup_marks_running_receipts_interrupted(tmp_path):
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.main import create_app

    root = tmp_path / "recover"
    run_id = "c-scan-20261222-000000-aaaaaa"
    receipt = root / "logs" / "ops-runs" / f"{run_id}.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "kind": "c_scan",
                "status": "running",
                "outcome": None,
                "started_at": "2026-12-22T00:00:00+00:00",
                "finished_at": None,
                "error": None,
            }
        ),
        encoding="utf8",
    )
    app = create_app(Settings(data_root=root))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        doc = json.loads(receipt.read_text(encoding="utf8"))
    assert doc["run_id"] == run_id
    assert doc["status"] == "failed"
    assert doc["outcome"] == "interrupted"
    assert doc["finished_at"]
    assert "restarted" in doc["error"]

    # Completed receipts are untouched by recovery.
    assert app.state.db is not None
    from app.library import ops as ops_module

    done = root / "logs" / "ops-runs" / "c-scan-20261222-000001-bbbbbb.json"
    done.write_text(
        json.dumps(
            {
                "run_id": done.stem,
                "kind": "c_scan",
                "status": "completed",
                "outcome": "clean",
            }
        ),
        encoding="utf8",
    )
    assert ops_module.recover_interrupted_runs(root) == 0
    assert json.loads(done.read_text(encoding="utf8"))["status"] == "completed"


def test_ops_runs_list_filters_by_kind_before_truncating_and_prunes(lib, monkeypatch):
    from app.library import ops as ops_module

    directory = lib.root / "logs" / "ops-runs"
    directory.mkdir(parents=True, exist_ok=True)
    base_time = time.time() - 5000
    # 120 newer c-scan receipts (c-scan-* sorts after backup-* by name) and 2
    # older backup receipts: backup history must still be returned from disk.
    for index in range(120):
        name = f"c-scan-20261222-{index:06d}-aaaaaa"
        path = directory / f"{name}.json"
        path.write_text(
            json.dumps(
                {
                    "run_id": name,
                    "kind": "c_scan",
                    "status": "completed",
                    "outcome": "clean",
                    "started_at": f"2026-12-22T00:00:{index % 60:02d}+00:00",
                }
            ),
            encoding="utf8",
        )
        os.utime(path, (base_time + 1000 + index, base_time + 1000 + index))
    for index in range(2):
        name = f"backup-20261221-{index:06d}-bbbbbb"
        path = directory / f"{name}.json"
        path.write_text(
            json.dumps(
                {
                    "run_id": name,
                    "kind": "backup",
                    "status": "completed",
                    "outcome": "completed",
                    "started_at": f"2026-12-21T00:00:0{index}+00:00",
                }
            ),
            encoding="utf8",
        )
        os.utime(path, (base_time + index, base_time + index))

    lib.app.state.ops_run_registry = {"runs": {}, "active": {}, "lock": threading.Lock()}
    backups = lib.client.get(
        BASE + "/system/ops/runs",
        params={"kind": "backup", "limit": 10},
        headers=auth(lib, "reader"),
    ).json()
    assert {item["run_id"] for item in backups["runs"]} == {
        "backup-20261221-000000-bbbbbb",
        "backup-20261221-000001-bbbbbb",
    }
    scans = lib.client.get(
        BASE + "/system/ops/runs",
        params={"kind": "c_scan", "limit": 5},
        headers=auth(lib, "reader"),
    ).json()
    assert scans["count"] == 5
    assert all(item["kind"] == "c_scan" for item in scans["runs"])
    assert scans["runs"][0]["run_id"] == "c-scan-20261222-000119-aaaaaa"

    # Pruning keeps the newest N per kind only (default cap reads the constant).
    monkeypatch.setattr(ops_module, "MAX_OPS_RECEIPTS_PER_KIND", 50)
    assert ops_module._prune_run_receipts(lib.root, "c_scan") == 70
    remaining = sorted(p.name for p in directory.iterdir())
    assert len([name for name in remaining if name.startswith("c-scan-")]) == 50
    assert len([name for name in remaining if name.startswith("backup-")]) == 2
    monkeypatch.setattr(ops_module, "MAX_OPS_RECEIPTS_PER_KIND", 1)
    assert ops_module._prune_run_receipts(lib.root, "c_scan") == 49
    assert len([p for p in directory.iterdir() if p.name.startswith("c-scan-")]) == 1
    assert len([p for p in directory.iterdir() if p.name.startswith("backup-")]) == 2
