"""Offline tests for scripts/secret_scan.py (stdlib-only credential scanner)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "secret_scan.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("secret_scan", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


secret_scan = _load_module()


def _fake_key(prefix="sk-", body="A" * 24):
    return prefix + body


def _codes(findings):
    return [item["rule"] for item in findings]


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf8")
    return path


def test_scan_detects_common_credentials_without_echoing_values(tmp_path):
    key = _fake_key()
    gh = "ghp_" + "a" * 24
    aws = "AKIA" + "0" * 16
    jwt = "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12
    pem = "-----BEGIN " + "RSA PRIVATE KEY-----"
    url = "https://" + "user:pass@" + "host.internal/path"
    query = "https://host.example/x?api_key=" + "a" * 16
    assign = "api_key = '" + "abcdefghijklmn" + "'"
    _write(
        tmp_path,
        "leaks.py",
        f"KEY = '{key}'\nGH = '{gh}'\nAWS = '{aws}'\nJWT = '{jwt}'\nPEM = '{pem}'\n"
        f"URL = '{url}'\nQUERY = '{query}'\n{assign}\n",
    )
    result = secret_scan.scan(tmp_path, scope="workspace", allowlist=[], include_local_env_leaks=False)
    assert result["ok"] is False
    codes = set(_codes(result["findings"]))
    assert {
        "openai_key",
        "github_token",
        "aws_access_key",
        "jwt",
        "private_key",
        "url_credentials",
        "query_credential",
        "literal_credential",
    } <= codes
    serialized = json.dumps(result)
    assert key not in serialized and gh not in serialized
    assert all("line" in item and "path" in item for item in result["findings"])


def test_placeholders_and_code_expressions_are_not_flagged(tmp_path):
    _write(
        tmp_path,
        "safe.py",
        "api_key = '<YOUR_API_KEY>'\n"
        "token = '${TELA_TOKEN}'\n"
        "password = 'example-password'\n"
        "secret_key = os.getenv('TELA_SECRET_KEY')\n"
        "hint = 'your api key here'\n"
        "prefix = 'sk-' + 'x' * 20\n",
    )
    _write(
        tmp_path,
        "doc.md",
        "Set `api_key = \"<paste-key>\"`; example placeholder only.\n",
    )
    result = secret_scan.scan(tmp_path, scope="workspace", allowlist=[], include_local_env_leaks=False)
    assert result["ok"] is True, result["findings"]


def test_sensitive_files_local_env_leak_inline_and_allowlist(tmp_path):
    value = "abcdefghijklmnop1234"
    _write(tmp_path, ".env", f"TELA_API_KEY={value}\n")
    _write(tmp_path, "config/app.py", f"TOKEN = '{value}'\n# secret-scan: ignore\nOTHER = '{value}'\n")
    _write(tmp_path, "certs/server.pem", "not really a key\n")
    _write(tmp_path, ".env.example", "TELA_API_KEY=<YOUR_API_KEY>\n")
    result = secret_scan.scan(tmp_path, scope="workspace", allowlist=[], include_local_env_leaks=True)
    by_path = {}
    for item in result["findings"]:
        by_path.setdefault(item["path"], set()).add(item["rule"])
    assert "sensitive_file" in by_path[".env"]
    assert "sensitive_file" in by_path["certs/server.pem"]
    assert ".env.example" not in by_path
    assert "local_env_value_leak" in by_path["config/app.py"]
    # inline ignore covers the line itself and the following line only
    assert len([item for item in result["findings"] if item["path"] == "config/app.py"]) == 1

    allowlist = [
        {"path": ".env", "rule": "sensitive_file", "reason": "test"},
        {"path": "certs/**", "rule": "sensitive_file", "reason": "test"},
        {"path": "config/**", "rule": "local_env_value_leak", "value_pattern": "^abcdef", "reason": "test"},
    ]
    suppressed = secret_scan.scan(
        tmp_path, scope="workspace", allowlist=allowlist, include_local_env_leaks=True
    )
    assert suppressed["ok"] is True, suppressed["findings"]
    assert suppressed["allowlisted"] >= 3


def test_git_tracked_scope_ignores_untracked_and_finds_tracked(tmp_path):
    git = subprocess.run(["git", "--version"], capture_output=True, check=False)
    if git.returncode != 0:
        pytest.skip("git not available")
    key = _fake_key()
    _write(tmp_path, "tracked.py", f"KEY = '{key}'\n")
    _write(tmp_path, "untracked.py", f"KEY = '{key}'\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "tracked.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    tracked = secret_scan.scan(
        tmp_path, scope="tracked", allowlist=[], include_local_env_leaks=False
    )
    assert tracked["source"] == "tracked"
    paths = {item["path"] for item in tracked["findings"]}
    assert paths == {"tracked.py"}
    workspace = secret_scan.scan(
        tmp_path, scope="workspace", allowlist=[], include_local_env_leaks=False
    )
    assert {item["path"] for item in workspace["findings"]} == {"tracked.py", "untracked.py"}


def test_cli_json_allowlist_and_exit_codes(tmp_path):
    key = _fake_key()
    _write(tmp_path, "src/app.py", f"KEY = '{key}'\n")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "--scope", "workspace", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False and payload["finding_count"] == 1
    assert key not in proc.stdout

    allowlist_path = tmp_path / "allow.json"
    allowlist_path.write_text(
        json.dumps({"entries": [{"path": "src/**", "rule": "openai_key", "reason": "fixture"}]}),
        encoding="utf8",
    )
    clean = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(tmp_path),
            "--scope",
            "workspace",
            "--allowlist",
            str(allowlist_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert json.loads(clean.stdout)["ok"] is True

    bad_allowlist = tmp_path / "bad.json"
    bad_allowlist.write_text("{not json", encoding="utf8")
    bad = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(tmp_path),
            "--allowlist",
            str(bad_allowlist),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2
    missing_root = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path / "missing")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_root.returncode == 2


def test_repository_tracked_files_are_clean():
    result = secret_scan.scan(
        REPO_ROOT,
        scope="tracked",
        allowlist_path=REPO_ROOT / "scripts" / "secret_scan_allowlist.json",
        include_local_env_leaks=False,
    )
    assert result["ok"] is True, result["findings"][:10]
    assert result["scanned_files"] > 500


def test_allowlist_is_narrow_and_does_not_suppress_realistic_keys(tmp_path):
    allowlist = secret_scan._load_allowlist(
        REPO_ROOT / "scripts" / "secret_scan_allowlist.json"
    )
    realistic_key = "sk-proj-" + "Z9x8Y7w6V5u4T3s2R1q0P9o8"
    pem_line = "-----BEGIN " + "RSA PRIVATE KEY-----"
    synthetic_key = "sk-" + "unit-secret-value"
    _write(
        tmp_path,
        "backend/tests/fake/test_leak.py",
        f"KEY = '{realistic_key}'\nPEM = '{pem_line}'\nSAFE = '{synthetic_key}'\n",
    )
    result = secret_scan.scan(
        tmp_path,
        scope="workspace",
        allowlist=allowlist,
        include_local_env_leaks=False,
    )
    assert result["ok"] is False
    hits = {(item["rule"], item["line"]) for item in result["findings"]}
    assert ("openai_key", 1) in hits
    assert ("private_key", 2) in hits
    # The synthetic test secret matching the narrowed value_pattern is allowed.
    assert ("openai_key", 3) not in hits
    assert result["allowlisted"] == 1
