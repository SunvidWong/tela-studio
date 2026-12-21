"""Response serializers with fixed schemas and secret redaction."""

from __future__ import annotations

from typing import Any

from .common import load_json, redact


def _get(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _bool(value: Any) -> bool:
    return bool(value)


def _tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        parsed = load_json(value, None)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        text = value.strip()
        return [text] if text else []
    return [str(value)]


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        parsed = load_json(value, None)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        text = value.strip()
        return [text] if text else []
    return [str(value)]


def serialize_item(row: Any) -> dict[str, Any]:
    data = dict(row)
    meta = load_json(data.get("source_meta_json"), {})
    return {
        "id": data.get("id"),
        "dataset_id": data.get("dataset_id"),
        "source_type": data.get("source_type"),
        "source_id": data.get("source_id"),
        "source_review_id": data.get("source_review_id"),
        "path": data.get("path"),
        "sha256": data.get("sha256"),
        "split": data.get("split") or ("val" if _bool(data.get("negative")) else "train"),
        "negative": _bool(data.get("negative")),
        "status": data.get("status") or ("eval_only" if _bool(data.get("negative")) else "accepted"),
        "caption": data.get("caption"),
        "tags": _tags(data.get("tags_json")),
        "license": data.get("license"),
        "consent": redact(load_json(data.get("consent_json"), None)),
        "approved_by": data.get("approved_by"),
        "source_meta": redact(meta if isinstance(meta, dict) else {}),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def serialize_dataset(row: Any, items: list[Any] | None = None) -> dict[str, Any]:
    data = dict(row)
    item_views = [serialize_item(item) for item in items] if items is not None else None
    if item_views is not None:
        item_count = len(item_views)
        train_count = sum(1 for item in item_views if item["split"] == "train" and not item["negative"])
        val_count = sum(1 for item in item_views if item["split"] == "val")
        negative_count = sum(1 for item in item_views if item["negative"])
    else:
        item_count = int(data.get("item_count") or 0)
        train_count = int(data.get("train_count") or 0)
        val_count = int(data.get("val_count") or 0)
        negative_count = int(data.get("negative_count") or 0)
    manifest = load_json(data.get("manifest_json"), None)
    view = {
        "id": data.get("id"),
        "dataset_id": data.get("id"),
        "name": data.get("name"),
        "series_id": data.get("series_id"),
        "kind": data.get("kind"),
        "type": data.get("kind"),
        "description": data.get("description") or "",
        "license": data.get("license"),
        "consent": redact(load_json(data.get("consent_json"), None)),
        "status": data.get("status") or "draft",
        "version": int(data.get("version") or 1),
        "item_count": item_count,
        "train_count": train_count,
        "val_count": val_count,
        "negative_count": negative_count,
        "manifest_hash": data.get("manifest_hash"),
        "manifest_path": data.get("manifest_path"),
        "frozen_at": data.get("frozen_at"),
        "manifest": manifest if data.get("status") == "frozen" and isinstance(manifest, dict) else None,
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    if item_views is not None:
        view["items"] = item_views
    return view


def serialize_job(row: Any) -> dict[str, Any]:
    data = dict(row)
    config = load_json(data.get("config_json"), {})
    env_lock = load_json(data.get("env_lock"), None)
    if env_lock is None and data.get("env_lock"):
        env_lock = {"raw": str(data.get("env_lock"))}
    metrics = load_json(data.get("metrics_json"), {})
    result = load_json(data.get("result_json"), {})
    artifact = load_json(data.get("artifact_json"), {})
    budget = load_json(data.get("budget_json"), None)
    return {
        "id": data.get("id"),
        "job_id": data.get("id"),
        "dataset_id": data.get("dataset_id"),
        "manifest_hash": data.get("manifest_hash"),
        "series_id": data.get("series_id"),
        "skill_type": data.get("skill_type"),
        "skill_name": data.get("skill_name"),
        "base_model": data.get("base_model"),
        "base_checkpoint": data.get("base_checkpoint"),
        "trainer_adapter": data.get("trainer_adapter"),
        "trainer_version": data.get("trainer_version"),
        "env_lock": redact(env_lock if env_lock is not None else {}),
        "config": redact(config if isinstance(config, dict) else {}),
        "config_hash": data.get("config_hash"),
        "priority": int(data.get("priority") or 0),
        "budget": redact(budget),
        "status": data.get("status") or "queued",
        "progress": float(data.get("progress") or 0.0),
        "current_step": int(data.get("current_step") or 0),
        "total_steps": int(data.get("total_steps") or 0),
        "loss": data.get("loss"),
        "metrics": redact(metrics if isinstance(metrics, dict) else {}),
        "result": redact(result if isinstance(result, dict) else {}),
        "model_sha256": data.get("model_sha256"),
        "artifact": redact(artifact if isinstance(artifact, dict) else {}),
        "error": data.get("error"),
        "error_code": data.get("error_code"),
        "gpu": {
            "mode": data.get("gpu_mode") or "exclusive",
            "vram_mb": data.get("vram_mb"),
            "lease_id": data.get("gpu_lease_id"),
            "lease_token": data.get("gpu_lease_token"),
            "leased": bool(data.get("gpu_lease_token")),
        },
        "approval_id": data.get("approval_id"),
        "approval_status": data.get("approval_status"),
        "latest_checkpoint": data.get("latest_checkpoint"),
        "checkpoint_count": int(data.get("checkpoint_count") or 0),
        "retry_count": int(data.get("retry_count") or 0),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "updated_at": data.get("updated_at"),
        "version": int(data.get("version") or 1),
    }


def serialize_checkpoint(row: Any) -> dict[str, Any]:
    data = dict(row)
    metrics = load_json(data.get("metrics_json"), {})
    return {
        "id": data.get("id"),
        "job_id": data.get("job_id"),
        "step": data.get("step"),
        "epoch": data.get("epoch"),
        "path": data.get("path"),
        "sha256": data.get("sha256"),
        "metrics": metrics if isinstance(metrics, dict) else {},
        "size_bytes": int(data.get("size_bytes") or 0),
        "placeholder": _bool(data.get("placeholder", 1)),
        "meta_path": data.get("meta_path"),
        "created_at": data.get("created_at"),
    }


def serialize_eval(row: Any) -> dict[str, Any]:
    data = dict(row)
    doc = load_json(data.get("metrics_json"), {})
    if not isinstance(doc, dict):
        doc = {}
    if isinstance(doc.get("metrics"), dict):
        metrics = dict(doc["metrics"])
        thresholds = doc.get("thresholds") or load_json(data.get("threshold_json"), {})
        ab = doc.get("ab_blind_review") or {}
        evaluator = doc.get("evaluator") or {}
        baseline = doc.get("baseline_metrics")
        baseline_cmp = doc.get("baseline_comparison")
    else:
        metrics = doc
        thresholds = load_json(data.get("threshold_json"), {})
        ab = {
            "required": bool(metrics.get("ab_blind_review_required", True)),
            "blind": True,
            "completed": bool(metrics.get("ab_blind_review_completed", False)),
        }
        evaluator = {}
        baseline = None
        baseline_cmp = None
    raw_evaluator = data.get("evaluator")
    if not evaluator:
        parsed = load_json(raw_evaluator, None)
        if isinstance(parsed, dict):
            evaluator = parsed
        elif raw_evaluator:
            evaluator = {"name": str(raw_evaluator)}
    evaluator_extra = {
        key: evaluator[key]
        for key in (
            "evaluation_grade",
            "quality_judgement",
            "structural_only",
            "structural_promote_override",
            "vlm_judge",
            "method",
            "paired_comparison",
            "minimum_samples",
            "legacy_promote_override",
            "legacy_only",
            "fake_promote_allowed",
            "fake_only",
            "sample_provenance",
        )
        if key in evaluator
    }
    evaluator = {
        "name": evaluator.get("name") or "fake-independent-evaluator",
        "version": evaluator.get("version") or "0.1.0-fake",
        "independent": bool(evaluator.get("independent", True)),
        "self_evaluated": bool(evaluator.get("self_evaluated", False)),
        "command": bool(evaluator.get("command", False)),
        **evaluator_extra,
    }
    eval_set = load_json(data.get("eval_set_json"), [])
    if not isinstance(eval_set, list):
        eval_set = []
    thresholds_met = all(
        isinstance(metrics.get(key), (int, float)) and float(metrics.get(key, 0)) >= float(value)
        for key, value in (thresholds or {}).items()
    )
    evaluation_grade = str(
        metrics.get("evaluation_grade")
        or evaluator.get("evaluation_grade")
        or doc.get("evaluation_grade")
        or "quality"
    ).strip().lower()
    structural_promote_override = bool(
        metrics.get("structural_promote_override")
        or evaluator.get("structural_promote_override")
    )
    legacy_promote_override = bool(
        metrics.get("legacy_promote_override")
        or evaluator.get("legacy_promote_override")
    )
    fake_promote_allowed = bool(
        metrics.get("fake_promote_allowed")
        or evaluator.get("fake_promote_allowed")
    )
    if evaluation_grade == "structural" and not structural_promote_override:
        thresholds_met = False
    if evaluation_grade == "legacy" and not legacy_promote_override:
        thresholds_met = False
    if evaluation_grade == "fake" and not fake_promote_allowed:
        thresholds_met = False
    if thresholds_met and isinstance(baseline_cmp, dict):
        for key in (
            "style_consistency",
            "character_consistency",
            "qa_pass_rate",
            "quality_mean_score",
            "quality_win_rate",
        ):
            entry = baseline_cmp.get(key)
            if isinstance(entry, dict) and not entry.get("beats", True):
                thresholds_met = False
    verdict = data.get("verdict") or ("pass" if thresholds_met else "fail")
    sample_count_raw = metrics.get("sample_count")
    if (
        isinstance(sample_count_raw, (int, float))
        and not isinstance(sample_count_raw, bool)
    ):
        sample_count = int(sample_count_raw)
    else:
        sample_count = len(eval_set)
    return {
        "id": data.get("id"),
        "job_id": data.get("job_id"),
        "skill_id": data.get("skill_id"),
        "eval_set": eval_set,
        "eval_set_hash": data.get("eval_set_hash"),
        "sample_count": sample_count,
        "seed": data.get("seed"),
        "metrics": metrics,
        "thresholds": thresholds if isinstance(thresholds, dict) else {},
        "thresholds_met": thresholds_met,
        "verdict": verdict,
        "ab_blind_review": {
            "required": bool(ab.get("required", True)),
            "blind": bool(ab.get("blind", True)),
            "completed": bool(ab.get("completed", False)),
            "flag": True,
            "reviewer": ab.get("reviewer"),
        },
        "ab_blind_review_required": bool(ab.get("required", True)),
        "ab_blind_review_completed": bool(ab.get("completed", False)),
        "evaluator": evaluator,
        "evaluation_grade": evaluation_grade,
        "structural_only": evaluation_grade == "structural",
        "structural_promote_override": structural_promote_override,
        "legacy_only": evaluation_grade == "legacy",
        "legacy_promote_override": legacy_promote_override,
        "fake_only": evaluation_grade == "fake" and not fake_promote_allowed,
        "fake_promote_allowed": fake_promote_allowed,
        "self_evaluated": False,
        "baseline_metrics": baseline if isinstance(baseline, dict) else None,
        "baseline_comparison": baseline_cmp if isinstance(baseline_cmp, dict) else None,
        "sample_path": data.get("sample_path"),
        "reviewer": data.get("reviewer"),
        "status": data.get("status") or "completed",
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
    }


def serialize_skill(
    row: Any,
    *,
    eval_row: Any | None = None,
    trigger_conflict: bool | None = None,
    dataset_manifest_hash: str | None = None,
) -> dict[str, Any]:
    data = dict(row)
    baked = load_json(data.get("baked_json"), None)
    last_metrics = load_json(data.get("last_eval_metrics_json"), None)
    eval_view = serialize_eval(eval_row) if eval_row is not None else None
    last_eval = (
        {
            "id": eval_view["id"],
            "verdict": eval_view["verdict"],
            "metrics": eval_view["metrics"],
            "thresholds_met": eval_view["thresholds_met"],
            "seed": eval_view["seed"],
            "ab_blind_review": eval_view["ab_blind_review"],
        }
        if eval_view is not None
        else (
            {
                "id": data.get("last_eval_id"),
                "verdict": "pass" if last_metrics else None,
                "metrics": last_metrics if isinstance(last_metrics, dict) else None,
            }
            if data.get("last_eval_id") or last_metrics
            else None
        )
    )
    model_card = {
        "name": data.get("name"),
        "semver": data.get("semver"),
        "kind": data.get("kind") or "lora",
        "base_model": data.get("base_model"),
        "trigger_word": data.get("trigger_word"),
        "recommended_strength": data.get("recommended_strength"),
        "compatible_engine_versions": _string_list(data.get("compatible_engine_versions_json")),
        "known_failures": _string_list(data.get("known_failures_json")),
        "prohibited_uses": _string_list(data.get("prohibited_uses_json")),
        "tags": _string_list(data.get("tags_json")),
        "license": data.get("license"),
        "dataset_id": data.get("dataset_id"),
        "dataset_manifest_hash": dataset_manifest_hash,
        "training_job_id": data.get("training_job_id"),
        "config_hash": data.get("config_hash"),
        "model_sha256": data.get("model_sha256"),
        "eval_summary": last_eval,
        "approval_id": data.get("approval_id"),
        "promoted_by": data.get("promoted_by"),
        "promoted_at": data.get("promoted_at"),
        "status": data.get("status") or "draft",
    }
    return {
        "id": data.get("id"),
        "skill_id": data.get("id"),
        "name": data.get("name"),
        "kind": data.get("kind") or "lora",
        "base_model": data.get("base_model"),
        "training_job_id": data.get("training_job_id"),
        "job_id": data.get("training_job_id"),
        "dataset_id": data.get("dataset_id"),
        "config_hash": data.get("config_hash"),
        "model_sha256": data.get("model_sha256"),
        "semver": data.get("semver"),
        "trigger_word": data.get("trigger_word"),
        "trigger_word_conflict": bool(trigger_conflict) if trigger_conflict is not None else False,
        "recommended_strength": data.get("recommended_strength"),
        "compatible_engine_versions": _string_list(data.get("compatible_engine_versions_json")),
        "known_failures": _string_list(data.get("known_failures_json")),
        "prohibited_uses": _string_list(data.get("prohibited_uses_json")),
        "tags": _string_list(data.get("tags_json")),
        "license": data.get("license"),
        "status": data.get("status") or "draft",
        "series_id": data.get("series_id"),
        "last_eval_id": data.get("last_eval_id"),
        "last_eval": last_eval,
        "approval_id": data.get("approval_id"),
        "promoted_by": data.get("promoted_by"),
        "promoted_at": data.get("promoted_at"),
        "baked": baked if isinstance(baked, dict) else None,
        "retired_at": data.get("retired_at"),
        "retire_reason": data.get("retire_reason"),
        "notes": data.get("notes"),
        "model_card": model_card,
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "version": int(data.get("version") or 1),
    }


def serialize_bake(row: Any) -> dict[str, Any]:
    data = dict(row)
    metadata = load_json(data.get("metadata_json"), {})
    command = load_json(data.get("command_json"), [])
    path = data.get("checkpoint_path")
    return {
        "id": data.get("id"),
        "skill_id": data.get("skill_id"),
        "kind": data.get("kind") or "baked_checkpoint",
        "quant": data.get("quant"),
        "base_checkpoint": data.get("base_checkpoint"),
        "lora_sha256": data.get("lora_sha256"),
        "model_sha256": data.get("model_sha256"),
        "path": path,
        "checkpoint_path": path,
        "baked_checkpoint": path,
        "command": command if isinstance(command, list) else [],
        "placeholder": _bool(data.get("placeholder", 1)),
        "planned": bool(
            (metadata.get("dry_run") if isinstance(metadata, dict) else False)
            or (data.get("kind") == "bake_plan")
        ),
        "metadata": redact(metadata if isinstance(metadata, dict) else {}),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
    }
