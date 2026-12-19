"""Training job creation, deterministic execution, state machine and checkpoints."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from . import approvals, datasets
from .adapters import TrainingCancelled, TrainingFailed
from .common import (
    atomic_write_text,
    canonical_hash,
    check_series,
    dumps,
    load_json,
    now_iso,
    safe_component,
)
from .schemas import TERMINAL_JOB_STATUSES, JobConfig, JobStatus
from .serializers import serialize_checkpoint, serialize_job

DEFAULT_CONFIG: dict[str, Any] = {
    "rank": 8,
    "alpha": 16,
    "steps": 100,
    "lr": 0.0001,
    "batch": 1,
    "num_ctx": 8192,
    "epochs": 1,
    "seed": 42,
}


def fetch_job_row(db, job_id: str):
    row = db.execute("SELECT * FROM training_job WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="training_job", id=job_id)
    return row


def fetch_job(db, job_id: str, user: Principal):
    row = fetch_job_row(db, job_id)
    check_series(user, row["series_id"])
    return row


def list_jobs(
    db,
    user: Principal,
    *,
    status: str | None = None,
    dataset_id: str | None = None,
    skill_type: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    query = (
        "SELECT * FROM training_job WHERE "
        "(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))"
    )
    params: list[Any] = [user.series, user.series]
    if status is not None:
        query += " AND status=?"
        params.append(status)
    if dataset_id is not None:
        query += " AND dataset_id=?"
        params.append(dataset_id)
    if skill_type is not None:
        query += " AND skill_type=?"
        params.append(skill_type)
    query += " ORDER BY created_at DESC, id LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    rows = db.execute(query, params).fetchall()
    return [serialize_job(row) for row in rows]


def _normalize_config(raw: JobConfig | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(raw, JobConfig):
        provided = raw.model_dump(exclude_none=True)
    elif isinstance(raw, dict):
        provided = {key: value for key, value in raw.items() if value is not None}
    else:
        provided = {}
    config = dict(DEFAULT_CONFIG)
    config.update(provided)
    if "batch_size" in provided and "batch" not in provided:
        config["batch"] = provided["batch_size"]
    return config


def _normalize_env_lock(raw: Any, adapters, trainer_adapter: str, trainer_version: str) -> dict[str, Any]:
    if isinstance(raw, str):
        text = raw.strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
        return {
            "pip_freeze": [line.strip() for line in text.splitlines() if line.strip()],
            "trainer": trainer_adapter,
            "trainer_version": trainer_version,
        }
    if isinstance(raw, dict):
        return dict(raw)
    provider = getattr(adapters, "trainer", None)
    getter = getattr(provider, "env_lock", None)
    if callable(getter):
        try:
            value = getter()
        except Exception:
            value = None
        if isinstance(value, Mapping):
            return dict(value)
    return {
        "pip_freeze": ["torch==2.9.0", "diffusers==0.36.0", "transformers==4.58.0"],
        "trainer": trainer_adapter,
        "trainer_version": trainer_version,
        "trainer_commit": "0" * 40,
        "cuda": "13.3",
        "python": "3.12.9",
    }


def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        try:
            return asyncio.run(value)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(value)
            finally:
                loop.close()
    return value


def _acquire_gpu_lease(db, adapters, job_id: str, vram_mb: int) -> tuple[str, str]:
    client = getattr(adapters, "gpu_lease", None)
    lease_info: Any = None
    if client is not None:
        acquire = getattr(client, "acquire", None)
        if callable(acquire):
            lease_info = _maybe_await(acquire(job_id, vram_mb=vram_mb, mode="exclusive"))
    if isinstance(lease_info, Mapping):
        token = lease_info.get("lease_token")
        lease_id = lease_info.get("id")
    elif isinstance(lease_info, str):
        token = lease_info
        lease_id = None
    else:
        token = None
        lease_id = None
    if not token:
        token = "gpu_" + hashlib.sha256(f"lease:{job_id}".encode()).hexdigest()[:24]
    if not lease_id:
        lease_id = "glease_" + hashlib.sha256(f"gl:{job_id}".encode()).hexdigest()[:16]
    now = now_iso()
    db.execute(
        "INSERT OR REPLACE INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,state,"
        "lease_token,lease_expires_at,heartbeat_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            lease_id,
            "training",
            job_id,
            int(vram_mb),
            "exclusive",
            0,
            "active",
            token,
            time.time() + 3600,
            now,
            now,
        ),
    )
    return str(lease_id), str(token)


def _release_gpu_lease(db, adapters, token: str | None, lease_id: str | None) -> None:
    if token:
        db.execute("UPDATE gpu_lease SET state='released' WHERE lease_token=?", (token,))
        client = getattr(adapters, "gpu_lease", None)
        release = getattr(client, "release", None)
        if callable(release):
            try:
                _maybe_await(release(token))
            except Exception:
                pass
    elif lease_id:
        db.execute("UPDATE gpu_lease SET state='released' WHERE id=?", (lease_id,))


def _approval_for_job(db, user: Principal, body, dataset, job_id: str, config_hash: str):
    targets = [
        body.dataset_id,
        dataset["name"],
        job_id,
        "training",
        f"dataset:{body.dataset_id}",
        f"job:{job_id}",
        "*",
    ]
    row = None
    if body.approval_request_id:
        row = approvals.require_approval(
            db,
            approval_request_id=body.approval_request_id,
            allowed_types=approvals.JOB_APPROVAL_TYPES,
            targets=targets,
        )
        return row, "approved"
    need = bool(body.require_approval)
    if need:
        row = approvals.require_approval(
            db,
            approval_request_id=None,
            allowed_types=approvals.JOB_APPROVAL_TYPES,
            targets=targets,
            allow_bypass=True,
        )
        if row is None:
            raise Error(
                "approval_required",
                409,
                kind="training",
                dataset_id=body.dataset_id,
                detail="training requires an approved approval_request",
            )
        return row, "approved"
    row = approvals.create_approval(
        db,
        kind="training",
        target=job_id,
        requested_by=user.agent,
        payload={
            "job_id": job_id,
            "dataset_id": body.dataset_id,
            "skill_type": body.skill_type or dataset["kind"],
            "config_hash": config_hash,
            "base_model": body.base_model or body.base_checkpoint,
        },
    )
    return row, "pending"


def create_job(request, db, user: Principal, body) -> dict[str, Any]:
    dataset = datasets.fetch_dataset(db, body.dataset_id, user)
    if (dataset["status"] or "draft") != "frozen":
        raise Error(
            "dataset_not_frozen",
            409,
            dataset_id=body.dataset_id,
            dataset_status=dataset["status"] or "draft",
        )
    if body.gpu.mode != "exclusive":
        raise Error("exclusive_required", 422, fields=["gpu.mode"])
    manifest = load_json(dataset["manifest_json"], {})
    manifest_hash = dataset["manifest_hash"] or (
        manifest.get("manifest_hash") if isinstance(manifest, dict) else None
    )
    if not manifest_hash:
        raise Error("manifest_missing", 409, dataset_id=body.dataset_id)

    adapters = request.app.state.training_adapters
    skill_type = body.skill_type or (dataset["kind"] or "style")
    base_model = body.base_model or body.base_checkpoint
    base_checkpoint = body.base_checkpoint
    configured_name = adapters.trainer_name()
    configured_version = adapters.trainer_version()
    requested_adapter = body.trainer_adapter
    if not requested_adapter or (
        requested_adapter == "fake-trainer" and configured_name != "fake-trainer"
    ):
        trainer_adapter = configured_name
        trainer_version = body.trainer_version or configured_version
    else:
        trainer_adapter = requested_adapter
        trainer_version = body.trainer_version or configured_version
    config = _normalize_config(body.config)
    config_hash = canonical_hash(
        {
            "dataset_manifest_hash": manifest_hash,
            "config": config,
            "base_model": base_model,
            "base_checkpoint": base_checkpoint,
            "trainer_adapter": trainer_adapter,
            "trainer_version": trainer_version,
        }
    )
    env_lock = _normalize_env_lock(
        body.env_lock, adapters, trainer_adapter, trainer_version
    )
    job_id = "trj_" + uuid4().hex
    approval_row, approval_status = _approval_for_job(
        db, user, body, dataset, job_id, config_hash
    )
    now = now_iso()
    budget_json = dumps(body.budget) if body.budget is not None else None
    db.execute(
        "INSERT INTO training_job(id,dataset_id,env_lock,config_json,status,series_id,skill_type,"
        "skill_name,base_model,base_checkpoint,trainer_adapter,trainer_version,config_hash,"
        "manifest_hash,priority,budget_json,progress,current_step,total_steps,loss,approval_id,"
        "approval_status,gpu_mode,vram_mb,checkpoint_count,retry_count,cancel_requested,"
        "created_by,created_at,updated_at,version) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            job_id,
            body.dataset_id,
            dumps(env_lock),
            dumps(config),
            JobStatus.QUEUED.value,
            dataset["series_id"],
            skill_type,
            body.skill_name,
            base_model,
            base_checkpoint,
            trainer_adapter,
            trainer_version,
            config_hash,
            manifest_hash,
            body.priority,
            budget_json,
            0.0,
            0,
            0,
            None,
            approval_row["id"],
            approval_status,
            "exclusive",
            body.gpu.vram_mb,
            0,
            0,
            0,
            user.agent,
            now,
            now,
            1,
        ),
    )
    events.append(
        db,
        "training.queued",
        job_id,
        {
            "job_id": job_id,
            "dataset_id": body.dataset_id,
            "manifest_hash": manifest_hash,
            "skill_type": skill_type,
            "base_model": base_model,
            "trainer_adapter": trainer_adapter,
            "trainer_version": trainer_version,
            "priority": body.priority,
            "config_hash": config_hash,
            "approval_id": approval_row["id"],
            "approval_status": approval_status,
            "created_by": user.agent,
        },
        dataset["series_id"],
    )
    if body.auto_start:
        execute_job(request, db, job_id)
    return serialize_job(fetch_job_row(db, job_id))


def _result_attr(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(name, default)
    return getattr(result, name, default)


def _checkpoint_metadata(db, request, job_id: str, payload: Mapping[str, Any], now: str) -> dict[str, Any]:
    step = payload.get("step")
    path = payload.get("path") or f"training/runs/{job_id}/checkpoints/step_{step}.safetensors"
    sha256 = payload.get("sha256") or canonical_hash(
        {"job_id": job_id, "step": step, "path": path}
    )
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), Mapping) else {}
    placeholder = bool(payload.get("placeholder", True))
    checkpoint_id = "ckpt_" + uuid4().hex
    meta_path = None
    try:
        root = Path(request.app.state.settings.data_root)
        relative = (
            f"training/runs/{safe_component(job_id)}/checkpoints/step_{int(step or 0):04d}.meta.json"
        )
        written = atomic_write_text(
            root,
            relative,
            json.dumps(
                {
                    "checkpoint_id": checkpoint_id,
                    "job_id": job_id,
                    "step": step,
                    "path": path,
                    "sha256": sha256,
                    "metrics": dict(metrics),
                    "placeholder": placeholder,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        meta_path = str(written)
    except Exception:
        meta_path = None
    db.execute(
        "INSERT INTO training_checkpoint(id,job_id,step,epoch,path,sha256,metrics_json,"
        "size_bytes,placeholder,meta_path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            checkpoint_id,
            job_id,
            int(step) if step is not None else None,
            int(payload.get("epoch") or 1),
            str(path),
            str(sha256),
            dumps(dict(metrics)),
            int(payload.get("size_bytes") or 0),
            int(placeholder),
            meta_path,
            now,
        ),
    )
    return {
        "checkpoint_id": checkpoint_id,
        "job_id": job_id,
        "step": step,
        "epoch": int(payload.get("epoch") or 1),
        "path": str(path),
        "sha256": str(sha256),
        "metrics": dict(metrics),
        "size_bytes": int(payload.get("size_bytes") or 0),
        "placeholder": placeholder,
        "meta_path": meta_path,
    }


def execute_job(request, db, job_id: str) -> None:
    adapters = request.app.state.training_adapters
    row = fetch_job_row(db, job_id)
    if (row["status"] or "") != JobStatus.QUEUED.value:
        return
    series_id = row["series_id"]
    config = load_json(row["config_json"], {}) or {}
    job_view = dict(row)
    job_view["config"] = config
    now = now_iso()
    db.execute(
        "UPDATE training_job SET status=?, started_at=?, updated_at=?, progress=0, "
        "current_step=0, error=NULL, error_code=NULL, finished_at=NULL WHERE id=?",
        (JobStatus.RUNNING.value, now, now, job_id),
    )
    events.append(
        db,
        "training.started",
        job_id,
        {
            "job_id": job_id,
            "dataset_id": row["dataset_id"],
            "trainer_adapter": row["trainer_adapter"],
            "gpu_mode": "exclusive",
        },
        series_id,
    )

    token: str | None = None
    lease_id: str | None = None
    try:
        lease_id, token = _acquire_gpu_lease(
            db, adapters, job_id, int(row["vram_mb"] or 80000)
        )
        db.execute(
            "UPDATE training_job SET gpu_lease_id=?, gpu_lease_token=?, gpu_mode='exclusive', "
            "updated_at=? WHERE id=?",
            (lease_id, token, now_iso(), job_id),
        )
        dataset_row = db.execute(
            "SELECT * FROM dataset WHERE id=?", (row["dataset_id"],)
        ).fetchone()
        manifest = load_json(dataset_row["manifest_json"], {}) if dataset_row else {}
        if not isinstance(manifest, dict):
            manifest = {}

        trainer = adapters.trainer
        prepare = getattr(trainer, "prepare", None)
        if callable(prepare):
            prepared = _maybe_await(prepare(job_view, manifest))
        else:
            prepared = {"config": config}
        if not isinstance(prepared, Mapping):
            prepared = {"config": config}

        checkpoint_counter = 0

        def emit(kind: str, payload: Mapping[str, Any]) -> None:
            nonlocal checkpoint_counter
            data = dict(payload or {})
            ts = now_iso()
            if kind == "progress":
                db.execute(
                    "UPDATE training_job SET status=?, progress=?, current_step=?, total_steps=?, "
                    "loss=?, updated_at=? WHERE id=?",
                    (
                        JobStatus.RUNNING.value,
                        float(data.get("progress") or 0.0),
                        int(data.get("step") or 0),
                        int(data.get("total_steps") or 0),
                        float(data.get("loss")) if data.get("loss") is not None else None,
                        ts,
                        job_id,
                    ),
                )
                events.append(
                    db,
                    "training.progress",
                    job_id,
                    {"job_id": job_id, **data},
                    series_id,
                )
            elif kind == "checkpoint":
                checkpoint = _checkpoint_metadata(db, request, job_id, data, ts)
                checkpoint_counter += 1
                db.execute(
                    "UPDATE training_job SET status=?, latest_checkpoint=?, checkpoint_count=?, "
                    "updated_at=? WHERE id=?",
                    (
                        JobStatus.CHECKPOINTING.value,
                        checkpoint["path"],
                        checkpoint_counter,
                        ts,
                        job_id,
                    ),
                )
                events.append(
                    db,
                    "training.checkpoint",
                    job_id,
                    {"job_id": job_id, **checkpoint},
                    series_id,
                )

        run = getattr(trainer, "run", None)
        if not callable(run):
            raise TrainingFailed("invalid_trainer_adapter", detail="trainer has no run()")
        result = _maybe_await(run(job_view, prepared, emit))
        status = str(_result_attr(result, "status", "succeeded") or "succeeded")
        if status != "succeeded":
            raise TrainingFailed(
                "trainer_reported_failure",
                detail=str(_result_attr(result, "error", None) or status),
            )
        metrics = _result_attr(result, "metrics", {}) or {}
        if not isinstance(metrics, dict):
            metrics = {"value": metrics}
        model_sha = _result_attr(result, "model_sha256", None) or hashlib.sha256(
            f"{job_id}:{row['manifest_hash']}:{row['config_hash']}".encode()
        ).hexdigest()
        artifact = _result_attr(result, "artifact", {}) or {}
        result_env_lock = _result_attr(result, "env_lock", None)
        if isinstance(result_env_lock, Mapping):
            existing_env_lock = load_json(row["env_lock"], {})
            if isinstance(existing_env_lock, dict):
                merged_env_lock = {**existing_env_lock, **dict(result_env_lock)}
            else:
                merged_env_lock = dict(result_env_lock)
            env_lock_json = dumps(merged_env_lock)
        else:
            env_lock_json = row["env_lock"]
        finish = now_iso()
        total_checkpoints = db.execute(
            "SELECT COUNT(*) FROM training_checkpoint WHERE job_id=?", (job_id,)
        ).fetchone()[0]
        db.execute(
            "UPDATE training_job SET status=?, progress=100, finished_at=?, updated_at=?, "
            "loss=?, metrics_json=?, result_json=?, model_sha256=?, artifact_json=?, "
            "env_lock=?, checkpoint_count=?, error=NULL, error_code=NULL WHERE id=?",
            (
                JobStatus.SUCCEEDED.value,
                finish,
                finish,
                metrics.get("final_loss"),
                dumps(metrics),
                dumps(
                    {
                        "status": "succeeded",
                        "metrics": metrics,
                        "model_sha256": model_sha,
                        "artifact": artifact,
                        "simulated": bool(metrics.get("simulated")),
                    }
                ),
                model_sha,
                dumps(artifact if isinstance(artifact, dict) else {}),
                env_lock_json,
                int(total_checkpoints),
                job_id,
            ),
        )
        events.append(
            db,
            "training.done",
            job_id,
            {
                "job_id": job_id,
                "status": "succeeded",
                "model_sha256": model_sha,
                "metrics": metrics,
                "checkpoint_count": int(total_checkpoints),
            },
            series_id,
        )
    except TrainingCancelled as exc:
        finish = now_iso()
        db.execute(
            "UPDATE training_job SET status=?, cancel_requested=1, error=?, error_code='cancelled', "
            "finished_at=?, updated_at=? WHERE id=?",
            (JobStatus.CANCELLED.value, exc.detail, finish, finish, job_id),
        )
        events.append(
            db,
            "training.cancelled",
            job_id,
            {"job_id": job_id, "reason": exc.detail, "status": "cancelled"},
            series_id,
        )
    except TrainingFailed as exc:
        finish = now_iso()
        detail = exc.detail or exc.code
        db.execute(
            "UPDATE training_job SET status=?, error=?, error_code=?, finished_at=?, updated_at=? "
            "WHERE id=?",
            (JobStatus.FAILED.value, detail[:500], exc.code, finish, finish, job_id),
        )
        events.append(
            db,
            "training.failed",
            job_id,
            {
                "job_id": job_id,
                "status": "failed",
                "error": detail[:500],
                "error_code": exc.code,
                "step": exc.step,
            },
            series_id,
        )
    except Exception as exc:
        finish = now_iso()
        detail = f"{type(exc).__name__}: {exc}"[:500]
        db.execute(
            "UPDATE training_job SET status=?, error=?, error_code='trainer_error', finished_at=?, "
            "updated_at=? WHERE id=?",
            (JobStatus.FAILED.value, detail, finish, finish, job_id),
        )
        events.append(
            db,
            "training.failed",
            job_id,
            {
                "job_id": job_id,
                "status": "failed",
                "error": detail,
                "error_code": "trainer_error",
            },
            series_id,
        )
    finally:
        _release_gpu_lease(db, adapters, token, lease_id)
        if token:
            db.execute(
                "UPDATE training_job SET gpu_lease_token=NULL, updated_at=? WHERE id=?",
                (now_iso(), job_id),
            )


def cancel_job(request, db, user: Principal, job_id: str, body) -> dict[str, Any]:
    row = fetch_job(db, job_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(row["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    status = row["status"] or "queued"
    if status in {item.value for item in TERMINAL_JOB_STATUSES}:
        raise Error(
            "invalid_state",
            409,
            id=job_id,
            current_status=status,
            detail="job is already in a terminal state",
        )
    now = now_iso()
    reason = body.reason if body is not None else None
    db.execute(
        "UPDATE training_job SET status=?, cancel_requested=1, finished_at=?, updated_at=?, "
        "error=?, error_code='cancelled', version=version+1 WHERE id=?",
        (JobStatus.CANCELLED.value, now, now, reason, job_id),
    )
    adapters = request.app.state.training_adapters
    _release_gpu_lease(db, adapters, row["gpu_lease_token"], row["gpu_lease_id"])
    db.execute(
        "UPDATE training_job SET gpu_lease_token=NULL WHERE id=?", (job_id,)
    )
    events.append(
        db,
        "training.cancelled",
        job_id,
        {
            "job_id": job_id,
            "reason": reason or "cancelled_by_request",
            "status": "cancelled",
            "cancelled_by": user.agent,
        },
        row["series_id"],
    )
    return serialize_job(fetch_job_row(db, job_id))


def retry_job(request, db, user: Principal, job_id: str, body) -> dict[str, Any]:
    row = fetch_job(db, job_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(row["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    status = row["status"] or "queued"
    if status not in (JobStatus.FAILED.value, JobStatus.CANCELLED.value):
        raise Error(
            "invalid_state",
            409,
            id=job_id,
            current_status=status,
            detail="only failed or cancelled jobs can be retried",
        )
    config = load_json(row["config_json"], {}) or {}
    if body is not None and body.config is not None:
        config = _normalize_config(body.config)
    config_hash = canonical_hash(
        {
            "dataset_manifest_hash": row["manifest_hash"],
            "config": config,
            "base_model": row["base_model"],
            "base_checkpoint": row["base_checkpoint"],
            "trainer_adapter": row["trainer_adapter"],
            "trainer_version": row["trainer_version"],
        }
    )
    now = now_iso()
    db.execute(
        "UPDATE training_job SET status=?, config_json=?, config_hash=?, progress=0, "
        "current_step=0, total_steps=0, loss=NULL, metrics_json=NULL, result_json=NULL, "
        "error=NULL, error_code=NULL, started_at=NULL, finished_at=NULL, cancel_requested=0, "
        "retry_count=retry_count+1, updated_at=?, version=version+1 WHERE id=?",
        (JobStatus.QUEUED.value, dumps(config), config_hash, now, job_id),
    )
    events.append(
        db,
        "training.queued",
        job_id,
        {
            "job_id": job_id,
            "dataset_id": row["dataset_id"],
            "resume": True,
            "from_checkpoint": row["latest_checkpoint"],
            "retry_count": int(row["retry_count"] or 0) + 1,
            "resumed_by": user.agent,
        },
        row["series_id"],
    )
    if body is None or body.auto_start:
        execute_job(request, db, job_id)
    return serialize_job(fetch_job_row(db, job_id))


def checkpoints(db, user: Principal, job_id: str) -> list[dict[str, Any]]:
    fetch_job(db, job_id, user)
    rows = db.execute(
        "SELECT * FROM training_checkpoint WHERE job_id=? ORDER BY step, id",
        (job_id,),
    ).fetchall()
    return [serialize_checkpoint(row) for row in rows]
