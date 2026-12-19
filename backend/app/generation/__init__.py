"""W2 generation module: engines, render/retake jobs, providers/routes/usage API.

Bridges the core FastAPI app (``job``/``render``/``event`` tables, auth scopes),
the ``app.jobs`` scheduler/queue/GPU gate and the ``app.engine`` /
``app.providers`` adapters without modifying them.
"""
from .engines import EngineManager
from .gpu_bridge import CoreGpuLeaseClient
from .provider_runtime import ProviderRuntime
from .router import router as generation_router
from .runtime import GenerationRuntime
from .service import GenerationService
from .store import CoreJobStore, init_schema, render_dict
from .worker import GenerationWorker

__all__ = [
    "CoreGpuLeaseClient",
    "CoreJobStore",
    "EngineManager",
    "GenerationRuntime",
    "GenerationService",
    "GenerationWorker",
    "ProviderRuntime",
    "generation_router",
    "init_schema",
    "render_dict",
]
