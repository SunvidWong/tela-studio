import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .admin_api import cors_origins, include_admin_router
from .api.routes import router
from .audio_api import include_audio_router
from .comfyui_video import ComfyVideoLeaseKeeper, include_comfyui_video_router
from .core import events as core_events
from .core.config import Settings, load_settings
from .core.db import Database
from .core.errors import install
from .core.frontend import install_frontend
from .core.guards import build_env
from .core.logging_config import configure_file_logging
from .delivery import include_delivery_router
from .face_api import include_face_router
from .generation import GenerationRuntime, generation_router
from .health import include_health_router
from .image_api import include_image_router
from .library import include_library_router
from .library import ops as library_ops
from .pipeline.router import router as pipeline_router
from .production import include_production_router
from .prompts.router import router as prompts_router
from .qa.router import router as qa_router
from .reviews.routes import router as reviews_router
from .reviews.vlm_runner import LazyVlmRunner
from .training import include_training_router

DEFAULT_EVENT_CLEANUP_INTERVAL_SEC = 3600.0
DEFAULT_GPU_HISTORY_INTERVAL_SEC = 0.0
MIN_GPU_HISTORY_INTERVAL_SEC = 10.0
MAX_GPU_HISTORY_INTERVAL_SEC = 3600.0
logger = logging.getLogger("tela.events")


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")) or value < minimum:
        return default
    return value


def _cleanup_events(db, retention_days: int) -> int:
    """Delete expired events in a worker thread; failures never break the app."""
    try:
        with db.write() as conn:
            removed = core_events.cleanup(conn, retention_days=retention_days)
        if removed:
            logger.info("event cleanup removed %s expired event(s)", removed)
        return removed
    except Exception:
        logger.exception("event cleanup failed")
        return 0


async def _run_event_cleanup(db, retention_days: int) -> None:
    try:
        await asyncio.to_thread(_cleanup_events, db, retention_days)
    except asyncio.CancelledError:
        raise
    except Exception:  # pragma: no cover - defensive; _cleanup_events catches
        logger.exception("event cleanup task failed")


