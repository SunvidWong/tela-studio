"""Tests for the ``tela-studio`` CLI.

Two layers:

- Deterministic unit tests with an injected stub client (output formatting,
  argument mapping, error/exit codes, parser/env behavior).
- A real-app smoke test that starts the FastAPI app on an ephemeral
  127.0.0.1 port (never 8765/17860) and runs the CLI over real HTTP
  (``urllib`` transport, ``python -m tela_studio`` subprocess and in-process
  ``cli.main`` invocations).
"""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from tela_studio import ApiError, Page, WaitTimeoutError, cli

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
SDK_DIR = REPO_ROOT / "sdk"


class StubClient:
    base_url = "http://stub.test/api/v1"
    has_token = True

    def __init__(self, **results):
        self.results = results
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        result = self.results.get(name, {})

        def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if isinstance(result, Exception):
                raise result
            if callable(result):
                return result(*args, **kwargs)
            return result

        return method


def run_cli(argv, client=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, client=client, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def run_json(argv, client=None):
    code, out, err = run_cli(argv, client=client)
    return code, (json.loads(out) if out.strip() else None), err


# ---------------------------------------------------------------- parser/help


def test_parser_global_options_work_before_and_after_subcommand():
    parser = cli.build_parser()
    before = parser.parse_args(["--json", "--base-url", "http://x:1", "episodes", "list", "s1"])
    assert before.command == "episodes"
    assert before.action == "list"
    assert before.json is True
    assert before.base_url == "http://x:1"
    assert before.series_id == "s1"

    after = parser.parse_args(["episodes", "list", "s1", "--json", "--timeout", "2.5"])
    assert after.json is True
    assert after.timeout == 2.5

    wait = parser.parse_args(
        ["render", "wait", "job_1", "--wait-timeout", "4", "--poll-interval", "0.1"]
    )
    assert wait.command == "render"
    assert wait.action == "wait"
    assert wait.wait_timeout == 4.0
    assert wait.poll_interval == 0.1
    assert getattr(wait, "timeout", None) is None

    render_submit = parser.parse_args(
        ["render", "submit", "--prompt", "a dog", "--type", "first_frame", "--frames", "24"]
    )
    assert render_submit.prompt_option == "a dog"
    assert render_submit.render_type == "first_frame"
    assert render_submit.frames == 24

    deliver = parser.parse_args(
        ["deliver", "EP1", "--mode", "strict", "--template", "1080p", "--no-burn-in"]
    )
    assert deliver.command == "deliver"
    assert deliver.mode == "strict"
    assert deliver.template == "1080p"
    assert deliver.no_burn_in is True

    resolve = parser.parse_args(
        ["resolve-export", "EP1", "--format", "edl", "--force", "--out", "x.edl"]
    )
    assert resolve.export_format == "edl"
    assert resolve.force is True
    assert resolve.out == "x.edl"


def test_help_and_version(capsys):
    parser = cli.build_parser()
    help_text = parser.format_help()
    for token in (
        "status",
        "series",
        "episodes",
        "render",
        "qa",
        "deliver",
        "resolve-export",
        "gpu",
        "ops",
        "webhooks",
        "assets",
    ):
        assert token in help_text
    assert "TELA_STUDIO_URL" in help_text
    assert "TELA_STUDIO_TOKEN" in help_text
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--help"])
    assert excinfo.value.code == 0
    assert "usage: tela-studio" in capsys.readouterr().out
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--version"])
    assert excinfo.value.code == 0
    assert "tela-studio 0.1.0" in capsys.readouterr().out


def test_build_client_reads_env_and_applies_overrides(monkeypatch):
    monkeypatch.setenv("TELA_STUDIO_URL", "http://env.test:9000")
    monkeypatch.setenv("TELA_STUDIO_TOKEN", "env-token")
    monkeypatch.setenv("TELA_STUDIO_TIMEOUT", "3")
    monkeypatch.setenv("TELA_STUDIO_RETRIES", "4")
    parser = cli.build_parser()
    args = parser.parse_args(["status"])
    client = cli._build_client(args)
    assert client.base_url == "http://env.test:9000/api/v1"
    assert client.has_token is True
    assert client.timeout == 3.0
    assert client.retries == 4
    assert "env-token" not in repr(client)

    args = parser.parse_args(
        ["--base-url", "http://cli.test:8000/api/v1", "--token", "cli-token", "status"]
    )
    client = cli._build_client(args)
    assert client.base_url == "http://cli.test:8000/api/v1"
    assert client.has_token is True


# ------------------------------------------------------------- unit: commands


def test_status_human_and_json_output():
    data = {
        "health": {"status": "ok"},
        "host": {"system": "Linux", "machine": "x86_64", "python": "3.12.0"},
    }
    stub = StubClient(status=data)
    code, out, err = run_cli(["status"], client=stub)
    assert code == 0 and err == ""
    assert "health: ok" in out
    assert "host: Linux x86_64 (python 3.12.0)" in out
    assert "base_url: http://stub.test/api/v1" in out

    code, parsed, err = run_json(["status", "--json"], client=stub)
    assert code == 0 and err == ""
    assert parsed == data


def test_series_and_episodes_commands_map_fields():
    stub = StubClient(
        list_series=[{"id": "s1", "name": "One", "width": 1376, "height": 768, "aspect": "16:9", "version": 1}],
        create_series={"id": "s1", "name": "One"},
        get_series={"id": "s1", "name": "One"},
        list_episodes=[{"id": "e1", "title": "Ep 1", "status": "planned", "current_script_version": 0}],
        create_episode={"id": "e1", "series_id": "s1"},
        get_episode={"id": "e1", "series_id": "s1", "title": "Ep 1", "status": "planned", "current_script_version": 1, "shots": [{"id": "e1-01", "mode": "I2VA", "status": "planned"}]},
    )
    code, out, _ = run_cli(["series", "list"], client=stub)
    assert code == 0 and "s1\tOne\t1376\t768\t16:9\t1" in out
    code, parsed, _ = run_json(["series", "show", "s1", "--json"], client=stub)
    assert code == 0 and parsed["id"] == "s1"

    code, _, err = run_cli(
        [
            "series",
            "create",
            "One",
            "--id",
            "s1",
            "--width",
            "1376",
            "--height",
            "768",
            "--aspect",
            "16:9",
            "--fps",
            "24",
            "--segment-count",
            "2",
            "--character",
            "ollie",
            "--character",
            "pinch",
            "--audio-policy",
            "native",
            "--idempotency-key",
            "k-s",
        ],
        client=stub,
    )
    assert code == 0 and err == ""
    name, args, kwargs = stub.calls[-1]
    assert name == "create_series"
    assert args == ("One",)
    assert kwargs["idempotency_key"] == "k-s"
    assert kwargs["id"] == "s1"
    assert kwargs["width"] == 1376 and kwargs["height"] == 768
    assert kwargs["aspect"] == "16:9"
    assert kwargs["fps"] == 24.0
    assert kwargs["segment_count"] == 2
    assert kwargs["characters"] == ["ollie", "pinch"]
    assert kwargs["audio_policy"] == "native"
    assert "sampling_preset" not in kwargs

    code, out, _ = run_cli(["episodes", "list", "s1"], client=stub)
    assert code == 0 and "e1\tEp 1\tplanned\t0" in out
    code, out, _ = run_cli(["episodes", "show", "e1"], client=stub)
    assert "shot e1-01 mode=I2VA" in out
    code, parsed, _ = run_json(
        [
            "episodes",
            "create",
            "s1",
            "--id",
            "e1",
            "--number",
            "1",
            "--title",
            "Ep 1",
            "--target",
            "Hello",
            "--target",
            "Bye",
            "--segment-count",
            "2",
            "--priority",
            "5",
            "--idempotency-key",
            "k-e",
            "--json",
        ],
        client=stub,
    )
    assert code == 0 and parsed["id"] == "e1"
    name, args, kwargs = stub.calls[-1]
    assert name == "create_episode" and args == ("s1",)
    assert kwargs == {
        "idempotency_key": "k-e",
        "id": "e1",
        "number": 1,
        "title": "Ep 1",
        "target_sentences": ["Hello", "Bye"],
        "segment_count": 2,
        "priority": 5,
    }


def test_render_submit_wait_cancel_and_show_commands():
    submitted = {"job_id": "job_1", "render_id": "r_1", "status": "queued"}
    final = {"id": "job_1", "status": "succeeded"}
    stub = StubClient(
        submit_render=submitted,
        wait_for_job=final,
        cancel_job={"id": "job_1", "status": "cancelled", "cancel_requested": False},
        get_render={"id": "r_1", "status": "succeeded", "job_id": "job_1", "stale": False},
    )
    code, out, _ = run_cli(
        [
            "render",
            "submit",
            "--prompt",
            "a dog",
            "--type",
            "video",
            "--engine",
            "mock",
            "--frames",
            "24",
            "--fps",
            "24",
            "--seed",
            "7",
            "--priority",
            "2",
            "--idempotency-key",
            "k-r",
        ],
        client=stub,
    )
    assert code == 0 and "job job_1 status=queued render=r_1" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "submit_render" and args == ("a dog",)
    assert kwargs == {
        "type": "video",
        "idempotency_key": "k-r",
        "engine": "mock",
        "frames": 24,
        "fps": 24.0,
        "seed": 7,
        "priority": 2,
    }

    code, parsed, _ = run_json(
        [
            "render",
            "submit",
            "a cat",
            "--wait",
            "--wait-timeout",
            "5",
            "--poll-interval",
            "0.2",
            "--json",
        ],
        client=stub,
    )
    assert code == 0 and parsed == {"submit": submitted, "job": final}
    name, args, kwargs = stub.calls[-1]
    assert name == "wait_for_job"
    assert args == ("job_1",)
    assert kwargs == {"timeout": 5.0, "poll_interval": 0.2}

    code, out, err = run_cli(["render", "submit"], client=stub)
    assert code == 1 and "error [invalid_input]" in err

    code, out, _ = run_cli(
        ["render", "cancel", "job_1", "--expected-version", "3"], client=stub
    )
    assert code == 0 and "status=cancelled" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "cancel_job" and kwargs == {"expected_version": 3}

    code, out, _ = run_cli(["render", "show", "r_1"], client=stub)
    assert code == 0 and "r_1\tstatus=succeeded\tjob=job_1\tstale=False" in out

    timeout_stub = StubClient(
        wait_for_job=WaitTimeoutError("job_1", last_status="running", timeout=2.0)
    )
    code, out, err = run_cli(["render", "wait", "job_1"], client=timeout_stub)
    assert code == 1 and out == ""
    assert "error [wait_timeout]" in err
    assert "job_1" in err
    code, parsed, err = run_json(["render", "wait", "job_1", "--json"], client=timeout_stub)
    assert code == 1 and parsed is None
    error = json.loads(err)["error"]
    assert error["code"] == "wait_timeout"
    assert error["details"]["last_status"] == "running"


def test_qa_deliver_resolve_export_commands(tmp_path):
    report = {
        "episode_id": "e1",
        "episode_status": "planned",
        "total_reviews": 2,
        "pending_review_ids": ["rv1"],
        "gates": {"Q3": {"total": 1}},
    }
    queue = [{"id": "rv1", "subject_type": "cut", "subject_id": "c1", "gate": "Q3", "status": "pending", "verdict": None}]
    stub = StubClient(review_queue=queue, get_audit_report=report)
    code, out, _ = run_cli(["qa", "report", "e1"], client=stub)
    assert code == 0
    assert "episode e1 status=planned reviews=2" in out
    assert "pending: rv1" in out
    assert "Q3: total=1" in out
    code, parsed, _ = run_json(["qa", "report", "e1", "--json"], client=stub)
    assert parsed == report
    code, out, _ = run_cli(["qa", "queue", "--gate", "Q3", "--status", "pending"], client=stub)
    assert "rv1\tcut\tc1\tQ3\tpending\t-" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "review_queue" and kwargs == {
        "subject_type": None,
        "gate": "Q3",
        "status": "pending",
    }

    delivered = {
        "delivery_id": "dlv_1",
        "version": 1,
        "mode": "strict",
        "degraded": False,
        "deliverables": {"manifest": {}, "full_subs": {}},
        "warnings": [],
    }
    stub = StubClient(deliver=delivered)
    code, out, _ = run_cli(
        [
            "deliver",
            "EP01",
            "--cut-id",
            "cut_1",
            "--mode",
            "strict",
            "--template",
            "1080p",
            "--fps",
            "24",
            "--fit",
            "auto",
            "--no-burn-in",
            "--no-stems",
            "--force-reassemble",
            "--note",
            "ship it",
            "--idempotency-key",
            "k-d",
        ],
        client=stub,
    )
    assert code == 0
    assert "delivery dlv_1 version=1 mode=strict degraded=False" in out
    assert "deliverables: full_subs, manifest" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "deliver" and args == ("EP01",)
    assert kwargs == {
        "idempotency_key": "k-d",
        "cut_id": "cut_1",
        "note": "ship it",
        "mode": "strict",
        "template": "1080p",
        "fps": 24.0,
        "fit": "auto",
        "burn_in": False,
        "include_stems": False,
        "force_reassemble": True,
    }
    code, _, _ = run_cli(["deliver", "EP01"], client=stub)
    assert code == 0
    name, args, kwargs = stub.calls[-1]
    assert args == ("EP01",) and kwargs == {"idempotency_key": None}

    export = {
        "format": "fcpxml",
        "content": "<?xml version=\"1.0\"?><fcpxml/>\n",
        "sha256": "abc",
        "validation": {"passed": True},
        "warning": None,
    }
    stub = StubClient(resolve_export=export)
    code, out, _ = run_cli(["resolve-export", "EP01"], client=stub)
    assert code == 0
    assert out == export["content"]
    target = tmp_path / "nested" / "export.fcpxml"
    code, out, _ = run_cli(
        [
            "resolve-export",
            "EP01",
            "--format",
            "fcpxml",
            "--force",
            "--cut-id",
            "cut_1",
            "--out",
            str(target),
        ],
        client=stub,
    )
    assert code == 0
    assert target.read_text(encoding="utf-8") == export["content"]
    assert "wrote fcpxml" in out and "validation_passed=True" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "resolve_export"
    assert args == ("EP01",)
    assert kwargs == {"format": "fcpxml", "force": True, "cut_id": "cut_1"}
    code, parsed, _ = run_json(
        ["resolve-export", "EP01", "--format", "edl", "--json"], client=stub
    )
    assert parsed["format"] == "fcpxml"
    name, args, kwargs = stub.calls[-1]
    assert kwargs == {"format": "edl", "force": False, "cut_id": None}


def test_gpu_ops_webhooks_assets_commands():
    gpu_unknown = {"status": "unknown", "count": 0, "gpus": [], "reason": "unsupported_platform"}
    stub = StubClient(get_gpu=gpu_unknown)
    code, out, _ = run_cli(["gpu"], client=stub)
    assert code == 0 and "gpu status=unknown count=0 reason=unsupported_platform" in out
    stub = StubClient(
        get_gpu={
            "status": "ok",
            "count": 1,
            "gpus": [
                {
                    "index": 0,
                    "name": "RTX 6000D",
                    "utilization_percent": 42,
                    "memory_used_mb": 1000,
                    "memory_total_mb": 48000,
                    "temperature_c": 55,
                }
            ],
        }
    )
    code, out, _ = run_cli(["gpu"], client=stub)
    assert "#0 RTX 6000D util=42%" in out and "temp=55C" in out
    code, parsed, _ = run_json(["gpu", "--json"], client=stub)
    assert parsed["count"] == 1

    stub = StubClient(
        list_gpu_leases={"count": 1, "active_count": 1, "leases": [{"id": "gl1", "job_type": "render", "state": "active", "mode": "shared", "target": "gpu0"}]},
        list_ops_runs={"count": 1, "runs": [{"run_id": "run_1", "kind": "backup", "status": "completed", "outcome": "completed"}]},
        get_ops_run={"run_id": "run_1", "status": "completed"},
        list_webhook_outbox={"count": 1, "items": [{"id": "ob1", "event": "episode.delivered", "status": "failed", "attempts": 2, "episode_id": "EP01"}]},
        resend_webhook={"outbox_id": "ob1", "event": "episode.delivered", "webhook": {"status": "delivered"}},
    )
    code, out, _ = run_cli(
        ["gpu-leases", "--state", "active", "--job-type", "render", "--active", "--limit", "5"],
        client=stub,
    )
    assert code == 0 and "leases=1 active=1" in out and "gl1\trender\tactive\tshared\tgpu0" in out
    name, _args, kwargs = stub.calls[-1]
    assert name == "list_gpu_leases" and kwargs == {
        "state": "active",
        "job_type": "render",
        "active": True,
        "limit": 5,
    }
    code, out, _ = run_cli(["ops", "runs", "--kind", "backup", "--limit", "5"], client=stub)
    assert code == 0 and "runs=1" in out and "run_1\tbackup\tcompleted\tcompleted" in out
    code, parsed, _ = run_json(["ops", "show", "run_1", "--json"], client=stub)
    assert parsed["run_id"] == "run_1"
    code, out, _ = run_cli(["webhooks", "list", "--status", "failed", "--episode-id", "EP01", "--limit", "5"], client=stub)
    assert code == 0 and "outbox=1" in out and "ob1\tepisode.delivered\tfailed\t2\tEP01" in out
    code, out, _ = run_cli(["webhooks", "resend", "ob1"], client=stub)
    assert code == 0 and "outbox ob1 event=episode.delivered status=delivered" in out

    page = Page(
        items=[{"id": "a1", "kind": "render", "status": "active", "license_status": "verified"}],
        total=3,
        limit=1,
        offset=0,
        next_offset=1,
    )
    stub = StubClient(
        list_assets=page,
        iter_assets=lambda **kwargs: iter(
            [
                {"id": "a1", "kind": "render", "status": "active", "license_status": "verified"},
                {"id": "a2", "kind": "audio", "status": "active", "license_status": "unverified"},
            ]
        ),
    )
    code, out, _ = run_cli(["assets", "list", "--limit", "1", "--kind", "render"], client=stub)
    assert code == 0
    assert "items=1 total=3 offset=0 next_offset=1" in out
    assert "a1\trender\tactive\tverified" in out
    code, parsed, _ = run_json(["assets", "list", "--json"], client=stub)
    assert parsed["has_more"] is True and parsed["next_offset"] == 1
    code, parsed, _ = run_json(["assets", "list", "--all", "--json"], client=stub)
    assert parsed == {
        "items": [
            {"id": "a1", "kind": "render", "status": "active", "license_status": "verified"},
            {"id": "a2", "kind": "audio", "status": "active", "license_status": "unverified"},
        ],
        "count": 2,
        "all": True,
    }


def test_error_output_human_and_json_exit_codes():
    error = ApiError(
        "stale_version",
        "stale version",
        status_code=409,
        details={"current_version": 3},
        request_id="req-9",
        method="POST",
        path="/series/s1",
    )
    stub = StubClient(create_series=error)
    code, out, err = run_cli(["series", "create", "X"], client=stub)
    assert code == 1 and out == ""
    assert "error [stale_version] stale version HTTP 409 request_id=req-9" in err
    assert '"current_version": 3' in err

    code, parsed, err = run_json(["series", "create", "X", "--json"], client=stub)
    assert code == 1 and parsed is None
    payload = json.loads(err)
    assert payload["error"]["code"] == "stale_version"
    assert payload["error"]["status_code"] == 409
    assert payload["error"]["request_id"] == "req-9"
    assert payload["error"]["details"] == {"current_version": 3}


def test_cli_local_config_and_io_errors_are_structured_not_tracebacks(tmp_path):
    cases = (
        (["--base-url", "notaurl", "status"], "base_url"),
        (["--base-url", "http://stub.test", "--timeout", "0", "status"], "timeout"),
        (["--base-url", "http://stub.test", "--retries", "-1", "status"], "retries"),
    )
    for argv, fragment in cases:
        code, out, err = run_cli(argv, client=None)
        assert code == 1 and out == ""
        assert "Traceback" not in err
        assert "error [invalid_input]" in err
        assert fragment in err
    code, parsed, err = run_json(
        ["--base-url", "notaurl", "status", "--json"], client=None
    )
    assert code == 1 and parsed is None
    assert "Traceback" not in err
    error = json.loads(err)["error"]
    assert error["code"] == "invalid_input"
    assert "base_url" in error["message"]

    export = {
        "format": "fcpxml",
        "content": "<fcpxml/>",
        "sha256": "abc",
        "validation": {"passed": True},
    }
    stub = StubClient(resolve_export=export)
    code, parsed, err = run_json(
        [
            "resolve-export",
            "EP01",
            "--out",
            str(tmp_path),
            "--json",
        ],
        client=stub,
    )
    assert code == 1 and parsed is None
    assert "Traceback" not in err
    error = json.loads(err)["error"]
    assert error["code"] == "io_error"
    assert error["details"]["path"] == str(tmp_path)

    code, out, err = run_cli(
        ["resolve-export", "EP01", "--out", str(tmp_path)],
        client=stub,
    )
    assert code == 1 and out == "" and "error [io_error]" in err


# ------------------------------------------------------- real app CLI smoke


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running_app(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{port}"
    deadline = time.time() + 15
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("uvicorn exited before startup")
        if time.time() > deadline:
            raise RuntimeError("uvicorn did not start in time")
        time.sleep(0.02)
    with urllib.request.urlopen(origin + "/api/v1/health", timeout=5) as response:
        assert response.status == 200
    token_holder: dict[str, str] = {}
    with app.state.db.write() as db:
        provision(
            db,
            "cli-smoke",
            ["admin", "read", "produce", "review"],
            lambda token: token_holder.setdefault("token", token),
        )
    try:
        yield app, origin, f"{origin}/api/v1", token_holder["token"]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_cli_real_app_smoke_over_http(tmp_path):
    with running_app(tmp_path) as (app, origin, api_base, token):
        common = ["--base-url", origin, "--token", token]

        # status (bare origin normalized to /api/v1), JSON after subcommand
        code, parsed, err = run_json(["status", "--json", *common])
        assert code == 0, err
        assert parsed["health"] == {"status": "ok"}
        assert "system" in parsed["host"]

        # python -m tela_studio + env config over real urllib transport
        env = os.environ.copy()
        env["TELA_STUDIO_URL"] = api_base
        env["TELA_STUDIO_TOKEN"] = token
        existing_path = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            str(SDK_DIR) + (os.pathsep + existing_path if existing_path else "")
        )
        subprocess_env = env
        proc = subprocess.run(
            [sys.executable, "-m", "tela_studio", "status", "--json"],
            capture_output=True,
            text=True,
            env=subprocess_env,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["health"] == {"status": "ok"}
        proc_help = subprocess.run(
            [sys.executable, "-m", "tela_studio", "--help"],
            capture_output=True,
            text=True,
            env=subprocess_env,
            timeout=30,
            check=False,
        )
        assert proc_help.returncode == 0
        assert "status" in proc_help.stdout and "render" in proc_help.stdout

        # series + episodes via CLI
        code, parsed, err = run_json(
            [
                *common,
                "series",
                "create",
                "CLI Series",
                "--id",
                "s1",
                "--segment-count",
                "2",
                "--character",
                "ollie",
                "--character",
                "pinch",
                "--idempotency-key",
                "cli-s1",
                "--json",
            ]
        )
        assert code == 0, err
        assert parsed["id"] == "s1"
        code, parsed, err = run_json(
            [
                *common,
                "episodes",
                "create",
                "s1",
                "--id",
                "e1",
                "--title",
                "Ep 1",
                "--target",
                "Hello, Ollie!",
                "--segment-count",
                "2",
                "--idempotency-key",
                "cli-e1",
                "--json",
            ]
        )
        assert code == 0, err
        assert parsed["id"] == "e1"
        code, parsed, err = run_json([*common, "episodes", "list", "s1", "--json"])
        assert code == 0, err
        assert [item["id"] for item in parsed] == ["e1"]
        code, parsed, err = run_json([*common, "episodes", "show", "e1", "--json"])
        assert code == 0, err
        assert len(parsed["shots"]) == 2

        # render submit -> run mock job -> wait
        code, submitted, err = run_json(
            [
                *common,
                "render",
                "submit",
                "--prompt",
                "a happy dog running on the sunny beach",
                "--frames",
                "24",
                "--fps",
                "24",
                "--idempotency-key",
                "cli-r1",
                "--json",
            ]
        )
        assert code == 0, err
        assert submitted["status"] == "queued"
        outcome = app.state.generation.run_once()
        assert outcome is not None and outcome.state == "succeeded"
        code, waited, err = run_json(
            [
                *common,
                "render",
                "wait",
                submitted["job_id"],
                "--wait-timeout",
                "10",
                "--poll-interval",
                "0.05",
                "--json",
            ]
        )
        assert code == 0, err
        assert waited["status"] == "succeeded"
        code, render_doc, err = run_json(
            [*common, "render", "show", submitted["render_id"], "--json"]
        )
        assert code == 0, err
        assert render_doc["job_id"] == submitted["job_id"]

        # render submit -> cancel -> duplicate cancel JSON error
        code, submitted2, err = run_json(
            [
                *common,
                "render",
                "submit",
                "a cat on a windowsill",
                "--frames",
                "24",
                "--idempotency-key",
                "cli-r2",
                "--json",
            ]
        )
        assert code == 0, err
        code, cancelled, err = run_json(
            [*common, "render", "cancel", submitted2["job_id"], "--json"]
        )
        assert code == 0, err
        assert cancelled["status"] == "cancelled"
        code, parsed, err = run_json(
            [*common, "render", "cancel", submitted2["job_id"], "--json"]
        )
        assert code == 1 and parsed is None
        assert json.loads(err)["error"]["code"] == "job_not_cancellable"

        # QA / gpu / ops / assets / webhooks
        code, report, err = run_json([*common, "qa", "report", "e1", "--json"])
        assert code == 0, err
        assert report["episode_id"] == "e1"
        code, queue, err = run_json([*common, "qa", "queue", "--json"])
        assert code == 0, err
        assert isinstance(queue, list)
        code, gpu, err = run_json([*common, "gpu", "--json"])
        assert code == 0, err
        # Product GPU status is "available" when nvidia-smi probes a real GPU
        # (Windows GPU host) and "unknown" with a reason otherwise.
        assert gpu["status"] in ("available", "unknown")
        if gpu["status"] == "available":
            assert gpu["gpus"] and gpu["count"] == len(gpu["gpus"])
        else:
            assert gpu["gpus"] == [] and gpu["count"] == 0 and gpu["reason"]
        code, leases, err = run_json([*common, "gpu-leases", "--json"])
        assert code == 0, err
        assert "leases" in leases
        code, runs, err = run_json([*common, "ops", "runs", "--json"])
        assert code == 0, err
        assert "runs" in runs
        code, assets, err = run_json([*common, "assets", "list", "--json"])
        assert code == 0, err
        assert "items" in assets and assets["total"] >= 1
        code, all_assets, err = run_json(
            [*common, "assets", "list", "--all", "--limit", "1", "--json"]
        )
        assert code == 0, err
        assert all_assets["count"] == len(all_assets["items"]) >= 1
        code, render_assets, err = run_json(
            [*common, "assets", "list", "--source", "render", "--json"]
        )
        assert code == 0, err
        assert render_assets["items"]
        assert all(
            item.get("source") == "render" for item in render_assets["items"]
        )
        code, missing_assets, err = run_json(
            [*common, "assets", "list", "--episode-id", "missing", "--json"]
        )
        assert code == 0, err
        assert missing_assets["items"] == [] and missing_assets["total"] == 0
        code, outbox, err = run_json([*common, "webhooks", "list", "--json"])
        assert code == 0, err
        assert outbox == {"count": 0, "items": []}

        # tela-ui3 system/history/openapi/resolve-bridge-auto CLI over real HTTP
        code, system_status, err = run_json(
            [*common, "system", "status", "--recent-limit", "2", "--json"]
        )
        assert code == 0, err
        assert system_status["status"] == "ok"
        assert system_status["service"] == {"status": "ok"}
        assert "disk" in system_status and "jobs" in system_status
        code, system_disk, err = run_json([*common, "system", "disk", "--json"])
        assert code == 0, err
        assert "free_bytes" in system_disk
        code, c_scan, err = run_json([*common, "system", "c-scan", "--json"])
        assert code == 0, err
        assert c_scan["scan_executed"] is False
        code, c_history, err = run_json([*common, "system", "c-scan-history", "--json"])
        assert code == 0, err
        assert c_history["status"] in ("empty", "available")
        code, g_history, err = run_json(
            [*common, "system", "gpu-history", "--limit", "5", "--json"]
        )
        assert code == 0, err
        assert g_history["status"] in ("empty", "available")
        code, openapi_summary, err = run_json(
            [*common, "system", "openapi-summary", "--json"]
        )
        assert code == 0, err
        assert openapi_summary["path_count"] >= 180
        code, backups, err = run_json([*common, "system", "backups", "--json"])
        assert code == 0, err
        assert backups["status"] == "none"
        code, auto, err = run_json(
            [*common, "resolve-bridge-auto", "list", "e1", "--json"]
        )
        assert code == 0, err
        assert auto["episode_id"] == "e1" and auto["runs"] == []

        # deliver + resolve-export error paths surface real API code/details
        code, parsed, err = run_json([*common, "deliver", "e1", "--json"])
        assert code == 1 and parsed is None
        deliver_error = json.loads(err)["error"]
        assert deliver_error["code"] == "delivery_gate_failed"
        assert deliver_error["status_code"] == 409
        assert any(gate["gate"] == "cut_frozen" for gate in deliver_error["details"]["gates"])
        code, parsed, err = run_json([*common, "resolve-export", "e1", "--json"])
        assert code == 1 and parsed is None
        assert json.loads(err)["error"]["code"] in ("cut_not_frozen", "not_found")


def test_system_commands_map_queries_and_output():
    stub = StubClient(
        get_system_status={
            "status": "ok",
            "service": {"status": "ok"},
            "disk": {"free_bytes": 100, "low_space": False},
            "gpu": {"status": "unknown", "count": 0},
            "c_scan": {"status": "unknown"},
            "backups": {"status": "none", "count": 0},
            "jobs": {"total": 2, "active": 1},
        },
        get_system_disk={"path": "/data", "percent_used": 40, "free_bytes": 10, "low_space": False},
        get_system_gpu={"status": "unknown"},
        get_c_scan_status={"status": "unknown", "scan_executed": False, "allowlist": []},
        get_c_scan_history={
            "status": "available",
            "count": 1,
            "total": 1,
            "alert_entries": 0,
            "entries": [{"run_id": "c-scan-1", "status": "completed", "outcome": "clean", "verdict": "CLEAN", "findings_count": 0}],
        },
        get_gpu_history={
            "status": "available",
            "count": 1,
            "total": 1,
            "window_hours": 24,
            "latest": {"gpus": [{"index": 0, "name": "RTX", "utilization_percent": 12, "memory_used_mb": 10, "memory_total_mb": 20}]},
        },
        get_openapi_summary={
            "title": "Tela Studio",
            "version": "0.1.0",
            "path_count": 182,
            "operation_count": 222,
            "schema_count": 50,
            "groups": [{"group": "system", "paths": 10, "operations": 12}],
        },
        list_system_backups={"status": "available", "count": 1, "backups": [{"name": "backup-1.json", "size_bytes": 123, "modified_at": "2026-12-19T00:00:00Z"}]},
    )
    code, out, err = run_cli(["system", "status", "--recent-limit", "3"], client=stub)
    assert code == 0 and err == ""
    assert "system status=ok" in out and "jobs=2 active=1" in out
    assert stub.calls[-1][0] == "get_system_status"
    assert stub.calls[-1][2] == {"recent_limit": 3}

    code, out, _ = run_cli(["system", "disk"], client=stub)
    assert code == 0 and "disk /data used=40%" in out
    code, out, _ = run_cli(["system", "c-scan"], client=stub)
    assert code == 0 and "c-scan status=unknown scan_executed=False" in out
    code, out, _ = run_cli(
        ["system", "c-scan-history", "--limit", "5", "--include-findings", "--alerts-only"],
        client=stub,
    )
    assert code == 0 and "c-scan history status=available count=1" in out
    assert stub.calls[-1][2] == {"limit": 5, "include_findings": True, "alerts_only": True}
    code, out, _ = run_cli(
        ["system", "gpu-history", "--hours", "12", "--limit", "10", "--gpu-index", "0"],
        client=stub,
    )
    assert code == 0 and "gpu history status=available count=1" in out
    assert "#0 RTX util=12%" in out
    assert stub.calls[-1][2] == {"hours": 12.0, "limit": 10, "gpu_index": 0}
    code, out, _ = run_cli(["system", "openapi-summary"], client=stub)
    assert code == 0 and "paths=182 operations=222" in out
    code, out, _ = run_cli(["system", "backups"], client=stub)
    assert code == 0 and "backups status=available count=1" in out
    code, parsed, _ = run_json(["system", "status", "--json"], client=stub)
    assert code == 0 and parsed["status"] == "ok"


def test_resolve_bridge_auto_blind_reviews_and_similarity_commands(tmp_path):
    stub = StubClient(
        get_resolve_bridge_auto={
            "episode_id": "EP01",
            "auto_enabled": True,
            "runs": [{"run_id": "rba_1", "status": "failed", "format": "fcpxml", "verified": False}],
        },
        retry_resolve_bridge_auto={"episode_id": "EP01", "resolve_bridge_auto": {"run_id": "rba_1", "status": "queued", "attempts": 2}},
        create_blind_review={"id": "br_1", "items": [{"id": "it_1"}], "reviewer_count": 0},
        get_blind_review={"id": "br_1", "title": "T", "status": "open", "items": []},
        next_blind_review_item={"session_id": "br_1", "done": False, "item": {"item_id": "it_1"}, "progress": {"answered": 0, "total": 1}},
        get_blind_review_image=b"\x89PNG\r\n\x1a\nfixture",
        submit_blind_review_vote={"recorded": True, "updated": False, "progress": {"answered": 1, "total": 1}},
        close_blind_review={"id": "br_1", "closed": True, "already_closed": False},
        get_blind_review_aggregate={
            "items_voted": 1,
            "items_total": 1,
            "votes_received": 1,
            "conclusion": "candidate",
            "candidate_win_rate": 1.0,
        },
        character_similarity={
            "backend": "local",
            "model": "local_feature_hash",
            "semantic": False,
            "compared_count": 1,
            "best_match": {"candidate": {"id": "char_2", "name": "Two"}, "score": 0.9, "suggestion": "advisory_same_character_suspected"},
        },
    )
    code, out, _ = run_cli(["resolve-bridge-auto", "list", "EP01", "--limit", "5"], client=stub)
    assert code == 0 and "episode=EP01 auto_enabled=True runs=1" in out
    assert stub.calls[-1][2] == {"limit": 5}
    code, out, _ = run_cli(["resolve-bridge-auto", "retry", "EP01", "rba_1"], client=stub)
    assert code == 0 and "run=rba_1 status=queued attempts=2" in out
    assert stub.calls[-1][1] == ("EP01", "rba_1")

    code, out, _ = run_cli(
        [
            "blind-reviews",
            "create",
            "--title",
            "T",
            "--series-id",
            "ollie",
            "--pair",
            "a.png | b.png | a cat",
            "--pair",
            "c.png | d.png",
            "--idempotency-key",
            "br-create",
        ],
        client=stub,
    )
    assert code == 0 and "created blind review br_1 items=1" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "create_blind_review"
    assert args[0] == [
        {"base_image": "a.png", "candidate_image": "b.png", "prompt": "a cat"},
        {"base_image": "c.png", "candidate_image": "d.png"},
    ]
    assert kwargs == {
        "title": "T",
        "job_id": None,
        "skill_id": None,
        "series_id": "ollie",
        "idempotency_key": "br-create",
    }
    code, out, err = run_cli(["blind-reviews", "create"], client=stub)
    assert code == 1 and "error [invalid_input]" in err
    code, out, _ = run_cli(["blind-reviews", "show", "br_1"], client=stub)
    assert code == 0 and "blind review br_1 title=T" in out
    code, out, _ = run_cli(["blind-reviews", "next", "br_1"], client=stub)
    assert code == 0 and "item=it_1 progress=0/1" in out
    target = tmp_path / "img" / "a.png"
    code, out, _ = run_cli(
        ["blind-reviews", "image", "br_1", "it_1", "a", "--out", str(target)],
        client=stub,
    )
    assert code == 0 and target.read_bytes() == b"\x89PNG\r\n\x1a\nfixture"
    code, parsed, _ = run_json(
        ["blind-reviews", "image", "br_1", "it_1", "b", "--out", str(tmp_path / "b.png"), "--json"],
        client=stub,
    )
    assert code == 0 and parsed["bytes"] == 15 and parsed["side"] == "b"
    code, out, _ = run_cli(
        ["blind-reviews", "vote", "br_1", "--item-id", "it_1", "--vote", "a", "--idempotency-key", "v1"],
        client=stub,
    )
    assert code == 0 and "vote recorded=True updated=False answered=1/1" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "submit_blind_review_vote"
    assert args == ("br_1", "it_1", "a") and kwargs == {"idempotency_key": "v1"}
    code, out, _ = run_cli(["blind-reviews", "close", "br_1"], client=stub)
    assert code == 0 and "closed=True already_closed=False" in out
    code, out, _ = run_cli(["blind-reviews", "aggregate", "br_1", "--include-unblinded"], client=stub)
    assert code == 0 and "conclusion=candidate" in out
    assert stub.calls[-1][2] == {"include_unblinded": True}

    code, out, _ = run_cli(
        [
            "character-similarity",
            "char_1",
            "--candidate-id",
            "char_2",
            "--candidate-id",
            "char_3",
            "--threshold",
            "0.8",
            "--mode",
            "text",
            "--no-details",
        ],
        client=stub,
    )
    assert code == 0 and "similarity backend=local model=local_feature_hash semantic=False" in out
    name, args, kwargs = stub.calls[-1]
    assert name == "character_similarity"
    assert args == ("char_1",)
    assert kwargs == {
        "candidate_ids": ["char_2", "char_3"],
        "threshold": 0.8,
        "mode": "text",
        "include_details": False,
    }
