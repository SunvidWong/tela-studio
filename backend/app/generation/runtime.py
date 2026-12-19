"""Generation runtime: wires engine manager, GPU lease bridge, core job store,
scheduler and provider runtime together for the FastAPI app."""
from __future__ import annotations

import os
import threading
from pathlib import Path

from app.core.config import Settings
from app.core.db import Database
from app.core.gpu_lease import GpuLeaseManager
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.scheduler import Scheduler, SchedulerConfig

from .engines import EngineManager
from .gpu_bridge import CoreGpuLeaseClient
from .provider_runtime import ProviderRuntime
from .service import GenerationService
from .store import CoreJobStore, init_schema
from .worker import GenerationWorker


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


class GenerationRuntime:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        *,
        tela_url: str | None = None,
        tela_enabled: bool | None = None,
        worker_enabled: bool | None = None,
    ) -> None:
        self.settings = settings
        self.db = database
        self.output_dir: Path = Path(settings.data_root) / "renders"
        self.store = CoreJobStore(database)
        self.queue = JobQueue(self.store, QueuePolicy())
        self.engines = EngineManager(
            output_dir=str(self.output_dir),
            tela_url=tela_url
            or os.getenv("TELA_ENGINE_URL", "http://127.0.0.1:8080"),
            tela_enabled=_env_flag("TELA_TELA_ENABLED", False)
            if tela_enabled is None
            else tela_enabled,
        )
        self.gpu_manager = GpuLeaseManager()
        self.gpu = CoreGpuLeaseClient(self.gpu_manager, database)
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

    # -- engine injection ------------------------------------------------
    def register_engine(self, engine_id: str, adapter, *, type: str = "custom", enabled: bool = True):
        self.init()
        return self.engines.register(engine_id, adapter, type=type, enabled=enabled)

    # -- execution -------------------------------------------------------
    def run_once(self):
        return self.service.run_once()

    def drain(self, max_jobs: int = 100):
        return self.service.drain(max_jobs)