async def _event_cleanup_loop(db, retention_days: int, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await _run_event_cleanup(db, retention_days)


async def _sample_gpu_history(app_state, data_root) -> None:
    """Probe the GPU once off the event loop and append a history sample."""
    try:
        await asyncio.to_thread(
            library_ops.gpu_metrics, app_state, data_root=data_root
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # pragma: no cover - defensive; gpu_metrics never raises
        logger.exception("GPU history sampling failed")


async def _gpu_history_loop(app_state, data_root, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await _sample_gpu_history(app_state, data_root)


def create_app(settings: Settings | None = None):
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app):
        build_env(settings.data_root, {})
        logging_state = configure_file_logging(settings.data_root)
        app.state.logging_state = logging_state
        if logging_state.error:
            logger.warning("file logging disabled: %s", logging_state.error)
        app.state.db.init()
        try:
            from .delivery.resolve_bridge_service import (
                recover_interrupted_auto_runs,
            )

            recovered_auto_runs = recover_interrupted_auto_runs(
                app.state.db, settings, force=True
            )
            if recovered_auto_runs:
                logger.info(
                    "marked %s interrupted Resolve bridge auto run(s) from a "
                    "previous process",
                    recovered_auto_runs,
                )
        except Exception:
            logger.exception("Resolve bridge auto run recovery failed")
        try:
            from .audio_api.routes_lipsync import recover_orphaned_lipsync_jobs

            with app.state.db.write() as db:
                recovered_lipsync = recover_orphaned_lipsync_jobs(
                    db, settings, force=True
                )
            if recovered_lipsync:
                logger.info(
                    "marked %s orphaned lip-sync job(s) from a previous process",
                    recovered_lipsync,
                )
        except Exception:
            logger.exception("lipsync orphan recovery failed")
        try:
            from .face_api.service import recover_interrupted_jobs as recover_face_swap_jobs

            with app.state.db.write() as db:
                recovered_face_swap = recover_face_swap_jobs(
                    db, data_root=settings.data_root
                )
            if recovered_face_swap:
                logger.info(
                    "marked %s interrupted face swap job(s) from a previous process",
                    recovered_face_swap,
                )
        except Exception:
            logger.exception("face swap orphan recovery failed")
        try:
            from .comfyui_video.service import (
                recover_interrupted_jobs as recover_comfyui_video_jobs,
            )

            with app.state.db.write() as db:
                recovered_video = recover_comfyui_video_jobs(
                    db, data_root=settings.data_root, state=app.state
                )
            if recovered_video:
                logger.info(
                    "marked %s interrupted ComfyUI video job(s) from a previous process",
                    recovered_video,
                )
        except Exception:
            logger.exception("ComfyUI video orphan recovery failed")
        try:
            recovered = library_ops.recover_interrupted_runs(settings.data_root)
            if recovered:
                logger.info(
                    "marked %s interrupted ops run(s) from a previous process", recovered
                )
        except Exception:
            logger.exception("ops run recovery failed")
        generation = app.state.generation
        generation.init()
        try:
            # Provider discovery performs blocking HTTP probes (Ollama / online
            # endpoints); keep it off the event loop so startup/requests are not
            # blocked by unreachable hosts.
            await asyncio.to_thread(generation.providers.auto_register)
        except Exception:
            # Provider discovery is best-effort: never break app startup.
            logger.exception("provider auto-registration failed")
        if generation.worker_enabled:
            generation.start_worker()
        retention_days = _env_int(
            "TELA_EVENT_RETENTION_DAYS",
            core_events.RETENTION_DAYS,
            minimum=core_events.MIN_RETENTION_DAYS,
        )
        cleanup_interval = _env_float(
            "TELA_EVENT_CLEANUP_INTERVAL_SEC",
            DEFAULT_EVENT_CLEANUP_INTERVAL_SEC,
            minimum=0.0,
        )
        app.state.event_cleanup_retention_days = retention_days
        app.state.event_cleanup_interval = cleanup_interval
        app.state.event_cleanup_task = None
        gpu_history_interval = _env_float(
            "TELA_GPU_HISTORY_INTERVAL_SEC",
            DEFAULT_GPU_HISTORY_INTERVAL_SEC,
            minimum=0.0,
        )
        if gpu_history_interval > 0:
            gpu_history_interval = min(
                MAX_GPU_HISTORY_INTERVAL_SEC,
                max(MIN_GPU_HISTORY_INTERVAL_SEC, gpu_history_interval),
            )
        app.state.gpu_history_interval = gpu_history_interval
        app.state.gpu_history_task = None
        try:
            # Run once at startup (off the event loop), then periodically while
            # the app is alive; interval=0 disables only the periodic task.
            await _run_event_cleanup(app.state.db, retention_days)
            if cleanup_interval > 0:
                app.state.event_cleanup_task = asyncio.create_task(
                    _event_cleanup_loop(app.state.db, retention_days, cleanup_interval),
                    name="tela-event-cleanup",
                )
            if gpu_history_interval > 0:
                app.state.gpu_history_task = asyncio.create_task(
                    _gpu_history_loop(
                        app.state, settings.data_root, gpu_history_interval
                    ),
                    name="tela-gpu-history",
                )
            app.state.comfyui_video_lease_keeper = ComfyVideoLeaseKeeper(app.state)
            app.state.comfyui_video_lease_keeper.start()
            yield
        finally:
            keeper = getattr(app.state, "comfyui_video_lease_keeper", None)
            if keeper is not None:
                keeper.stop()
                app.state.comfyui_video_lease_keeper = None
            task = app.state.event_cleanup_task
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                app.state.event_cleanup_task = None
            gpu_task = app.state.gpu_history_task
            if gpu_task is not None:
                gpu_task.cancel()
                with suppress(asyncio.CancelledError):
                    await gpu_task
                app.state.gpu_history_task = None
            await generation.shutdown()
            logging_state.close()

    app = FastAPI(title="Tela Studio", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = Database(settings.db_path)
    app.state.generation = GenerationRuntime(settings, app.state.db)
    # Review automation defaults: post-render Q1/Q1a/Q2 creation is enabled and
    # can be switched off per app (app.state.reviews_automation_enabled=False
    # or TELA_REVIEWS_AUTOMATION=0). Automatic shadow VLM runs are opt-in
    # (TELA_REVIEWS_AUTO_VLM_SHADOW=1 or an explicitly injected vlm_runner).
    app.state.generation.app_state = app.state
    app.state.reviews_automation_enabled = _env_flag("TELA_REVIEWS_AUTOMATION", True)
    app.state.reviews_auto_vlm_shadow = _env_flag("TELA_REVIEWS_AUTO_VLM_SHADOW", False)
    app.state.vlm_runner = LazyVlmRunner(app.state)
    install(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(os.environ),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )
    # Generation router is mounted before the core router so that its extended
    # /jobs (status filter, cancel, priority) and new /engines, /renders,
    # /providers, /model-routes, /usage endpoints take precedence; core /jobs
    # GET behaviour is preserved by the generation list handler.
    app.include_router(generation_router)
    app.include_router(router)
    include_health_router(app)
    app.include_router(pipeline_router)
    app.include_router(reviews_router)
    app.include_router(prompts_router)
    app.include_router(qa_router)
    # Reviews owns GET /episodes/{ep}/audit-report, so mount delivery after it
    # (include_delivery_router only adds the delivery audit route when free).
    include_delivery_router(app)
    include_audio_router(app)
    include_image_router(app)
    include_face_router(app)
    include_comfyui_video_router(app)
    include_training_router(app)
    include_library_router(app)
    include_admin_router(app)
    include_production_router(app)
    install_frontend(app, data_root=settings.data_root)
    return app


app = create_app()
