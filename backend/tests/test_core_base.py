import re
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import events, guards, idempotency, lease
from app.core.config import Settings, load_settings
from app.core.errors import Error
from app.core.gpu_lease import GpuLeaseManager
from app.core.jobobject import process_tree
from app.core.models import EpisodeCutTracks, GpuLeaseRequest
from app.main import create_app


def test_config(tmp_path, monkeypatch):
    root = tmp_path / "中文 空格"
    cfg = tmp_path / "settings.yaml"
    cfg.write_text("port: 9001\naudio_policy: external_dub", encoding="utf8")
    monkeypatch.setenv("TELA_DATA_ROOT", str(root))
    monkeypatch.setenv("TELA_PORT", "9002")
    settings = load_settings(cfg)
    assert settings.port == 9002 and settings.audio_policy == "external_dub"
    env = guards.build_env(settings.data_root, {})
    assert len(env) >= 19 and all(
        Path(p).is_relative_to(root.resolve())
        for key, p in env.items()
        if key not in guards.NON_PATH_ENV
    )
    assert env["COMFYUI_MODELS"] == "off"
    if sys.platform != "win32":
        assert guards.scan_c_recent()["skipped"]
    assert (
        EpisodeCutTracks(
            expected_version=1,
            tracks=[{"type": "native", "asset_id": "a", "version": 1}],
        )
        .tracks[0]
        .type
        == "native"
    )


def test_guards_layout_matches_windows_env_ps1(tmp_path):
    root = (tmp_path / "P_workbench").resolve()
    env = guards.build_env(root, {})
    env_ps1 = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "env.ps1"
    text = env_ps1.read_text(encoding="utf-8-sig")
    start = text.index("$map = [ordered]@{")
    block = text[start : text.index("\n}", start)]
    path_entries = dict(re.findall(r"'([^']+)'\s*=\s*\(Join-Root \$Root '([^']+)'\)", block))
    scalar_entries = dict(re.findall(r"'([^']+)'\s*=\s*'([^']*)'", block))
    # env.ps1 sets TELA_WORKBENCH_ROOT = $Root (not via Join-Root).
    assert "'TELA_WORKBENCH_ROOT' = $Root" in block
    assert path_entries and scalar_entries["COMFYUI_MODELS"] == "off"
    assert guards.NON_PATH_ENV["COMFYUI_MODELS"] == "off"
    assert env["TELA_WORKBENCH_ROOT"] == str(root)
    for key, relative in path_entries.items():
        normalized = relative.replace("\\", "/")
        assert key in guards.PATHS, key
        assert guards.PATHS[key] == normalized, key
        assert env[key] == str((root / normalized).resolve()), key
    # TMPDIR is a POSIX alias for the same temp directory; every env.ps1 var is covered.
    assert guards.PATHS["TMPDIR"] == guards.PATHS["TMP"] == "temp"
    assert set(env) >= set(path_entries) | {"TELA_WORKBENCH_ROOT"} | set(scalar_entries)
    assert env["TMP"] == str((root / "temp").resolve())
    assert env["TELA_OUTPUT_DIR"] == str((root / "projects" / "tela-output").resolve())
    assert env["TELA_MODELS"] == env["H3_MODELS"] == str((root / "models" / "h3").resolve())
    assert env["TELA_CACHE"] == str((root / "cache" / "tela").resolve())
    assert env["TELA_SPILL_DIR"] == str((root / "cache" / "tela" / "spill").resolve())
    assert env["NODE_COMPILE_CACHE"] == str((root / "cache" / "node-compile-cache").resolve())


def test_windows_env_ps1_strata_defaults():
    env_ps1 = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "env.ps1"
    raw = env_ps1.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1 needs UTF-8 BOM
    text = raw.decode("utf-8-sig")
    start = text.index("$featureMap = [ordered]@{")
    block = text[start : text.index("\n}", start)]
    scalars = dict(re.findall(r"'([^']+)'\s*=\s*'([^']*)'", block))
    # State file resolves from the current user profile; no hard-coded user path.
    state_lines = [
        line for line in block.splitlines()
        if "'TELA_STRATA_STATE_FILE'" in line and not line.lstrip().startswith("#")
    ]
    assert len(state_lines) == 1
    assert "USERPROFILE" in state_lines[0] and ".strata\\data\\state.json" in state_lines[0]
    assert "Users" not in state_lines[0]
    assert scalars["TELA_STRATA_THINK"] == "false"
    assert scalars["TELA_STRATA_TIMEOUT"] == "60"
    # BASE_URL is documented as an explicit opt-in (loopback is the code default),
    # so it must not be assigned by env.ps1.
    active_base = [
        line
        for line in block.splitlines()
        if "TELA_STRATA_BASE_URL" in line and not line.lstrip().startswith("#")
    ]
    assert active_base == []


def test_tree():
    with process_tree([sys.executable, "-c", "import time;time.sleep(60)"]) as proc:
        assert proc.poll() is None
    assert proc.poll() is not None


