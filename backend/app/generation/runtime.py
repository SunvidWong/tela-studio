"""Generation runtime: wires engine manager, GPU lease bridge, core job store,
scheduler and provider runtime together for the FastAPI app."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from app.core.config import Settings
from app.core.db import Database
from app.core.gpu_devices import gpu_key
from app.core.gpu_lease import GpuLeaseManager
from app.engine.tela_serve import TelaServeManager
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.scheduler import Scheduler, SchedulerConfig

from .engines import EngineManager
from .gpu_bridge import CoreGpuLeaseClient
from .provider_runtime import ProviderRuntime
from .service import GenerationService
from .store import CoreJobStore, init_schema
from .worker import GenerationWorker

logger = logging.getLogger(__name__)


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_flag_optional(name: str) -> bool | None:
    value = os.getenv(name)
    if value is None:
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


_TELA_CONFIG_KEYS = (
    "tela_url",
    "tela_engine_url",
    "tela_api_key",
    "tela_api_key_header",
    "tela_doctor_executable",
    "tela_engine_doctor",
    "tela_allow_legacy_render",
    "tela_enabled",
    "tela_serve_preset",
    "tela_preset",
)


def _tela_config_values(settings: Settings) -> dict[str, object]:
    """Read optional ``TELA_CONFIG`` YAML plus Settings attributes.

    ``Settings`` only models the core fields, so the tela wiring reads its
    own keys from the same YAML file (if present) and from optional attributes
    on the settings object. Environment variables still take precedence.
    """
    values: dict[str, object] = {}
    path = os.getenv("TELA_CONFIG")
    if path:
        try:
            import yaml

            data = yaml.safe_load(Path(path).read_text(encoding="utf8")) or {}
        except Exception:
            data = {}
        if isinstance(data, dict):
            for key in _TELA_CONFIG_KEYS:
                if key in data and data[key] is not None:
                    values[key] = data[key]
            for key in ("url", "engine_url", "api_key", "api_key_header"):
                if key in data and data[key] is not None:
                    values.setdefault(f"tela_{key}", data[key])
            section = data.get("tela")
            if isinstance(section, dict):
                for key, value in section.items():
                    name = f"tela_{key}"
                    if name in _TELA_CONFIG_KEYS and value is not None:
                        values.setdefault(name, value)
    for name in _TELA_CONFIG_KEYS:
        value = getattr(settings, name, None)
        if value is not None and value != "":
            values[name] = value
    return values


def _resolve_serve_preset(
    value: object, data_root: str | os.PathLike[str]
) -> str | None:
    """Resolve the configured ``tela serve`` preset file if it exists."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    path = Path(text).expanduser()
    candidates: list[Path] = []
    if path.is_absolute():
        candidates.append(path)
    else:
        root = Path(data_root)
        candidates.extend(
            [
                root / "config" / "tela-presets" / text,
                root / "tools" / "tela" / "presets" / text,
                root / text,
            ]
        )
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


