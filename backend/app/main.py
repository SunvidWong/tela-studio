import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .admin_api import cors_origins, include_admin_router
from .api.routes import router
from .audio_api import include_audio_router
from .delivery import include_delivery_router
from .library import include_library_router
from .reviews.routes import router as reviews_router
from .reviews.vlm_runner import LazyVlmRunner
from .training import include_training_router
from .core.config import Settings, load_settings
from .core.db import Database
from .core.errors import install
from .core.guards import build_env
from .generation import GenerationRuntime, generation_router
from .pipeline.router import router as pipeline_router
from .production import include_production_router


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def create_app(settings: Settings | None = None):
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app):
        build_env(settings.data_root, {})
        app.state.db.init()
        generation = app.state.generation
        generation.init()
        if generation.worker_enabled:
            generation.start_worker()
        try:
            yield
        finally:
            generation.drain_and_stop()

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
    app.include_router(pipeline_router)
    app.include_router(reviews_router)
    # Reviews owns GET /episodes/{ep}/audit-report, so mount delivery after it
    # (include_delivery_router only adds the delivery audit route when free).
    include_delivery_router(app)
    include_audio_router(app)
    include_training_router(app)
    include_library_router(app)
    include_admin_router(app)
    include_production_router(app)
    return app


app = create_app()
