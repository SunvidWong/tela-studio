#!/usr/bin/env python3
"""Scan tracked/workspace files for hard-coded credentials and secret files.

Inspired by the "assert-source-clean" idea from AI-Short-Drama-Studio (MIT) but
re-implemented for Tela Studio in stdlib Python.  Rules cover common provider
keys, tokens, JWTs, private keys, credentials in URLs/query strings, literal
credential assignments, sensitive file names (``.env`` / ``*.pem`` / ``*.key``)
and values copied from local ``.env`` files.

Usage::

    python scripts/secret_scan.py                 # git tracked files (default)
    python scripts/secret_scan.py --scope workspace
    python scripts/secret_scan.py --scope all --json
    python scripts/secret_scan.py --allowlist scripts/secret_scan_allowlist.json

Exit codes: 0 clean, 1 findings, 2 usage/config error.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_ALLOWLIST = "scripts/secret_scan_allowlist.json"
DEFAULT_MAX_FILE_BYTES = 2_000_000
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        "node_modules",
        ".venv",
        "venv",
        "env",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "dist",
        "dist-sw-e2e",
        "build",
        "coverage",
        "htmlcov",
        "playwright-report",
        "test-results",
    }
)
BINARY_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tif",
        ".tiff",
        ".wasm",
        ".mp3",
        ".mp4",
        ".mov",
        ".webm",
        ".mkv",
        ".wav",
        ".flac",
        ".ogg",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".pdf",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".asar",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".pyc",
        ".pyo",
        ".class",
        ".jar",
    }
)
SKIP_FIELDS = ("line", "match", "value")
ENV_KEY_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|ACCESS)", re.I)
SENSITIVE_FILE_PATTERNS = (
    re.compile(r"^\.env$"),
    re.compile(r"^\.env\.(?!example$|sample$|template$|dist$)[A-Za-z0-9._-]+$", re.I),
    re.compile(r".+\.(?:pem|key|p12|pfx|jks|keystore)$", re.I),
    re.compile(r"^(?:id_rsa|id_dsa|id_ecdsa|id_ed25519)(?:\.pub)?$"),
)
INLINE_ALLOW_RE = re.compile(
    r"secret-scan\s*:\s*(?:ignore|allow)|pragma\s*:\s*allowlist\s*secret|gitleaks\s*:\s*allow",
    re.I,
)


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]
    message: str
    group: int = 0
    literal_assignment: bool = False


def _rule(
    rule_id: str,
    pattern: str,
    message: str,
    *,
    group: int = 0,
    flags: int = 0,
    literal_assignment: bool = False,
) -> Rule:
    return Rule(
        rule_id,
        re.compile(pattern, flags),
        message,
        group=group,
        literal_assignment=literal_assignment,
    )


RULES: tuple[Rule, ...] = (
    _rule("openai_key", r"\bsk-[A-Za-z0-9_-]{16,}\b", "OpenAI-style API key"),
    _rule(
        "github_token",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
        "GitHub token",
    ),
    _rule("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "AWS access key id"),
    _rule("google_api_key", r"\bAIza[0-9A-Za-z_-]{30,}\b", "Google API key"),
    _rule("slack_token", r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b", "Slack token"),
    _rule(
        "jwt",
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
        "JSON Web Token",
    ),
    _rule(
        "private_key",
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----",
        "Private key block",
    ),
    _rule(
        "url_credentials",
        r"https?://[^\s/:@'\"]+:[^\s/@'\"]+@[^\s/'\"]+",
        "Credential embedded in URL",
    ),
    _rule(
        "query_credential",
        r"[?&](?:api_?key|token|access_?key|secret)=[A-Za-z0-9._-]{12,}",
        "Credential in query string",
        flags=re.I,
    ),
    _rule(
        "literal_credential",
        r"(?:(?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|client[_-]?secret|"
        r"secret[_-]?key|password|passwd)\s*[:=]\s*)([\"'])([^\"']{8,})\1",
        "Literal credential assignment",
        group=2,
        flags=re.I,
        literal_assignment=True,
    ),
)

PLACEHOLDER_RE = re.compile(
    r"your[-_ ]|example|placeholder|dummy|mock|fake|\btest\b|change[-_ ]?me|xxx+|"
    r"<[^>]+>|\{\{?[^}]+\}?\}|\$\{|redacted|replace[-_ ]?me|not[-_ ]?a[-_ ]?real",
    re.I,
)
CODE_EXPR_RE = re.compile(
    r"^(?:settings|config|cfg|env|input|opts?|props|process|import|active|current|profile|"
    r"endpoint|data|parsed|saved|request|response|headers?|body|client|result|args?|kwargs?|"
    r"os\.getenv|getenv|self\.|ctx\.)\b",
    re.I,
)


def _is_placeholder(value: str, line: str) -> bool:
    text = value.strip()
    if not text:
        return True
    if PLACEHOLDER_RE.search(text):
        return True
    if "${" in text or "{{" in text or text.startswith("%("):
        return True
    if CODE_EXPR_RE.match(text):
        return True
    if re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+", text):
        return True
    # Template/doc examples often wrap the value in angle brackets or markdown.
    if line.strip().startswith(("-", "*", "#", "//")) and ("<" in text or "..." in text):
        return True
    return False


def _is_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        with path.open("rb") as handle:
            chunk = handle.read(4096)
    except OSError:
        return True
    return b"\x00" in chunk


def _skipped_file(name: str) -> bool:
    lowered = name.lower()
    if lowered in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock"):
        return True
    if lowered.endswith((".min.js", ".min.css", ".map")):
        return True
    return False


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_workspace(root: Path) -> Iterable[Path]:
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in SKIP_DIRS and not (Path(current) / name).is_symlink()
        )
        for name in sorted(files):
            path = Path(current) / name
            if path.is_symlink():
                continue
            yield path


def _iter_tracked(root: Path) -> list[Path] | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    paths: list[Path] = []
    for raw in proc.stdout.decode("utf-8", errors="replace").split("\0"):
        if not raw:
            continue
        path = root / raw
        if path.is_file():
            paths.append(path)
    return paths


def _local_env_secrets(root: Path) -> list[tuple[str, str]]:
    secrets: list[tuple[str, str]] = []
    candidates = [
        root / ".env",
        root / ".env.local",
        root / ".env.production",
        root / ".env.production.local",
        root / "frontend" / ".env",
        root / "frontend" / ".env.local",
        root / "frontend" / ".env.production",
        root / "frontend" / ".env.production.local",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf8", errors="replace").splitlines()
        except OSError:
            continue
        for row in lines:
            stripped = row.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip("\"'")
            if not ENV_KEY_RE.search(key) or len(value) < 8:
                continue
            if _is_placeholder(value, row):
                continue
            secrets.append((key, value))
    return secrets


def _load_allowlist(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid allowlist {path}: {exc}") from exc
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError(f"invalid allowlist {path}: expected a list of entries")
    cleaned: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        item: dict[str, Any] = {
            "path": entry["path"],
            "rule": str(entry.get("rule") or "*"),
            "reason": str(entry.get("reason") or ""),
        }
        for key in ("line_pattern", "value_pattern"):
            if isinstance(entry.get(key), str) and entry[key]:
                try:
                    re.compile(entry[key])
                except re.error as exc:
                    raise ValueError(f"invalid {key} in allowlist {entry['path']}: {exc}") from exc
                item[key] = entry[key]
        cleaned.append(item)
    return cleaned


def _allowlisted(
    entries: list[dict[str, Any]],
    *,
    rel_path: str,
    rule_id: str,
    line: str,
    value: str,
) -> bool:
    for entry in entries:
        if not fnmatch.fnmatch(rel_path, entry["path"]):
            continue
        if entry["rule"] not in ("*", rule_id):
            continue
        if "line_pattern" in entry and not re.search(entry["line_pattern"], line):
            continue
        if "value_pattern" in entry and not re.search(entry["value_pattern"], value):
            continue
        return True
    return False


def _sensitive_file_reason(rel_path: str) -> str | None:
    name = rel_path.rsplit("/", 1)[-1]
    for pattern in SENSITIVE_FILE_PATTERNS:
        if pattern.match(name):
            return "sensitive credential filename tracked in repository"
    return None


def scan(
    root: Path,
    *,
    scope: str = "tracked",
    allowlist_path: Path | None = None,
    allowlist: list[dict[str, Any]] | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    include_local_env_leaks: bool = True,
) -> dict[str, Any]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"root is not a directory: {root}")
    if allowlist is None:
        allowlist = _load_allowlist(allowlist_path)
    candidates: list[Path] = []
    source = scope
    if scope in ("tracked", "all"):
        tracked = _iter_tracked(root)
        if tracked is None:
            if scope == "tracked":
                source = "workspace_fallback"
                tracked = list(_iter_workspace(root))
            else:
                tracked = []
        candidates.extend(tracked)
    if scope in ("workspace", "all"):
        existing = {path.resolve() for path in candidates}
        for path in _iter_workspace(root):
            if path.resolve() not in existing:
                candidates.append(path)

    local_secrets = _local_env_secrets(root) if include_local_env_leaks else []
    findings: list[dict[str, Any]] = []
    allowlisted_count = 0
    scanned_files = 0
    seen_paths: set[str] = set()

    for path in sorted(candidates, key=lambda item: _relative(root, item)):
        rel = _relative(root, path)
        if rel in seen_paths:
            continue
        seen_paths.add(rel)
        if _skipped_file(path.name):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_file_bytes or _is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf8", errors="replace")
        except OSError:
            continue
        scanned_files += 1

        file_reason = _sensitive_file_reason(rel)
        env_source = path.name == ".env" or path.name.startswith(".env.")
        if file_reason:
            if _allowlisted(allowlist, rel_path=rel, rule_id="sensitive_file", line=rel, value=rel):
                allowlisted_count += 1
            else:
                findings.append(
                    {
                        "path": rel,
                        "line": 0,
                        "rule": "sensitive_file",
                        "message": file_reason,
                    }
                )

        previous_line = ""
        for lineno, line in enumerate(text.splitlines(), start=1):
            inline_allowed = bool(INLINE_ALLOW_RE.search(line)) or bool(
                INLINE_ALLOW_RE.search(previous_line)
            )
            for rule in RULES:
                for match in rule.pattern.finditer(line):
                    value = match.group(rule.group) if rule.group else match.group(0)
                    if rule.literal_assignment and _is_placeholder(value, line):
                        continue
                    if _is_placeholder(value, line):
                        continue
                    if inline_allowed or _allowlisted(
                        allowlist,
                        rel_path=rel,
                        rule_id=rule.id,
                        line=line,
                        value=value,
                    ):
                        allowlisted_count += 1
                        continue
                    findings.append(
                        {
                            "path": rel,
                            "line": lineno,
                            "rule": rule.id,
                            "message": rule.message,
                        }
                    )
            for key, secret_value in local_secrets:
                if env_source:
                    continue
                if secret_value and secret_value in line:
                    if inline_allowed or _allowlisted(
                        allowlist,
                        rel_path=rel,
                        rule_id="local_env_value_leak",
                        line=line,
                        value=secret_value,
                    ):
                        allowlisted_count += 1
                        continue
                    findings.append(
                        {
                            "path": rel,
                            "line": lineno,
                            "rule": "local_env_value_leak",
                            "message": f"value matches local .env {key}",
                        }
                    )
            previous_line = line

    # Stable de-duplication.
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for item in findings:
        key = (item["path"], int(item["line"]), item["rule"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    return {
        "ok": not unique,
        "schema": "tela.secret_scan/1",
        "root": str(root),
        "scope": scope,
        "source": source,
        "scanned_files": scanned_files,
        "local_env_sources": len(local_secrets),
        "allowlist_entries": len(allowlist),
        "allowlisted": allowlisted_count,
        "rules": [rule.id for rule in RULES] + ["sensitive_file", "local_env_value_leak"],
        "finding_count": len(unique),
        "findings": unique,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scan tracked/workspace files for hard-coded credentials."
    )
    parser.add_argument("--root", default=None, help="repository root (default: repo containing this script)")
    parser.add_argument(
        "--scope",
        choices=("tracked", "workspace", "all"),
        default="tracked",
        help="tracked=git ls-files (default), workspace=walk tree, all=both",
    )
    parser.add_argument(
        "--allowlist",
        default=None,
        help=f"allowlist JSON (default: <root>/{DEFAULT_ALLOWLIST} when present)",
    )
    parser.add_argument("--no-allowlist", action="store_true", help="ignore the allowlist file")
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        help="skip files larger than this many bytes",
    )
    parser.add_argument(
        "--no-local-env",
        action="store_true",
        help="do not compare files against local .env secret values",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument("--quiet", action="store_true", help="only print findings/errors")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    default_root = Path(__file__).resolve().parents[1]
    root = Path(args.root).resolve() if args.root else default_root
    allowlist_path: Path | None
    if args.no_allowlist:
        allowlist_path = None
    elif args.allowlist:
        allowlist_path = Path(args.allowlist)
        if not allowlist_path.is_absolute():
            allowlist_path = root / allowlist_path
    else:
        candidate = root / DEFAULT_ALLOWLIST
        allowlist_path = candidate if candidate.is_file() else None
    try:
        result = scan(
            root,
            scope=args.scope,
            allowlist_path=allowlist_path,
            max_file_bytes=args.max_file_bytes,
            include_local_env_leaks=not args.no_local_env,
        )
    except ValueError as exc:
        print(f"[secret-scan] error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if not args.quiet or not result["ok"]:
            if result["ok"]:
                print(
                    f"[secret-scan] OK: scanned {result['scanned_files']} file(s), "
                    f"0 findings ({result['allowlisted']} allowlisted, scope={result['source']})"
                )
            else:
                print(
                    f"[secret-scan] FAILED: scanned {result['scanned_files']} file(s), "
                    f"{result['finding_count']} finding(s) ({result['allowlisted']} allowlisted, "
                    f"scope={result['source']}):"
                )
                for item in result["findings"]:
                    location = item["path"] if not item["line"] else f"{item['path']}:{item['line']}"
                    print(f"  {location} [{item['rule']}] {item['message']}")
                print(
                    "Fix the credential, use a placeholder/env var, or add a justified allowlist "
                    f"entry to {DEFAULT_ALLOWLIST} / an inline 'secret-scan: ignore' comment."
                )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