def test_events_cleanup_respects_retention_argument(client):
    store = client.app.state.db
    with store.write() as db:
        old = events.append(db, "old", "1", {})
        recent = events.append(db, "recent", "2", {})
        db.execute(
            "UPDATE event SET created_at=datetime('now','-10 days') WHERE cursor=?",
            (old,),
        )
        assert events.cleanup(db, retention_days=7) == 1
        rows = db.execute("SELECT cursor FROM event ORDER BY cursor").fetchall()
        assert [row["cursor"] for row in rows] == [recent]
        with pytest.raises(ValueError):
            events.cleanup(db, retention_days=0)


def test_lifespan_event_cleanup_runs_once_at_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_EVENT_RETENTION_DAYS", "7")
    monkeypatch.setenv("TELA_EVENT_CLEANUP_INTERVAL_SEC", "0")
    app = create_app(Settings(data_root=tmp_path / "cleanup-startup"))
    app.state.db.init()
    with app.state.db.write() as db:
        old = events.append(db, "old.event", "1", {})
        db.execute(
            "UPDATE event SET created_at=datetime('now','-10 days') WHERE cursor=?",
            (old,),
        )
        recent = events.append(db, "recent.event", "2", {})
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert app.state.event_cleanup_retention_days == 7
        assert app.state.event_cleanup_interval == 0
        assert app.state.event_cleanup_task is None
        with app.state.db.connect() as db:
            rows = db.execute("SELECT cursor FROM event ORDER BY cursor").fetchall()
        assert [row["cursor"] for row in rows] == [recent]


def test_lifespan_event_cleanup_periodic_and_shutdown_cancels_task(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_EVENT_RETENTION_DAYS", "7")
    monkeypatch.setenv("TELA_EVENT_CLEANUP_INTERVAL_SEC", "0.05")
    app = create_app(Settings(data_root=tmp_path / "cleanup-periodic"))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        task = app.state.event_cleanup_task
        assert task is not None and not task.done()
        with app.state.db.write() as db:
            old = events.append(db, "old.event", "1", {})
            db.execute(
                "UPDATE event SET created_at=datetime('now','-10 days') WHERE cursor=?",
                (old,),
            )
        deadline = time.time() + 2.0
        remaining = 1
        while time.time() < deadline:
            with app.state.db.connect() as db:
                remaining = db.execute(
                    "SELECT COUNT(*) FROM event WHERE type='old.event'"
                ).fetchone()[0]
            if remaining == 0:
                break
            time.sleep(0.01)
        assert remaining == 0
    assert task.done()


def test_lifespan_event_cleanup_failure_does_not_block_startup(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr("app.main.core_events.cleanup", boom)
    app = create_app(Settings(data_root=tmp_path / "cleanup-failure"))
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_database(client):
    store = client.app.state.db
    store.init()
    with pytest.raises(RuntimeError), store.write() as db:
        assert [
            db.execute("pragma " + k).fetchone()[0]
            for k in ("journal_mode", "foreign_keys", "busy_timeout")
        ] == ["wal", 1, 5000]
        events.append(db, "test", "1", {})
        raise RuntimeError()
    assert events.wait_for_event(store, 0, 0.01)["events"] == []
    with store.write() as db:
        cursor = events.append(db, "test", "2", {})
        assert events.append(db, "test", "3", {}) > cursor
    assert events.wait_for_event(store, cursor)["events"][0]["target"] == "3"
    with store.write() as db:
        db.execute("UPDATE event SET created_at='2001-01-01'")
        assert events.cleanup(db) == 2
    with pytest.raises(Error, match="cursor_expired"):
        events.wait_for_event(store, cursor, 0)


def test_replay(client):
    with client.app.state.db.write() as db:
        args = (db, "scope", "key", {"input": 1})
        assert idempotency.execute(*args, lambda: ("ok", 202)) == ("ok", 202)
        assert idempotency.execute(*args, lambda: pytest.fail()) == ("ok", 202)
        with pytest.raises(Error, match="idempotency_conflict"):
            idempotency.execute(db, "scope", "key", {}, lambda: None)


def test_gpu(monkeypatch):
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    m = GpuLeaseManager()

    def take(job, size, mode="shared"):
        return m.acquire(
            GpuLeaseRequest(job_type=job, target="x", vram_mb=size, mode=mode)
        ).lease_token

    r = take("render", 60000)
    with pytest.raises(Error):
        take("tts", 12288)
    t = take("tts", 4000)
    with pytest.raises(Error):
        take("train", 80000, "exclusive")
    with pytest.raises(Error):
        take("tts", 1)
    m.release(t)
    m.release(r)
    train = take("train", 80000, "exclusive")
    with pytest.raises(Error):
        take("tts", 1)
    clock += 50
    m.heartbeat(train)
    clock += 50
    with pytest.raises(Error):
        take("tts", 1)
    clock += 11
    take("tts", 1)
    with pytest.raises(Error):
        m.heartbeat(train)
    with pytest.raises(Error):
        lease.validate(lease.issue(-1), "bad")
