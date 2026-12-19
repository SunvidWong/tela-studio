from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api.routes import router
from .reviews.routes import router as reviews_router
from .core.config import Settings, load_settings
from .core.db import Database
from .core.errors import install
from .core.guards import build_env
from .pipeline.router import router as pipeline_router


def create_app(settings: Settings | None = None):
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app):
        build_env(settings.data_root, {})
        app.state.db.init()
        yield

    app = FastAPI(title="Tela Studio", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = Database(settings.db_path)
    install(app)
    app.include_router(router)
    app.include_router(pipeline_router)
    app.include_router(reviews_router)
    return app


app = create_app()