class GenerationRuntime:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        *,
        tela_url: str | None = None,
        tela_enabled: bool | None = None,
        tela_api_key: str | None = None,
        tela_doctor_executable: str | None = None,
        tela_allow_legacy_render: bool | None = None,
        worker_enabled: bool | None = None,
    ) -> None:
        self.settings = settings
        self.db = database
        self.output_dir: Path = Path(settings.data_root) / "renders"
        self.store = CoreJobStore(database)
        self.queue = JobQueue(self.store, QueuePolicy())
        tela_config = _tela_config_values(settings)
        if tela_enabled is None:
            tela_enabled = _env_flag_optional("TELA_TELA_ENABLED")
        if tela_enabled is None:
            tela_enabled = bool(tela_config.get("tela_enabled", False))
        serve_preset_value = (
            os.getenv("TELA_SERVE_PRESET")
            or os.getenv("TELA_PRESET")
            or tela_config.get("tela_serve_preset")
            or tela_config.get("tela_preset")
        )
        self._tela_serve_preset = _resolve_serve_preset(
            serve_preset_value, settings.data_root
        )
        if serve_preset_value and self._tela_serve_preset is None:
            logger.warning(
                "TELA_SERVE_PRESET/TELA_PRESET %r not found; serve preset attribution disabled",
                serve_preset_value,
            )
        self.engines = EngineManager(
            output_dir=str(self.output_dir),
            tela_url=tela_url,
            tela_enabled=bool(tela_enabled),
            tela_api_key=tela_api_key,
            tela_doctor_executable=tela_doctor_executable,
            tela_allow_legacy_render=tela_allow_legacy_render,
            config=tela_config,
            data_root=settings.data_root,
        )
        self.gpu_manager = GpuLeaseManager()
        self.gpu = CoreGpuLeaseClient(self.gpu_manager, database)
        # Optional local `tela serve` child-process lifecycle manager. It does
        # no I/O until an endpoint explicitly starts it.
        serve_executable = (os.getenv("TELA_SERVE_EXECUTABLE") or "").strip() or None
        self.tela_serve = TelaServeManager(
            executable=serve_executable or self.engines.tela_executable or None,
            on_base_url_change=self.engines.set_tela_base_url,
            data_root=settings.data_root,
        )
        self.gpu.serve_gpu_provider = self._active_serve_gpu_index
        self.scheduler = Scheduler(
            self.queue,
            self.engines.adapters,
            output_dir=self.output_dir,
            gpu=self.gpu,
            config=SchedulerConfig(
                poll_interval=0.02,
                heartbeat_interval=0.5,
                defer_delay=0.5,
            ),
            worker_id="generation-api",
            default_engine="mock",
        )
        self.providers = ProviderRuntime(database, db_path=str(database.path))
        self.worker = GenerationWorker(
            self,
            interval=float(os.getenv("TELA_GENERATION_WORKER_INTERVAL", "0.1")),
        )
        self.worker_enabled = (
            _env_flag("TELA_GENERATION_WORKER", False)
            if worker_enabled is None
            else worker_enabled
        )
        self.service = GenerationService(self)
        # Completion barrier: sidecar is durably written before the job
        # transitions to succeeded / emits job.done (see service.prepare_sidecar).
        self.scheduler.before_complete = self.service.prepare_sidecar
        self._init_lock = threading.Lock()
        self._initialized = False

    def _active_serve_gpu_index(self) -> int | None:
        manager = getattr(self, "tela_serve", None)
        active = getattr(manager, "active_profile", None) if manager is not None else None
        if active is None:
            return None
        return gpu_key(active.gpu_index)

    @property
    def tela_serve_preset(self) -> str | None:
        """Preset used for attribution: the running serve profile wins.

        ``TELA_SERVE_PRESET``/config is only the startup default; when an
        operator starts ``tela serve`` through the manager with another
        preset (or a checkpoint), attribution must follow the actual profile
        rather than the stale startup env value.
        """
        manager = getattr(self, "tela_serve", None)
        if manager is not None:
            active = getattr(manager, "active_profile", None)
            if active is not None:
                if active.preset:
                    return _resolve_serve_preset(
                        active.preset, self.settings.data_root
                    )
                if active.checkpoint:
                    return None
        return self._tela_serve_preset

    @tela_serve_preset.setter
    def tela_serve_preset(self, value: object) -> None:
        self._tela_serve_preset = None if value is None else str(value)

    # -- lifecycle -------------------------------------------------------
    def init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            init_schema(self.db)
            self.output_dir.mkdir(parents=True, exist_ok=True)
            _ = self.providers.ledger  # create provider_call_ledger table eagerly
            self._initialized = True

    def start_worker(self) -> None:
        self.init()
        self.worker.start()

    def stop_worker(self) -> None:
        self.worker.stop()

    def drain_and_stop(self) -> None:
        """Stop the worker and close provider ledger resources."""
        self.stop_worker()
        self.providers.close()

    async def shutdown(self) -> None:
        """Lifespan shutdown: stop the optional tela serve child, then the rest."""
        try:
            await self.tela_serve.stop("shutdown")
        except Exception:
            pass
        self.drain_and_stop()

    # -- engine injection ------------------------------------------------
    def register_engine(self, engine_id: str, adapter, *, type: str = "custom", enabled: bool = True):
        self.init()
        return self.engines.register(engine_id, adapter, type=type, enabled=enabled)

    # -- execution -------------------------------------------------------
    def run_once(self):
        return self.service.run_once()

    def drain(self, max_jobs: int = 100):
        return self.service.drain(max_jobs)
