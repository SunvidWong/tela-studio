"""Rotating file logging for backend and engine logs."""

from __future__ import annotations

import logging
import logging.handlers
import os
import time

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging_config import (
    DEFAULT_LOG_BACKUP_COUNT,
    DEFAULT_LOG_MAX_BYTES,
    DEFAULT_LOG_RETENTION_DAYS,
    AgePrunedRotatingFileHandler,
    AgePrunedTimedRotatingFileHandler,
    configure_file_logging,
    load_logging_config,
)
from app.engine.tela_serve import LogRing, TelaServeManager, TelaServeProfile
from app.main import create_app


def _clear_log_dir_env(monkeypatch):
    for name in (
        "TELA_LOG_ENABLED",
        "TELA_LOG_DIR",
        "TELA_LOG_LEVEL",
        "TELA_LOG_ROTATION",
        "TELA_LOG_MAX_BYTES",
        "TELA_LOG_BACKUP_COUNT",
        "TELA_LOG_RETENTION_DAYS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_size_rotation_keeps_backup_count_and_removes_handlers(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("TELA_LOG_DIR", str(root / "logs"))
    monkeypatch.setenv("TELA_LOG_MAX_BYTES", "1024")
    monkeypatch.setenv("TELA_LOG_BACKUP_COUNT", "2")
    app_logger = logging.getLogger("app")
    previous_level = app_logger.level
    state = configure_file_logging(root)
    handler = state.handlers[0]
    try:
        assert state.enabled is True and state.error is None
        assert state.backend_path == root / "logs" / "backend" / "app.log"
        assert isinstance(handler, AgePrunedRotatingFileHandler)
        logger = logging.getLogger("app.logging_rotation_test")
        for index in range(12):
            logger.info("%s #%s", "x" * 300, index)
        handler.flush()
        files = sorted(path.name for path in state.backend_path.parent.iterdir())
        assert "app.log" in files
        assert "app.log.1" in files and "app.log.2" in files
        assert "app.log.3" not in files
        assert len([name for name in files if name.startswith("app.log.")]) <= 2
        assert all(
            path.stat().st_size <= 1200 for path in state.backend_path.parent.iterdir()
        )
        assert "app.logging_rotation_test" in state.backend_path.read_text(encoding="utf8")
    finally:
        state.close()
    assert handler not in app_logger.handlers
    assert app_logger.level == previous_level
    assert state.enabled is False


def test_rotating_handler_prunes_old_backups_by_retention_days(tmp_path):
    log_path = tmp_path / "app.log"
    handler = AgePrunedRotatingFileHandler(
        log_path, max_bytes=50, backup_count=2, retention_days=1
    )
    try:
        log_path.write_text("current\n", encoding="utf8")
        old = tmp_path / "app.log.9"
        old.write_text("old", encoding="utf8")
        old_time = time.time() - 10 * 86400
        os.utime(old, (old_time, old_time))
        fresh = tmp_path / "app.log.8"
        fresh.write_text("fresh", encoding="utf8")
        unrelated = tmp_path / "app.log.other"
        unrelated.write_text("keep", encoding="utf8")
        os.utime(unrelated, (old_time, old_time))
        handler.doRollover()
        assert not old.exists()
        assert fresh.exists()
        assert unrelated.exists()
        assert (tmp_path / "app.log.1").exists()
    finally:
        handler.close()


def test_time_mode_rotates_daily(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("TELA_LOG_DIR", str(root / "logs"))
    monkeypatch.setenv("TELA_LOG_ROTATION", "time")
    monkeypatch.setenv("TELA_LOG_BACKUP_COUNT", "3")
    state = configure_file_logging(root)
    handler = state.handlers[0]
    try:
        assert isinstance(handler, AgePrunedTimedRotatingFileHandler)
        logger = logging.getLogger("app.logging_time_test")
        logger.info("before daily rollover")
        handler.doRollover()
        logger.info("after daily rollover")
        handler.flush()
        assert "after daily rollover" in state.backend_path.read_text(encoding="utf8")
        rotated = [
            path
            for path in state.backend_path.parent.iterdir()
            if path.name != "app.log"
        ]
        assert rotated
        assert any("before daily rollover" in path.read_text(encoding="utf8") for path in rotated)
    finally:
        state.close()


def test_disabled_and_invalid_env_fallbacks(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    monkeypatch.setenv("TELA_LOG_ENABLED", "off")
    config = load_logging_config(tmp_path)
    assert config.enabled is False
    state = configure_file_logging(tmp_path)
    assert state.enabled is False and state.handlers == []
    assert not (tmp_path / "logs").exists()

    monkeypatch.setenv("TELA_LOG_ENABLED", "on")
    monkeypatch.setenv("TELA_LOG_ENABLED", "enable")
    assert load_logging_config(tmp_path).enabled is True
    monkeypatch.setenv("TELA_LOG_ROTATION", "bogus")
    monkeypatch.setenv("TELA_LOG_LEVEL", "LOUD")
    monkeypatch.setenv("TELA_LOG_MAX_BYTES", "nope")
    monkeypatch.setenv("TELA_LOG_BACKUP_COUNT", "-5")
    monkeypatch.setenv("TELA_LOG_RETENTION_DAYS", "9999")
    config = load_logging_config(tmp_path)
    assert config.enabled is True
    assert config.mode == "size"
    assert config.level == "INFO"
    assert config.max_bytes == DEFAULT_LOG_MAX_BYTES
    assert config.backup_count == 1
    assert config.retention_days == 365
    assert config.backend_path == tmp_path / "logs" / "backend" / "app.log"
    assert config.engine_path == tmp_path / "logs" / "engine" / "tela-serve.log"
    assert config.ollama_log_dir == tmp_path / "logs" / "ollama"
    assert config.to_dict()["ollama_log_dir"] == str(tmp_path / "logs" / "ollama")
    assert DEFAULT_LOG_BACKUP_COUNT == 5 and DEFAULT_LOG_RETENTION_DAYS == 14


def test_engine_serve_output_written_to_rotating_file(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("TELA_LOG_DIR", str(root / "logs"))
    state = configure_file_logging(root)
    engine_handler = state.handlers[1]
    engine_logger = logging.getLogger("tela.engine.serve")
    assert engine_logger.propagate is False

    class FakeStream:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        async def read(self, size):
            return self._chunks.pop(0) if self._chunks else b""

    class FakeProc:
        def __init__(self, chunks):
            self.stdout = FakeStream(chunks)

    async def run():
        manager = TelaServeManager(
            executable="tela", default_profile=TelaServeProfile(), platform="linux"
        )
        manager._secrets = ("super-secret-token",)
        await manager._read_logs(
            FakeProc([b"[serve] loading model super-", b"secret-token\n", b"ready line\n"])
        )

    try:
        import asyncio

        asyncio.run(run())
        engine_handler.flush()
        text = state.engine_path.read_text(encoding="utf8")
        assert "[serve] loading model ***" in text
        assert "ready line" in text
        assert "super-secret-token" not in text
    finally:
        state.close()
    assert engine_logger.propagate is True


def test_rollover_permission_error_is_suppressed_and_retried(tmp_path, monkeypatch):
    log_path = tmp_path / "app.log"
    handler = AgePrunedRotatingFileHandler(
        log_path, max_bytes=50, backup_count=2, retention_days=1
    )
    logger = logging.getLogger("test.rollover_safe")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    original_rollover = logging.handlers.RotatingFileHandler.doRollover

    def boom(self):
        raise PermissionError("file is held by another process")

    try:
        monkeypatch.setattr(logging.handlers.RotatingFileHandler, "doRollover", boom)
        logger.info("%s", "x" * 80)
        logger.info("%s", "y" * 80)
        handler.flush()
        text = log_path.read_text(encoding="utf8")
        assert "x" * 80 in text and "y" * 80 in text
        assert handler._rollover_retry_after > 0

        monkeypatch.setattr(
            logging.handlers.RotatingFileHandler, "doRollover", original_rollover
        )
        handler._rollover_retry_after = 0.0
        logger.info("%s", "z" * 80)
        handler.flush()
        assert (tmp_path / "app.log.1").exists()
    finally:
        logger.removeHandler(handler)
        handler.close()


def test_log_ring_sink_receives_lines_and_cleanup_on_close():
    seen: list[str] = []
    ring = LogRing(5, sink=seen.append)
    fresh = ring.feed("\x1b[31mone\x1b[0m\ntw")
    assert fresh == ["one"] and seen == ["one"]
    ring.feed("o\n")
    assert seen == ["one", "two"]
    ring.append_line("three\r\n")
    assert seen == ["one", "two", "three"]
    ring.flush()
    assert ring.lines()[-1] == "three"
    assert seen == ["one", "two", "three"]


def test_lifespan_configures_and_closes_backend_file_logging(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    root = tmp_path / "app-root"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        logging.getLogger("app.lifespan_rotation_test").info("hello-rotation-marker")
        state = app.state.logging_state
        assert state.enabled is True
        assert state.backend_path == root / "logs" / "backend" / "app.log"
        assert state.engine_path == root / "logs" / "engine" / "tela-serve.log"
        assert "hello-rotation-marker" in state.backend_path.read_text(encoding="utf8")
    assert app.state.logging_state.enabled is False
    assert app.state.logging_state.handlers == []


def test_lifespan_respects_disabled_file_logging(tmp_path, monkeypatch):
    _clear_log_dir_env(monkeypatch)
    monkeypatch.setenv("TELA_LOG_ENABLED", "off")
    root = tmp_path / "app-root-off"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert app.state.logging_state.enabled is False
        assert not (root / "logs" / "backend" / "app.log").exists()
