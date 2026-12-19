import sys
import time
from pathlib import Path

import pytest

from app.core import events, guards, idempotency, lease
from app.core.config import load_settings
from app.core.errors import Error
from app.core.gpu_lease import GpuLeaseManager
from app.core.jobobject import process_tree
from app.core.models import EpisodeCutTracks, GpuLeaseRequest


def test_config(tmp_path, monkeypatch):
    root = tmp_path / "中文 空格"
    cfg = tmp_path / "settings.yaml"
    cfg.write_text("port: 9001\naudio_policy: external_dub", encoding="utf8")
    monkeypatch.setenv("TELA_DATA_ROOT", str(root))
    monkeypatch.setenv("TELA_PORT", "9002")
    settings = load_settings(cfg)
    assert settings.port == 9002 and settings.audio_policy == "external_dub"
    env = guards.build_env(settings.data_root, {})
    assert len(env) >= 13 and all(
        Path(p).is_relative_to(root.resolve()) for p in env.values()
    )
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


def test_tree():
    with process_tree([sys.executable, "-c", "import time;time.sleep(60)"]) as proc:
        assert proc.poll() is None
    assert proc.poll() is not None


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
