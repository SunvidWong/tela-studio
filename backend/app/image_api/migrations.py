"""Idempotent schema additions owned by the ComfyUI image generation API."""

from __future__ import annotations

SCHEMA_VERSION = "0001_image_job"

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS image_job (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        preset TEXT NOT NULL,
        workflow_name TEXT,
        comfy_prompt_id TEXT,
        checkpoint TEXT,
        lora_name TEXT,
        lora_weight REAL,
        positive_prompt TEXT,
        negative_prompt TEXT,
        width INTEGER,
        height INTEGER,
        steps INTEGER,
        cfg REAL,
        sampler TEXT,
        scheduler TEXT,
        seed INTEGER,
        batch_size INTEGER,
        upscale_json TEXT,
        postprocess_json TEXT,
        request_json TEXT,
        workflow_json TEXT,
        result_json TEXT,
        images_json TEXT,
        error_json TEXT,
        submitted_ts REAL,
        created_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        finished_at TEXT,
        duration_ms REAL
    )
    """,
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS image_job_created_idx ON image_job(created_at)",
    "CREATE INDEX IF NOT EXISTS image_job_status_idx ON image_job(status)",
    "CREATE INDEX IF NOT EXISTS image_job_prompt_idx ON image_job(comfy_prompt_id)",
)


def apply(db) -> None:
    """Create image generation tables/indexes; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    for statement in INDEXES:
        db.execute(statement)


__all__ = ["SCHEMA_VERSION", "apply"]
