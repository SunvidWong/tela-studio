"""Tela Studio Training Skill workshop API (W2, plan v4.7 module 17).

Mount it on an app created by ``app.main.create_app``::

    from app.training import include_training_router
    include_training_router(app)

The router carries its own idempotent schema extensions
(``training.migrations.apply``) and default deterministic fake adapters
(``app.state.training_adapters``).  Override individual adapters with
``TrainingAdapters(source_lookup=..., trainer=..., evaluator=..., baker=...)``
or assign ``app.state.training_adapters.trainer`` etc. in tests.
"""

from __future__ import annotations

from .adapters import (
    DEFAULT_EVAL_SEED,
    DEFAULT_HOLDOUT_PROMPTS,
    FakeBaker,
    FakeEvaluator,
    FakeGpuLeaseClient,
    FakeSourceLookup,
    FakeTrainer,
    SourceLookup,
    SourceRecord,
    TrainingAdapters,
    TrainingCancelled,
    TrainingFailed,
    TrainResult,
    normalize_source,
)
from .migrations import apply as apply_training_migrations
from .real_adapters import (
    BakerCommandConfig,
    CommandBakerAdapter,
    CommandEvaluatorAdapter,
    CommandTrainerAdapter,
    CoreTrainingGpuLeaseClient,
    EvaluatorCommandConfig,
    TrainerCommandConfig,
    build_training_adapters,
    load_baker_config,
    load_evaluator_config,
    load_trainer_config,
    resolve_training_modes,
)
from .router import router


def include_training_router(app):
    """Mount the training router and install default fake adapters.

    Idempotent: calling it again on an app that already has the training
    router keeps the existing adapters and does not duplicate routes.
    """

    state = app.state
    if getattr(state, "training_adapters", None) is None:
        state.training_adapters = build_training_adapters(
            getattr(state, "settings", None),
            app=app,
        )
    if not getattr(state, "training_router_mounted", False):
        app.include_router(router)
        state.training_router_mounted = True
    return app


__all__ = [
    "DEFAULT_EVAL_SEED",
    "DEFAULT_HOLDOUT_PROMPTS",
    "BakerCommandConfig",
    "CommandBakerAdapter",
    "CommandEvaluatorAdapter",
    "CommandTrainerAdapter",
    "CoreTrainingGpuLeaseClient",
    "EvaluatorCommandConfig",
    "FakeBaker",
    "FakeEvaluator",
    "FakeGpuLeaseClient",
    "FakeSourceLookup",
    "FakeTrainer",
    "SourceLookup",
    "SourceRecord",
    "TrainResult",
    "TrainerCommandConfig",
    "TrainingAdapters",
    "TrainingCancelled",
    "TrainingFailed",
    "apply_training_migrations",
    "build_training_adapters",
    "include_training_router",
    "load_baker_config",
    "load_evaluator_config",
    "load_trainer_config",
    "normalize_source",
    "resolve_training_modes",
    "router",
]
