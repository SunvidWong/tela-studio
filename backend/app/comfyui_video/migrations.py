"""Idempotent schema additions owned by the ComfyUI video generation API."""

from __future__ import annotations

SCHEMA_VERSION = "0001_comfyui_video_job"

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS comfyui_video_job (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        template TEXT NOT NULL,
        comfy_prompt_id TEXT,
        model TEXT,
        prompt TEXT,
        seed INTEGER,
        width INTEGER,
        height INTEGER,
        segments INTEGER,
        fps REAL,
        duration_seconds REAL,
        input_image_asset_id TEXT,
        input_image_name TEXT,
        params_json TEXT,
        request_json TEXT,
        workflow_json TEXT,
        progress_json TEXT,
        output_json TEXT,
        result_json TEXT,
        error_json TEXT,
        gpu_lease_id TEXT,
        gpu_lease_token TEXT,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        created_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        submitted_at TEXT,
        finished_at TEXT,
        duration_ms REAL
    )
    """,
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS comfyui_video_job_created_idx ON comfyui_video_job(created_at)",
    "CREATE INDEX IF NOT EXISTS comfyui_video_job_status_idx ON comfyui_video_job(status)",
    "CREATE INDEX IF NOT EXISTS comfyui_video_job_prompt_idx ON comfyui_video_job(comfy_prompt_id)",
    "CREATE INDEX IF NOT EXISTS comfyui_video_job_lease_idx ON comfyui_video_job(gpu_lease_id)",
)


def apply(db) -> None:
    """Create video generation tables/indexes; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    for statement in INDEXES:
        db.execute(statement)


__all__ = ["SCHEMA_VERSION", "apply"]
