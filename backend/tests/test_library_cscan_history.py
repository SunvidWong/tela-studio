"""C: zero-write scan history storage, diff, alerts and query endpoint."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from test_library_support import (
    BASE,
    auth,
    events_of,
    lib,  # noqa: F401 (pytest fixture)
)

from app.library import ops

SCAN_STDOUT = """Tela Studio M0：zero-c-scan（C: 零寫入守衛掃描）
  Now      : 2026-12-22 09:00:00
  Since    : 2026-12-22 00:00:00  (最近 24 小時)
  Mode     : NO-BASELINE-UPDATE
  Exclude  : OS 檔案 pagefile.sys

Scan: 160620 dirs, 824486 files, 0 errors, elapsed=75.3s

--- 掃描視窗內檔案（前 100 筆，依時間新到舊）---
  2026-12-22 08:10:00          1234  C:\\Data\\example\\foo.txt
  2026-12-22 08:11:00           567  C:\\Data\\example\\My Files\\bar.txt
  ...（其餘 3 筆未顯示；可用 -MaxList 調整）

VERDICT: FOUND — 5 個檔案在掃描視窗內有寫入（非 OS 例外）
baseline 已更新: D:\\TelaStudio\\config\\zero-c-scan-baseline.json
"""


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


def _found_stdout(paths):
    lines = [
        "Tela Studio M0：zero-c-scan",
        "Scan: 10 dirs, 100 files, 0 errors, elapsed=1.5s",
        "--- 掃描視窗內檔案（前 100 筆，依時間新到舊）---",
    ]
    for index, path in enumerate(paths):
        lines.append(f"  2026-12-22 08:1{index}:00           10  {path}")
    lines.append(f"VERDICT: FOUND — {len(paths)} 個檔案在掃描視窗內有寫入（非 OS 例外）")
    return "\n".join(lines) + "\n"


def _run_scan(lib, result):
    lib.app.state.ops_runner = lambda argv, *, timeout, data_root: result
    response = lib.client.post(
        BASE + "/system/c-scan:run", headers=auth(lib, "admin")
    )
    assert response.status_code == 202, response.text
    return _wait_run(lib, response.json()["run_id"])


# ---------------------------------------------------------------- parsing


def test_parse_c_scan_output_full_document():
    parsed = ops.parse_c_scan_output(SCAN_STDOUT)
    assert parsed["verdict"] == "found"
    assert "5 個檔案" in parsed["verdict_line"]
    assert parsed["findings_count"] == 5
    assert parsed["dirs_scanned"] == 160620
    assert parsed["files_scanned"] == 824486
    assert parsed["errors"] == 0
    assert parsed["elapsed_sec"] == 75.3
    assert parsed["mode"] == "NO-BASELINE-UPDATE"
    assert parsed["since"].startswith("2026-12-22 00:00:00")
    assert parsed["scanned_at"] == "2026-12-22 09:00:00"
    assert parsed["baseline_updated"] is True
    assert parsed["findings_truncated"] is True
    assert parsed["findings"] == [
        {
            "modified_at": "2026-12-22 08:10:00",
            "size_bytes": 1234,
            "path": r"C:\Data\example\foo.txt",
        },
        {
            "modified_at": "2026-12-22 08:11:00",
            "size_bytes": 567,
            "path": r"C:\Data\example\My Files\bar.txt",
        },
    ]


def test_parse_c_scan_output_clean_baseline_and_garbage():
    clean = ops.parse_c_scan_output(
        "Tela Studio M0：zero-c-scan\nVERDICT: CLEAN — 掃描視窗內沒有未排除的 C: 新／修改檔案\n"
    )
    assert clean["verdict"] == "clean"
    assert clean["findings_count"] == 0
    assert clean["findings"] == []
    assert clean["dirs_scanned"] is None
    assert clean["mode"] is None

    baseline = ops.parse_c_scan_output(
        "  Mode     : BASELINE（掃描後記錄 baseline）\n"
        "VERDICT: BASELINE_RECORDED — 最近 24 小時內有 3 個檔案（可能是既有工具活動）\n"
    )
    assert baseline["verdict"] == "baseline_recorded"
    assert baseline["findings_count"] == 3
    assert baseline["mode"].startswith("BASELINE")

    empty = ops.parse_c_scan_output("")
    assert empty["verdict"] is None and empty["findings_count"] is None
    garbage = ops.parse_c_scan_output("VERDICT: FOUND — no count here\n")
    assert garbage["verdict"] == "found" and garbage["findings_count"] is None


# ------------------------------------------------------------ history flows


def test_c_scan_history_alerts_diff_events_and_receipt(lib, monkeypatch):
    monkeypatch.setenv("TELA_CSCAN_ALERT_ON_NEW_FINDINGS", "on")
    first = _run_scan(lib, _result(returncode=2, stdout=_found_stdout(["C:\\a\\one.txt", "C:\\a\\two.txt"])))
    assert first["status"] == "completed" and first["outcome"] == "findings"
    assert first["c_scan"]["verdict"] == "found"
    assert first["c_scan"]["findings_count"] == 2
    assert first["c_scan_history"]["recorded"] is True
    assert first["c_scan_history"]["alert"] is True
    assert first["c_scan_history"]["alerts"] == ["findings_threshold_exceeded"]

    # Receipt persisted on disk carries the same summary.
    receipt = json.loads(
        (lib.root / "logs" / "ops-runs" / f"{first['run_id']}.json").read_text(
            encoding="utf8"
        )
    )
    assert receipt["c_scan"]["findings_count"] == 2
    assert receipt["c_scan_history"]["history_id"] == first["run_id"]
    assert receipt["c_scan_history"]["recorded"] is True

    history = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    )
    assert history.status_code == 200, history.text
    body = history.json()
    assert body["status"] == "available"
    assert body["count"] == 1 and body["total"] == 1 and body["alert_entries"] == 1
    assert body["thresholds"] == {
        "findings_threshold": 0,
        "alert_on_new_findings": True,
    }
    entry = body["entries"][0]
    assert entry["run_id"] == first["run_id"]
    assert entry["verdict"] == "found"
    assert entry["findings_count"] == 2
    assert entry["findings_included"] is False
    assert "findings" not in entry
    assert entry["alert"] is True
    assert [alert["code"] for alert in entry["alerts"]] == ["findings_threshold_exceeded"]
    assert entry["alerts"][0]["severity"] == "warning"
    assert entry["alerts"][0]["details"] == {"findings_count": 2, "threshold": 0}
    diff = entry["diff"]
    assert diff["first_scan"] is True and diff["baseline"] is True
    assert diff["new_findings"] == [] and diff["resolved_findings"] == []
    assert diff["paths_omitted"] is True
    assert diff["findings_delta"] is None
    assert body["paths_included"] is False
    assert body["latest"]["run_id"] == first["run_id"]
    assert body["latest_diff"]["first_scan"] is True
    assert [alert["code"] for alert in body["latest_alerts"]] == [
        "findings_threshold_exceeded"
    ]

    # Findings details are opt-in.
    with_findings = lib.client.get(
        BASE + "/system/c-scan/history",
        params={"include_findings": "true"},
        headers=auth(lib, "reader"),
    ).json()
    stored_findings = with_findings["entries"][0]["findings"]
    assert [item["path"] for item in stored_findings] == [
        "C:\\a\\one.txt",
        "C:\\a\\two.txt",
    ]
    assert with_findings["entries"][0]["findings_included"] is True

    # An alert event was emitted for SSE / audit consumers.
    alerts_events = events_of(lib, "ops.c_scan.alert")
    assert len(alerts_events) == 1
    payload = alerts_events[0]["payload"]
    assert payload["run_id"] == first["run_id"]
    assert payload["findings_count"] == 2
    assert payload["alerts"][0]["code"] == "findings_threshold_exceeded"
    assert "C:\\a\\one.txt" not in json.dumps(payload)

    # Second scan: one retained, one resolved, two new -> diff + new_findings alert.
    second = _run_scan(
        lib,
        _result(
            returncode=2,
            stdout=_found_stdout(
                ["C:\\a\\one.txt", "C:\\a\\three.txt", "C:\\a\\four.txt"]
            ),
        ),
    )
    assert second["c_scan"]["findings_count"] == 3
    assert second["c_scan_history"]["alerts"] == [
        "findings_threshold_exceeded",
        "new_findings",
    ]
    entries = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    assert [item["run_id"] for item in entries["entries"]] == [
        second["run_id"],
        first["run_id"],
    ]
    diff = entries["latest_diff"]
    assert diff["first_scan"] is False and diff["baseline"] is False
    assert diff["complete"] is True
    assert diff["findings_delta"] == 1
    assert diff["new_findings"] == [] and diff["resolved_findings"] == []
    assert diff["paths_omitted"] is True
    assert diff["new_findings_count"] == 2
    assert diff["resolved_findings_count"] == 1
    assert diff["retained_findings_count"] == 1
    assert diff["previous_run_id"] == first["run_id"]
    assert diff["previous_findings_count"] == 2
    assert diff["current_findings_count"] == 3
    new_alert = entries["latest_alerts"][1]
    assert new_alert["code"] == "new_findings"
    assert new_alert["details"]["count"] == 2
    assert "sample" not in new_alert["details"]
    assert new_alert["details"]["sample_omitted"] is True
    # Without include_findings, no finding path leaks anywhere in the payload.
    assert "C:\\a\\" not in json.dumps(entries)
    # include_findings=true exposes the stored paths and diff path lists.
    with_paths = lib.client.get(
        BASE + "/system/c-scan/history",
        params={"include_findings": "true"},
        headers=auth(lib, "reader"),
    ).json()
    assert with_paths["paths_included"] is True
    diff_paths = with_paths["latest_diff"]
    assert diff_paths["new_findings"] == ["C:\\a\\four.txt", "C:\\a\\three.txt"]
    assert diff_paths["resolved_findings"] == ["C:\\a\\two.txt"]
    assert diff_paths["paths_omitted"] is False
    assert with_paths["latest_alerts"][1]["details"]["sample"] == [
        "C:\\a\\four.txt",
        "C:\\a\\three.txt",
    ]
    assert len(events_of(lib, "ops.c_scan.alert")) == 2


def test_c_scan_alerts_threshold_toggle_and_alerts_only_filter(lib, monkeypatch):
    _run_scan(lib, _result(returncode=2, stdout=_found_stdout(["C:\\a\\one.txt"])))
    # Same findings again, high threshold and new-findings alerts disabled: quiet.
    monkeypatch.setenv("TELA_CSCAN_ALERT_THRESHOLD", "5")
    monkeypatch.setenv("TELA_CSCAN_ALERT_ON_NEW_FINDINGS", "off")
    quiet = _run_scan(
        lib, _result(returncode=2, stdout=_found_stdout(["C:\\a\\one.txt"]))
    )
    assert quiet["c_scan_history"]["alert"] is False
    assert quiet["c_scan_history"]["alerts"] == []
    body = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    assert body["thresholds"] == {
        "findings_threshold": 5,
        "alert_on_new_findings": False,
    }
    assert body["total"] == 2 and body["alert_entries"] == 1
    entry = body["entries"][0]
    assert entry["alert"] is False and entry["alerts"] == []
    # Diff is still computed even when alerts are off.
    assert entry["diff"]["findings_delta"] == 0
    assert entry["diff"]["new_findings_count"] == 0

    filtered = lib.client.get(
        BASE + "/system/c-scan/history",
        params={"alerts_only": "true"},
        headers=auth(lib, "reader"),
    ).json()
    assert filtered["alerts_only"] is True
    assert filtered["count"] == 1
    assert filtered["entries"][0]["run_id"] != quiet["run_id"]
    assert filtered["latest"]["alert"] is True


def test_c_scan_failed_and_timeout_record_alerts(lib):
    failed = _run_scan(lib, _result(returncode=1, stdout="", stderr="FAIL: 無法編譯掃描器"))
    assert failed["status"] == "failed"
    assert failed["c_scan_history"]["alerts"] == ["scan_failed"]
    entries = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    assert entries["entries"][0]["status"] == "failed"
    assert entries["latest_alerts"][0]["code"] == "scan_failed"
    assert entries["latest_alerts"][0]["severity"] == "error"
    assert entries["latest_alerts"][0]["details"]["returncode"] == 1

    timed_out = _run_scan(
        lib, _result(returncode=None, stdout="partial", timed_out=True)
    )
    assert timed_out["status"] == "timeout"
    assert timed_out["c_scan_history"]["alerts"] == ["scan_timeout"]
    entries = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    assert entries["entries"][0]["timed_out"] is True
    assert entries["latest_alerts"][0]["code"] == "scan_timeout"
    assert entries["latest_alerts"][0]["severity"] == "error"
    assert len(events_of(lib, "ops.c_scan.alert")) == 2


def test_c_scan_history_preview_limits_and_scope(lib):
    first = _run_scan(lib, _result(returncode=0, stdout="VERDICT: CLEAN — 沒有新檔\n"))
    assert first["outcome"] == "clean"
    assert first["c_scan"]["verdict"] == "clean"
    assert first["c_scan"]["findings_count"] == 0
    assert first["c_scan_history"]["alert"] is False
    second = _run_scan(lib, _result(returncode=2, stdout=_found_stdout(["C:\\a\\one.txt"])))
    assert second["status"] == "completed"
    # Clean scan with no findings produces no alert and no event.
    assert events_of(lib, "ops.c_scan.alert") and len(events_of(lib, "ops.c_scan.alert")) == 1
    body = lib.client.get(
        BASE + "/system/c-scan/history",
        params={"limit": 1},
        headers=auth(lib, "reader"),
    ).json()
    assert body["count"] == 1 and body["total"] == 2
    assert body["entries"][0]["run_id"] == second["run_id"]

    assert lib.client.get(BASE + "/system/c-scan/history").status_code == 401
    assert (
        lib.client.get(
            BASE + "/system/c-scan/history", headers=auth(lib, "writer_only")
        ).status_code
        == 403
    )
    for bad in ({"limit": 0}, {"limit": 101}):
        assert (
            lib.client.get(
                BASE + "/system/c-scan/history",
                params=bad,
                headers=auth(lib, "reader"),
            ).status_code
            == 422
        )
    # Admin may read too.
    assert (
        lib.client.get(
            BASE + "/system/c-scan/history", headers=auth(lib, "admin")
        ).status_code
        == 200
    )
    # The aggregate system status embeds the latest history summary.
    status = lib.client.get(
        BASE + "/system/status", headers=auth(lib, "reader")
    ).json()
    assert status["c_scan_history"]["status"] == "available"
    assert status["c_scan_history"]["latest"]["run_id"] == second["run_id"]
    assert status["c_scan_history"]["latest_diff"]["paths_omitted"] is True
    assert "C:\\a\\" not in json.dumps(status)


def test_c_scan_history_retention_and_byte_cap(tmp_path, monkeypatch):
    root = tmp_path / "cscan-history"
    root.mkdir()
    path = root / "logs" / "c-scan-history.jsonl"
    path.parent.mkdir(parents=True)
    existing = [
        {
            "id": f"old-{index:03d}",
            "run_id": f"old-{index:03d}",
            "kind": "c_scan",
            "status": "completed",
            "findings_count": 0,
            "findings": [],
        }
        for index in range(250)
    ]
    path.write_text(
        "".join(json.dumps(item) + "\n" for item in existing), encoding="utf8"
    )
    run = {
        "run_id": "c-scan-20261222-000000-newest",
        "kind": "c_scan",
        "status": "completed",
        "outcome": "clean",
        "started_at": "2026-12-22T00:00:00+00:00",
        "finished_at": "2026-12-22T00:00:01+00:00",
        "duration_sec": 1.0,
        "params": {},
    }
    entry = ops.record_c_scan_result(root, run, "VERDICT: CLEAN — 沒有新檔\n")
    assert entry["run_id"] == run["run_id"]
    lines = [line for line in path.read_text(encoding="utf8").splitlines() if line.strip()]
    assert len(lines) == ops.MAX_CSCAN_HISTORY_ENTRIES == 200
    kept = [json.loads(line) for line in lines]
    assert kept[-1]["run_id"] == run["run_id"]
    assert kept[0]["run_id"] == "old-051"

    # Byte cap drops the oldest entries even when the entry count is small.
    monkeypatch.setattr(ops, "MAX_CSCAN_HISTORY_BYTES", 1200)
    for index in range(4):
        ops.record_c_scan_result(
            root,
            {**run, "run_id": f"big-{index}"},
            "VERDICT: FOUND — 1 個檔案\n" + ("  2026-12-22 08:00:00 10 C:\\a\\x.txt\n" * 1),
        )
    lines = [line for line in path.read_text(encoding="utf8").splitlines() if line.strip()]
    assert 1 <= len(lines) < 20
    kept = [json.loads(line) for line in lines]
    assert kept[-1]["run_id"] == "big-3"
    assert path.stat().st_size <= 1200 + 2000  # only the newest oversized entries may exceed
    # Query still works against a pruned file.
    body = ops.c_scan_history(root, limit=5)
    assert body["status"] == "available"
    assert body["entries"][0]["run_id"] == "big-3"


def test_parse_c_scan_output_prefers_machine_result_json():
    stdout = (
        "Tela Studio M0：zero-c-scan\n"
        "  Since    : 2026-12-21 00:00:00  (上次 baseline)\n"
        "  Mode     : MONITOR（自上次 baseline）\n"
        "Scan: 1 dirs, 2 files, 0 errors, elapsed=0.1s\n"
        "--- 掃描視窗內檔案（前 100 筆，依時間新到舊）---\n"
        "  2026-12-22 08:00:00           10  C:\\a\\x.txt\n"
        'RESULT_JSON: {"verdict":"FOUND","recent":7,"dirs_scanned":123,'
        '"files_scanned":456,"errors":1,"elapsed_sec":2.5,"baseline_updated":true,'
        '"mode":"MONITOR","since":"2026-12-21 00:00:00",'
        '"scanned_at":"2026-12-22 00:00:00","max_list":50,"truncated":true}\n'
        "VERDICT: FOUND — 1 個檔案\n"
    )
    parsed = ops.parse_c_scan_output(stdout)
    assert parsed["verdict"] == "found"
    # RESULT_JSON wins over the human-readable fragment.
    assert parsed["findings_count"] == 7
    assert parsed["dirs_scanned"] == 123
    assert parsed["files_scanned"] == 456
    assert parsed["errors"] == 1
    assert parsed["elapsed_sec"] == 2.5
    assert parsed["baseline_updated"] is True
    assert parsed["mode"] == "MONITOR"
    assert parsed["since"] == "2026-12-21 00:00:00"
    assert parsed["scanned_at"] == "2026-12-22 00:00:00"
    assert [item["path"] for item in parsed["findings"]] == ["C:\\a\\x.txt"]

    # An invalid RESULT_JSON line is ignored and text parsing is used.
    fallback = ops.parse_c_scan_output(
        "RESULT_JSON: {not json}\nVERDICT: FOUND — 3 個檔案\n"
    )
    assert fallback["verdict"] == "found"
    assert fallback["findings_count"] == 3


def test_c_scan_info_only_errors_do_not_emit_event(lib):
    stdout = (
        "Scan: 5 dirs, 10 files, 2 errors, elapsed=1.0s\n"
        "VERDICT: CLEAN — 沒有新檔\n"
    )
    done = _run_scan(lib, _result(returncode=0, stdout=stdout))
    assert done["outcome"] == "clean"
    assert done["c_scan_history"]["alert"] is False
    assert done["c_scan_history"]["alerts"] == ["scan_errors"]
    body = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    entry = body["entries"][0]
    assert entry["alert"] is False
    assert [alert["code"] for alert in entry["alerts"]] == ["scan_errors"]
    assert entry["alerts"][0]["severity"] == "info"
    assert body["alert_entries"] == 0
    # info-only alerts must not emit ops.c_scan.alert events.
    assert events_of(lib, "ops.c_scan.alert") == []
    filtered = lib.client.get(
        BASE + "/system/c-scan/history",
        params={"alerts_only": "true"},
        headers=auth(lib, "reader"),
    ).json()
    assert filtered["count"] == 0 and filtered["entries"] == []


def test_c_scan_missing_finding_count_warns_and_emits_event(lib):
    done = _run_scan(lib, _result(returncode=2, stdout="VERDICT: FOUND — gibberish\n"))
    assert done["c_scan"]["verdict"] == "found"
    assert done["c_scan"]["findings_count"] is None
    assert done["c_scan_history"]["alert"] is True
    assert done["c_scan_history"]["alerts"] == ["findings_count_missing"]
    body = lib.client.get(
        BASE + "/system/c-scan/history", headers=auth(lib, "reader")
    ).json()
    entry = body["entries"][0]
    assert entry["alert"] is True
    assert [alert["code"] for alert in entry["alerts"]] == [
        "findings_count_missing"
    ]
    assert entry["alerts"][0]["severity"] == "warning"
    events = events_of(lib, "ops.c_scan.alert")
    assert len(events) == 1
    assert events[0]["payload"]["alerts"][0]["code"] == "findings_count_missing"
