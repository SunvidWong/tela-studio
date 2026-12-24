"""Rotating file logging for the backend and the local tela engine logs.

The FastAPI process and ``tela serve`` child-process logs are persisted under
``<data_root>/logs`` (Windows: ``<TELA_WORKBENCH_ROOT>\\logs``):

* backend / API / uvicorn logs -> ``logs/backend/app.log``
* tela engine serve logs       -> ``logs/engine/tela-serve.log``
* Ollama launcher logs         -> ``logs/ollama/*.log`` (rotated before start
  by ``scripts/windows/rotate-logs.ps1`` using the same ``TELA_LOG_*`` limits,
  because the cmd launcher holds those files open while ``ollama serve`` runs)

Rotation is configured with environment variables (all optional):

``TELA_LOG_ENABLED``           default ``on`` (``off`` disables file handlers)
``TELA_LOG_DIR``               default ``<data_root>/logs``
``TELA_LOG_LEVEL``             default ``INFO``
``TELA_LOG_ROTATION``          ``size`` (default) or ``time`` (daily midnight)
``TELA_LOG_MAX_BYTES``         default ``10485760`` (10 MiB, size mode)
``TELA_LOG_BACKUP_COUNT``      default ``5`` rotated files kept
``TELA_LOG_RETENTION_DAYS``    default ``14`` days; older rotated files pruned

``size`` mode uses :class:`logging.handlers.RotatingFileHandler` semantics
(``app.log`` -> ``app.log.1`` ... ``app.log.N``); ``time`` mode rotates at local
midnight (``app.log.YYYY-MM-DD``). Both prune rotated siblings older than
``TELA_LOG_RETENTION_DAYS`` and keep at most ``TELA_LOG_BACKUP_COUNT`` copies.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_LOG_ENABLED = True
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_LOG_MODE = "size"
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 5
DEFAULT_LOG_RETENTION_DAYS = 14
MIN_LOG_MAX_BYTES = 1024
MAX_LOG_BACKUP_COUNT = 100
MIN_LOG_RETENTION_DAYS = 1
MAX_LOG_RETENTION_DAYS = 365
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
ENGINE_LOG_FORMAT = "%(asctime)s %(message)s"
ENGINE_LOGGER_NAME = "tela.engine.serve"
ROLLOVER_RETRY_SEC = 30.0
# Note: do not add children of loggers that are listed here (e.g.
# ``uvicorn.error`` is reached through ``uvicorn``) or lines would be written
# twice to the same file.
BACKEND_LOGGER_NAMES = ("app", "tela.events", "uvicorn", "uvicorn.access")

_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _env_flag(name: str, default: bool) -> bool:
    """Boolean env parsing consistent with ``TELA_GPU_METRICS``.

    Explicit off values (``0``/``false``/``no``/``off``/``disabled``) disable
    the feature; everything else (including ``1``/``true``/``on``/``enable``)
    enables it. An empty value keeps the default.
    """

    raw = os.getenv(name)
    if raw is None:
        return default
    text = raw.strip().lower()
    if not text:
        return default
    return text not in ("0", "false", "no", "off", "disabled")


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return min(maximum, max(minimum, value))


@dataclass(frozen=True)
class LoggingConfig:
    enabled: bool
    log_root: Path
    level: str
    mode: str
    max_bytes: int
    backup_count: int
    retention_days: int

    @property
    def backend_path(self) -> Path:
        return self.log_root / "backend" / "app.log"

    @property
    def engine_path(self) -> Path:
        return self.log_root / "engine" / "tela-serve.log"

    @property
    def ollama_log_dir(self) -> Path:
        return self.log_root / "ollama"

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "log_root": str(self.log_root),
            "backend_path": str(self.backend_path),
            "engine_path": str(self.engine_path),
            "ollama_log_dir": str(self.ollama_log_dir),
            "level": self.level,
            "mode": self.mode,
            "max_bytes": self.max_bytes,
            "backup_count": self.backup_count,
            "retention_days": self.retention_days,
        }


def load_logging_config(data_root: Path | str) -> LoggingConfig:
    root = Path(data_root).expanduser().resolve()
    raw_dir = (os.getenv("TELA_LOG_DIR") or "").strip()
    log_root = Path(raw_dir).expanduser().resolve() if raw_dir else root / "logs"
    raw_level = (os.getenv("TELA_LOG_LEVEL") or DEFAULT_LOG_LEVEL).strip().upper()
    level = raw_level if raw_level in _LOG_LEVELS else DEFAULT_LOG_LEVEL
    raw_mode = (os.getenv("TELA_LOG_ROTATION") or DEFAULT_LOG_MODE).strip().lower()
    if raw_mode in ("size", "bytes"):
        mode = "size"
    elif raw_mode in ("time", "daily", "day"):
        mode = "time"
    else:
        mode = DEFAULT_LOG_MODE
    return LoggingConfig(
        enabled=_env_flag("TELA_LOG_ENABLED", DEFAULT_LOG_ENABLED),
        log_root=log_root,
        level=level,
        mode=mode,
        max_bytes=_env_int(
            "TELA_LOG_MAX_BYTES",
            DEFAULT_LOG_MAX_BYTES,
            minimum=MIN_LOG_MAX_BYTES,
            maximum=1024 * 1024 * 1024,
        ),
        backup_count=_env_int(
            "TELA_LOG_BACKUP_COUNT",
            DEFAULT_LOG_BACKUP_COUNT,
            minimum=1,
            maximum=MAX_LOG_BACKUP_COUNT,
        ),
        retention_days=_env_int(
            "TELA_LOG_RETENTION_DAYS",
            DEFAULT_LOG_RETENTION_DAYS,
            minimum=MIN_LOG_RETENTION_DAYS,
            maximum=MAX_LOG_RETENTION_DAYS,
        ),
    )


class _AgePruneMixin:
    """Delete rotated siblings older than ``retention_days``."""

    baseFilename: str
    retention_days: int
    _backup_suffix_re: re.Pattern[str]
    _rollover_retry_after: float = 0.0

    def _prune_old_backups(self) -> list[str]:
        retention = int(getattr(self, "retention_days", 0) or 0)
        if retention <= 0:
            return []
        base_path = Path(self.baseFilename)
        base_name = base_path.name
        cutoff = time.time() - retention * 86400
        removed: list[str] = []
        try:
            entries = list(base_path.parent.iterdir())
        except OSError:
            return removed
        for entry in entries:
            if entry.name == base_name or not entry.name.startswith(base_name + "."):
                continue
            suffix = entry.name[len(base_name) + 1 :]
            if not self._backup_suffix_re.fullmatch(suffix):
                continue
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed.append(entry.name)
            except OSError:
                continue
        return removed

    def _rollover_safely(self, rollover: Callable[[], None]) -> None:
        """Run ``doRollover`` without breaking the caller on Windows sharing.

        Multiple processes may hold the same log file open; renaming it then
        raises ``PermissionError`` (``OSError``). Instead of emitting a
        traceback for every log record we keep appending to the current file
        and retry the rollover after ``ROLLOVER_RETRY_SEC`` seconds.
        """

        now = time.monotonic()
        if now < getattr(self, "_rollover_retry_after", 0.0):
            return
        try:
            rollover()
        except OSError:
            self._rollover_retry_after = now + ROLLOVER_RETRY_SEC
            stream = getattr(self, "stream", None)
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # pragma: no cover - defensive
                    pass
            try:
                self.stream = self._open()  # type: ignore[attr-defined]
            except Exception:  # pragma: no cover - defensive
                self.stream = None  # type: ignore[assignment]
            return
        self._rollover_retry_after = 0.0
        self._prune_old_backups()


class AgePrunedRotatingFileHandler(_AgePruneMixin, logging.handlers.RotatingFileHandler):
    """Size-based rotating handler that also prunes copies older than N days."""

    _backup_suffix_re = re.compile(r"\d+")

    def __init__(
        self,
        filename: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
        retention_days: int = DEFAULT_LOG_RETENTION_DAYS,
        encoding: str = "utf-8",
    ) -> None:
        self.retention_days = int(retention_days)
        super().__init__(
            filename,
            maxBytes=int(max_bytes),
            backupCount=int(backup_count),
            encoding=encoding,
            delay=False,
        )
        self._prune_old_backups()

    def doRollover(self) -> None:
        self._rollover_safely(
            lambda: logging.handlers.RotatingFileHandler.doRollover(self)
        )


class AgePrunedTimedRotatingFileHandler(_AgePruneMixin, logging.handlers.TimedRotatingFileHandler):
    """Daily rotating handler that also prunes copies older than N days."""

    _backup_suffix_re = re.compile(r"\d{4}-\d{2}-\d{2}(?:\.\d+)?")

    def __init__(
        self,
        filename: str | os.PathLike[str],
        *,
        when: str = "midnight",
        interval: int = 1,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
        retention_days: int = DEFAULT_LOG_RETENTION_DAYS,
        encoding: str = "utf-8",
    ) -> None:
        self.retention_days = int(retention_days)
        super().__init__(
            filename,
            when=when,
            interval=interval,
            backupCount=int(backup_count),
            encoding=encoding,
            delay=False,
        )
        self._prune_old_backups()

    def doRollover(self) -> None:
        self._rollover_safely(
            lambda: logging.handlers.TimedRotatingFileHandler.doRollover(self)
        )


def build_handler(path: Path, config: LoggingConfig) -> logging.Handler:
    if config.mode == "time":
        return AgePrunedTimedRotatingFileHandler(
            path,
            when="midnight",
            interval=1,
            backup_count=config.backup_count,
            retention_days=config.retention_days,
        )
    return AgePrunedRotatingFileHandler(
        path,
        max_bytes=config.max_bytes,
        backup_count=config.backup_count,
        retention_days=config.retention_days,
    )


@dataclass
class LoggingState:
    enabled: bool = False
    config: LoggingConfig | None = None
    handlers: list[logging.Handler] = field(default_factory=list)
    attachments: list[tuple[logging.Logger, int]] = field(default_factory=list)
    propagations: list[tuple[logging.Logger, bool]] = field(default_factory=list)
    error: str | None = None

    @property
    def log_root(self) -> Path | None:
        return self.config.log_root if self.config is not None else None

    @property
    def backend_path(self) -> Path | None:
        return self.config.backend_path if self.config is not None else None

    @property
    def engine_path(self) -> Path | None:
        return self.config.engine_path if self.config is not None else None

    def close(self) -> None:
        for logger, previous_level in self.attachments:
            for handler in self.handlers:
                if handler in logger.handlers:
                    logger.removeHandler(handler)
            logger.setLevel(previous_level)
        self.attachments.clear()
        for logger, previous_propagate in self.propagations:
            logger.propagate = previous_propagate
        self.propagations.clear()
        for handler in self.handlers:
            try:
                handler.close()
            except Exception:  # pragma: no cover - defensive
                pass
        self.handlers.clear()
        self.enabled = False


def configure_file_logging(data_root: Path | str) -> LoggingState:
    """Attach rotating file handlers for app/API and engine serve logs.

    Never raises: if the log directory cannot be created the app still starts
    and ``LoggingState.error`` records the problem.
    """

    config = load_logging_config(data_root)
    state = LoggingState(enabled=False, config=config)
    if not config.enabled:
        return state
    try:
        config.backend_path.parent.mkdir(parents=True, exist_ok=True)
        config.engine_path.parent.mkdir(parents=True, exist_ok=True)
        level = _LOG_LEVELS[config.level]
        backend_handler = build_handler(config.backend_path, config)
        backend_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        backend_handler.setLevel(level)
        engine_handler = build_handler(config.engine_path, config)
        engine_handler.setFormatter(logging.Formatter(ENGINE_LOG_FORMAT))
        engine_handler.setLevel(level)
        state.handlers = [backend_handler, engine_handler]
        for name in BACKEND_LOGGER_NAMES:
            _attach(state, logging.getLogger(name), backend_handler, level)
        _attach(
            state,
            logging.getLogger(ENGINE_LOGGER_NAME),
            engine_handler,
            level,
            propagate_false=True,
        )
        state.enabled = True
    except Exception as exc:
        state.error = f"{type(exc).__name__}: {exc}"
        state.close()
    return state


def _attach(
    state: LoggingState,
    target: logging.Logger,
    handler: logging.Handler,
    level: int,
    *,
    propagate_false: bool = False,
) -> None:
    previous_level = target.level
    state.attachments.append((target, previous_level))
    if propagate_false:
        state.propagations.append((target, target.propagate))
        target.propagate = False
    target.addHandler(handler)
    if target.getEffectiveLevel() > level:
        target.setLevel(level)
