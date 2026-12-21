"""Evaluation, skill registration, promote/bake/retire and external export."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from . import approvals, datasets, jobs
from .adapters import (
    DEFAULT_EVAL_SEED,
    DEFAULT_HOLDOUT_PROMPTS,
    FakeEvaluator,
    FakeTrainer,
    TrainingCancelled,
    TrainingFailed,
)
from .common import (
    atomic_write_text,
    canonical_hash,
    check_series,
    dumps,
    has_scope,
    load_json,
    now_iso,
    redact,
)
from .quality import (
    QUALITY_COUNT_KEYS,
    has_quality_metrics,
    quality_thresholds,
)
from .schemas import JobStatus, SkillStatus
from .serializers import (
    serialize_bake,
    serialize_eval,
    serialize_skill,
)

SCORE_KEYS = (
    "style_consistency",
    "character_consistency",
    "qa_pass_rate",
    "fail_recall",
)


def fetch_skill_row(db, skill_id: str):
    row = db.execute("SELECT * FROM skill WHERE id=?", (skill_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="skill", id=skill_id)
    return row


def fetch_skill(db, skill_id: str, user: Principal):
    row = fetch_skill_row(db, skill_id)
    check_series(user, row["series_id"])
    return row


def _trigger_conflict(db, trigger_word: str, exclude_skill_id: str | None = None) -> dict[str, Any] | None:
    word = str(trigger_word or "").strip().lower()
    if not word:
        return None
    query = "SELECT id,name,status FROM skill WHERE lower(trigger_word)=? AND COALESCE(status,'draft')!='retired'"
    params: list[Any] = [word]
    if exclude_skill_id:
        query += " AND id!=?"
        params.append(exclude_skill_id)
    row = db.execute(query + " LIMIT 1", params).fetchone()
    if row is not None:
        return {
            "type": "skill",
            "skill_id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "message": "trigger_word already used by another active skill",
        }
    columns = {r[1] for r in db.execute("PRAGMA table_info(series)")}
    if "style_lora" in columns:
        series_row = db.execute(
            "SELECT id,name,style_lora FROM series WHERE lower(COALESCE(style_lora,''))=? LIMIT 1",
            (word,),
        ).fetchone()
        if series_row is not None:
            return {
                "type": "series",
                "series_id": series_row["id"],
                "name": series_row["name"],
                "trigger_word": series_row["style_lora"],
                "message": "trigger_word conflicts with an existing series style LoRA",
            }
    return None


def _latest_eval_for_skill(db, skill_row):
    skill_id = skill_row["id"]
    job_id = skill_row["training_job_id"]
    if job_id:
        return db.execute(
            "SELECT * FROM training_eval WHERE skill_id=? OR job_id=? "
            "ORDER BY CASE WHEN skill_id=? THEN 0 ELSE 1 END, created_at DESC, id DESC LIMIT 1",
            (skill_id, job_id, skill_id),
        ).fetchone()
    return db.execute(
        "SELECT * FROM training_eval WHERE skill_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
        (skill_id,),
    ).fetchone()


def _skill_view(db, row) -> dict[str, Any]:
    eval_row = _latest_eval_for_skill(db, row)
    conflict = _trigger_conflict(db, row["trigger_word"], exclude_skill_id=row["id"])
    manifest_hash = None
    if row["dataset_id"]:
        dataset_row = db.execute(
            "SELECT manifest_hash FROM dataset WHERE id=?", (row["dataset_id"],)
        ).fetchone()
        if dataset_row is not None:
            manifest_hash = dataset_row["manifest_hash"]
    return serialize_skill(
        row,
        eval_row=eval_row,
        trigger_conflict=conflict is not None,
        dataset_manifest_hash=manifest_hash,
    )


def list_skills(
    db,
    user: Principal,
    *,
    status: str | None = None,
    kind: str | None = None,
    trigger_word: str | None = None,
) -> list[dict[str, Any]]:
    query = (
        "SELECT * FROM skill WHERE "
        "(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))"
    )
    params: list[Any] = [user.series, user.series]
    if status is not None:
        query += " AND status=?"
        params.append(status)
    if kind is not None:
        query += " AND kind=?"
        params.append(kind)
    if trigger_word is not None:
        query += " AND lower(trigger_word)=?"
        params.append(trigger_word.strip().lower())
    query += " ORDER BY created_at DESC, id"
    rows = db.execute(query, params).fetchall()
    return [_skill_view(db, row) for row in rows]


def get_skill(db, user: Principal, skill_id: str) -> dict[str, Any]:
    row = fetch_skill(db, skill_id, user)
    return _skill_view(db, row)


def _evaluator_info(adapters, raw: Any) -> dict[str, Any]:
    evaluator = getattr(adapters, "evaluator", None)
    info = {"name": "fake-independent-evaluator", "version": "0.1.0-fake"}
    if isinstance(raw, Mapping):
        for key in (
            "name",
            "version",
            "independent",
            "self_evaluated",
            "command",
            "evaluation_grade",
            "quality_judgement",
            "structural_only",
            "structural_promote_override",
            "vlm_judge",
            "method",
            "paired_comparison",
            "minimum_samples",
            "legacy_promote_override",
            "sample_provenance",
        ):
            if key in raw:
                info[key] = raw[key]
    info["name"] = str(
        info.get("name")
        or getattr(evaluator, "name", None)
        or "fake-independent-evaluator"
    )
    info["version"] = str(
        info.get("version") or getattr(evaluator, "version", None) or "0.1.0-fake"
    )
    info["independent"] = True
    info["self_evaluated"] = False
    return info


def _normalize_eval_payload(raw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(raw, Mapping):
        data = dict(raw)
    elif hasattr(raw, "__dict__"):
        data = dict(raw.__dict__)
    else:
        data = {}
    nested = data.get("metrics")
    source = dict(nested) if isinstance(nested, Mapping) else data
    metrics: dict[str, Any] = {}
    for key in SCORE_KEYS:
        value = source.get(key, 0.0)
        try:
            metrics[key] = float(value)
        except (TypeError, ValueError):
            metrics[key] = 0.0
    evaluator_raw = data.get("evaluator") if isinstance(data.get("evaluator"), Mapping) else {}
    for key in ("sample_count", "seed", "eval_set_hash"):
        value = data.get(key, source.get(key))
        if value is not None:
            metrics[key] = value
    for key in (
        "evaluation_grade",
        "quality_judgement",
        "structural_only",
        "structural_promote_override",
        "legacy_promote_override",
    ):
        value = data.get(key, source.get(key))
        if value is not None:
            metrics[key] = value
    structural_raw = data.get("structural_metrics", source.get("structural_metrics"))
    if isinstance(structural_raw, Mapping):
        structural_metrics: dict[str, float] = {}
        for key, value in structural_raw.items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number == number and number not in (float("inf"), float("-inf")):
                structural_metrics[str(key)] = number
        if structural_metrics:
            metrics["structural_metrics"] = structural_metrics
    for key, value in source.items():
        name = str(key)
        if (
            not name.startswith("quality_")
            or name == "quality_judgement"
            or isinstance(value, bool)
        ):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number != number or number in (float("inf"), float("-inf")):
            continue
        if name in QUALITY_COUNT_KEYS and number.is_integer():
            metrics[name] = int(number)
        else:
            metrics[name] = number
    paired = data.get("paired_comparison", source.get("paired_comparison"))
    if isinstance(paired, bool):
        metrics["paired_comparison"] = paired
    for meta_key in (
        "quality_sample_provenance",
        "quality_samples_manifest_sha256",
    ):
        if meta_key not in source and meta_key not in data:
            continue
        value = source.get(meta_key, data.get(meta_key))
        if value is None or isinstance(value, str):
            metrics[meta_key] = value
    image_shas = source.get("quality_image_sha256s", data.get("quality_image_sha256s"))
    if isinstance(image_shas, list):
        metrics["quality_image_sha256s"] = image_shas
    legacy_override = data.get(
        "legacy_promote_override", source.get("legacy_promote_override")
    )
    if isinstance(legacy_override, bool):
        metrics["legacy_promote_override"] = legacy_override
    metrics["ab_blind_review_required"] = bool(
        source.get("ab_blind_review_required", True)
    )
    metrics["ab_blind_review_completed"] = bool(
        source.get("ab_blind_review_completed", False)
    )
    metrics["self_evaluated"] = False
    return metrics, dict(evaluator_raw)


def run_eval(request, db, user: Principal, job_id: str, body) -> dict[str, Any]:
    job_row = jobs.fetch_job(db, job_id, user)
    if (job_row["status"] or "") != JobStatus.SUCCEEDED.value:
        raise Error(
            "job_not_succeeded",
            409,
            job_id=job_id,
            current_status=job_row["status"],
        )
    adapters = request.app.state.training_adapters
    evaluator = getattr(adapters, "evaluator", None)
    if evaluator is None:
        raise Error("evaluator_unavailable", 503)
    if evaluator is getattr(adapters, "trainer", None):
        raise Error("self_evaluation_forbidden", 409, job_id=job_id)
    eval_set = list(body.eval_set) if body.eval_set is not None else list(DEFAULT_HOLDOUT_PROMPTS)
    seed = int(body.seed) if body.seed is not None else DEFAULT_EVAL_SEED
    eval_set_hash = canonical_hash({"eval_set": eval_set, "seed": seed})
    skill_row = None
    if body.skill_id:
        skill_row = fetch_skill(db, body.skill_id, user)
        if skill_row["training_job_id"] and skill_row["training_job_id"] != job_id:
            raise Error(
                "skill_job_mismatch",
                409,
                skill_id=body.skill_id,
                skill_job_id=skill_row["training_job_id"],
                job_id=job_id,
            )
    sample_pairs_raw = getattr(body, "sample_pairs", None)
    sample_pairs: list[dict[str, Any]] | None = None
    if sample_pairs_raw:
        sample_pairs = [
            pair.model_dump(mode="json") if hasattr(pair, "model_dump") else dict(pair)
            for pair in sample_pairs_raw
        ]
    context = {
        "job_id": job_id,
        "eval_set": eval_set,
        "sample_count": len(eval_set),
        "seed": seed,
        "eval_set_hash": eval_set_hash,
        "baseline_metrics": body.baseline_metrics,
        "skill_id": body.skill_id,
        "trigger_word": (
            skill_row["trigger_word"] if skill_row is not None else None
        ),
        "sample_pairs": sample_pairs,
        "samples_manifest": getattr(body, "samples_manifest", None),
    }
    job_view = dict(job_row)
    try:
        if callable(evaluator) and not hasattr(evaluator, "evaluate"):
            raw_result = jobs._maybe_await(evaluator(job_view, context))
        elif hasattr(evaluator, "evaluate"):
            raw_result = jobs._maybe_await(evaluator.evaluate(job_view, context))
        else:
            raise Error("evaluator_unavailable", 503)
    except TrainingCancelled as exc:
        raise Error("evaluator_cancelled", 409, detail=exc.detail[:300]) from exc
    except TrainingFailed as exc:
        status = 503 if exc.code.endswith(("not_configured", "unavailable")) else 502
        raise Error(exc.code, status, detail=exc.detail[:300]) from exc
    metrics, evaluator_raw = _normalize_eval_payload(raw_result)
    metrics["seed"] = seed
    quality_mode = has_quality_metrics(metrics)
    if quality_mode and isinstance(metrics.get("quality_sample_count"), int):
        metrics["sample_count"] = metrics["quality_sample_count"]
    elif quality_mode and isinstance(metrics.get("quality_sample_count"), float):
        metrics["sample_count"] = int(metrics["quality_sample_count"])
    else:
        metrics["sample_count"] = len(eval_set)
    metrics["eval_set_hash"] = eval_set_hash
    evaluator_info = _evaluator_info(adapters, evaluator_raw)
    if evaluator_info["name"] == str(job_row["trainer_adapter"] or ""):
        raise Error("self_evaluation_forbidden", 409, job_id=job_id)
    explicit_grade = str(
        metrics.get("evaluation_grade")
        or evaluator_info.get("evaluation_grade")
        or ""
    ).strip().lower()
    if explicit_grade:
        evaluation_grade = explicit_grade
    else:
        evaluation_grade = "quality" if quality_mode else "legacy"
    if evaluation_grade == "quality" and not quality_mode:
        raise Error(
            "evaluator_invalid_output",
            502,
            detail=(
                "evaluation_grade=quality requires quality_* metrics and paired "
                "comparison evidence"
            ),
        )
    structural_promote_override = bool(
        metrics.get("structural_promote_override")
        or evaluator_info.get("structural_promote_override")
    )
    legacy_promote_override = bool(
        metrics.get("legacy_promote_override")
        or evaluator_info.get("legacy_promote_override")
        or str(os.getenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE") or "")
        .strip()
        .lower()
        in ("1", "true", "yes", "on")
    )
    fake_promote_allowed = bool(
        evaluation_grade == "fake"
        and isinstance(adapters.trainer, FakeTrainer)
        and isinstance(evaluator, FakeEvaluator)
        and str(job_row["trainer_adapter"] or "").startswith("fake")
    )
    metrics["evaluation_grade"] = evaluation_grade
    metrics["quality_judgement"] = bool(
        metrics.get(
            "quality_judgement",
            evaluation_grade not in ("structural", "legacy", "fake"),
        )
    )
    metrics["structural_only"] = evaluation_grade == "structural"
    metrics["legacy_only"] = evaluation_grade == "legacy"
    metrics["fake_only"] = evaluation_grade == "fake" and not fake_promote_allowed
    metrics["fake_promote_allowed"] = fake_promote_allowed
    if evaluation_grade == "structural":
        metrics["structural_promote_override"] = structural_promote_override
    if evaluation_grade == "legacy":
        metrics["legacy_promote_override"] = legacy_promote_override
    evaluator_info["evaluation_grade"] = evaluation_grade
    evaluator_info["quality_judgement"] = metrics["quality_judgement"]
    evaluator_info["structural_only"] = metrics["structural_only"]
    evaluator_info["structural_promote_override"] = structural_promote_override
    evaluator_info["legacy_only"] = metrics["legacy_only"]
    evaluator_info["legacy_promote_override"] = legacy_promote_override
    evaluator_info["fake_only"] = metrics["fake_only"]
    evaluator_info["fake_promote_allowed"] = fake_promote_allowed

    if quality_mode:
        try:
            thresholds = quality_thresholds(adapters)
        except ValueError as exc:
            raise Error("quality_config_invalid", 500, detail=str(exc)) from exc
    else:
        thresholds = {
            str(key): float(value)
            for key, value in (getattr(adapters, "thresholds", {}) or {}).items()
            if key in SCORE_KEYS
        }
    baseline_cmp = None
    baseline_ok = True
    if body.baseline_metrics:
        baseline_cmp = {}
        if quality_mode:
            compare_keys = [
                key
                for key in body.baseline_metrics
                if key in metrics and str(key).startswith("quality_")
            ]
            required_beat = ("quality_mean_score", "quality_win_rate")
        else:
            compare_keys = [
                key for key in SCORE_KEYS if key in body.baseline_metrics
            ]
            required_beat = (
                "style_consistency",
                "character_consistency",
                "qa_pass_rate",
            )
        for key in compare_keys:
            baseline = float(body.baseline_metrics[key])
            value = float(metrics.get(key, 0.0))
            beats = value > baseline
            baseline_cmp[key] = {
                "baseline": baseline,
                "value": value,
                "delta": round(value - baseline, 6),
                "beats": beats,
            }
            if key in required_beat and not beats:
                baseline_ok = False
    numeric_thresholds_met = baseline_ok and all(
        float(metrics.get(key, 0.0)) >= value for key, value in thresholds.items()
    )
    if evaluation_grade == "structural":
        grade_allows_pass = structural_promote_override
    elif evaluation_grade == "legacy":
        grade_allows_pass = legacy_promote_override
    elif evaluation_grade == "fake":
        grade_allows_pass = fake_promote_allowed
    else:
        grade_allows_pass = True
    thresholds_met = numeric_thresholds_met and grade_allows_pass
    ab = {
        "required": bool(body.blind_review),
        "blind": True,
        "completed": False,
        "flag": True,
        "reviewer": body.reviewer,
    }
    if evaluation_grade == "structural" and not structural_promote_override:
        verdict = "structural_only"
    elif evaluation_grade == "legacy" and not legacy_promote_override:
        verdict = "legacy_only"
    elif evaluation_grade == "fake" and not fake_promote_allowed:
        verdict = "fake_only"
    else:
        verdict = "pass" if thresholds_met else "fail"
    eval_id = "trev_" + uuid4().hex
    now = now_iso()
    sample_path = None
    try:
        root = Path(request.app.state.settings.data_root)
        relative = f"training/evals/{eval_id}/samples.json"
        written = atomic_write_text(
            root,
            relative,
            json.dumps(
                {
                    "eval_id": eval_id,
                    "job_id": job_id,
                    "seed": seed,
                    "eval_set_hash": eval_set_hash,
                    "metrics": metrics,
                    "verdict": verdict,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        sample_path = str(written)
    except Exception:
        sample_path = None
    doc = {
        "metrics": metrics,
        "thresholds": thresholds,
        "ab_blind_review": ab,
        "evaluator": evaluator_info,
        "evaluation_grade": evaluation_grade,
        "baseline_metrics": body.baseline_metrics,
        "baseline_comparison": baseline_cmp,
    }
    db.execute(
        "INSERT INTO training_eval(id,job_id,skill_id,eval_set_json,eval_set_hash,seed,"
        "metrics_json,threshold_json,verdict,sample_path,reviewer,evaluator,status,"
        "created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            eval_id,
            job_id,
            body.skill_id,
            dumps(eval_set),
            eval_set_hash,
            seed,
            dumps(doc),
            dumps(thresholds),
            verdict,
            sample_path,
            body.reviewer or evaluator_info["name"],
            dumps(evaluator_info),
            "completed",
            user.agent,
            now,
        ),
    )
    if skill_row is not None:
        new_status = skill_row["status"] or "draft"
        if thresholds_met and new_status == SkillStatus.DRAFT.value:
            new_status = SkillStatus.EVALUATED.value
        db.execute(
            "UPDATE skill SET training_job_id=COALESCE(training_job_id, ?), last_eval_id=?, "
            "last_eval_metrics_json=?, status=?, updated_at=?, version=version+1 WHERE id=?",
            (
                job_id,
                eval_id,
                dumps(metrics),
                new_status,
                now,
                skill_row["id"],
            ),
        )
    events.append(
        db,
        "training.evaluated",
        job_id,
        {
            "eval_id": eval_id,
            "job_id": job_id,
            "skill_id": body.skill_id,
            "seed": seed,
            "eval_set_hash": eval_set_hash,
            "sample_count": len(eval_set),
            "verdict": verdict,
            "thresholds_met": thresholds_met,
            "evaluation_grade": evaluation_grade,
            "structural_promote_override": structural_promote_override,
            "metrics": metrics,
            "evaluator": evaluator_info,
            "evaluated_by": user.agent,
        },
        job_row["series_id"],
    )
    row = db.execute("SELECT * FROM training_eval WHERE id=?", (eval_id,)).fetchone()
    return serialize_eval(row)


def create_skill(db, user: Principal, body) -> dict[str, Any]:
    job_row = None
    if body.training_job_id:
        job_row = jobs.fetch_job(db, body.training_job_id, user)
    dataset_row = None
    dataset_id = body.dataset_id or (job_row["dataset_id"] if job_row is not None else None)
    if dataset_id:
        dataset_row = datasets.fetch_dataset(db, dataset_id, user)
        if job_row is not None and job_row["dataset_id"] != dataset_id:
            raise Error(
                "dataset_job_mismatch",
                409,
                skill_dataset_id=dataset_id,
                job_dataset_id=job_row["dataset_id"],
            )
    series_id = None
    if dataset_row is not None:
        series_id = dataset_row["series_id"]
    elif job_row is not None:
        series_id = job_row["series_id"]
    if series_id is not None:
        check_series(user, series_id)
    conflict = _trigger_conflict(db, body.trigger_word)
    if conflict is not None:
        raise Error(
            "trigger_word_conflict",
            409,
            trigger_word=body.trigger_word,
            conflict=conflict,
        )
    duplicate = db.execute(
        "SELECT id FROM skill WHERE lower(name)=lower(?) AND semver=? LIMIT 1",
        (body.name, body.semver),
    ).fetchone()
    if duplicate is not None:
        raise Error(
            "skill_version_conflict",
            409,
            name=body.name,
            semver=body.semver,
            existing_skill_id=duplicate["id"],
        )
    base_model = (
        body.base_model
        or (job_row["base_model"] if job_row is not None else None)
        or "unknown"
    )
    config_hash = (
        body.config_hash
        or (job_row["config_hash"] if job_row is not None else None)
        or hashlib.sha256(
            f"{base_model}:{body.name}:{body.semver}:{body.kind.value}".encode()
        ).hexdigest()
    )
    model_sha256 = (
        body.model_sha256
        or (job_row["model_sha256"] if job_row is not None else None)
        or hashlib.sha256(
            f"{base_model}:{body.name}:{body.semver}:{config_hash}".encode()
        ).hexdigest()
    )
    license_name = body.license or (
        dataset_row["license"] if dataset_row is not None else None
    ) or "unspecified"
    status = body.status.value
    eval_row = None
    if body.eval_id:
        eval_row = db.execute(
            "SELECT * FROM training_eval WHERE id=?", (body.eval_id,)
        ).fetchone()
        if eval_row is None:
            raise Error("not_found", 404, resource="training_eval", id=body.eval_id)
        if body.training_job_id and eval_row["job_id"] != body.training_job_id:
            raise Error(
                "eval_job_mismatch",
                409,
                eval_id=body.eval_id,
                eval_job_id=eval_row["job_id"],
                training_job_id=body.training_job_id,
            )
    elif job_row is not None:
        eval_row = db.execute(
            "SELECT * FROM training_eval WHERE job_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (job_row["id"],),
        ).fetchone()
    eval_passes = False
    if eval_row is not None:
        eval_view = serialize_eval(eval_row)
        eval_passes = bool(eval_view["thresholds_met"])
    if status == SkillStatus.EVALUATED.value and not eval_passes:
        if eval_row is None:
            raise Error(
                "evaluation_required",
                409,
                training_job_id=body.training_job_id,
                detail="cannot create an evaluated skill without a passing holdout evaluation",
            )
        raise Error(
            "evaluation_below_threshold",
            409,
            eval_id=eval_row["id"],
            metrics=serialize_eval(eval_row)["metrics"],
        )
    skill_id = "skl_" + uuid4().hex
    now = now_iso()
    compatible_json = dumps(body.compatible_engine_versions or [])
    last_metrics = serialize_eval(eval_row)["metrics"] if eval_row is not None else None
    db.execute(
        "INSERT INTO skill(id,name,semver,training_job_id,trigger_word,recommended_strength,"
        "compatible_engine_versions,status,dataset_id,kind,base_model,config_hash,model_sha256,"
        "known_failures_json,prohibited_uses_json,compatible_engine_versions_json,license,"
        "series_id,last_eval_id,last_eval_metrics_json,notes,created_by,created_at,updated_at,"
        "version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            skill_id,
            body.name,
            body.semver,
            body.training_job_id,
            body.trigger_word,
            float(body.recommended_strength),
            compatible_json,
            status,
            dataset_id,
            body.kind.value,
            base_model,
            config_hash,
            model_sha256,
            dumps(body.known_failures or []),
            dumps(body.prohibited_uses or []),
            compatible_json,
            license_name,
            series_id,
            eval_row["id"] if eval_row is not None else None,
            dumps(last_metrics) if last_metrics is not None else None,
            body.notes,
            user.agent,
            now,
            now,
            1,
        ),
    )
    events.append(
        db,
        "skill.created",
        skill_id,
        {
            "skill_id": skill_id,
            "name": body.name,
            "semver": body.semver,
            "kind": body.kind.value,
            "trigger_word": body.trigger_word,
            "training_job_id": body.training_job_id,
            "dataset_id": dataset_id,
            "status": status,
            "created_by": user.agent,
        },
        series_id,
    )
    row = fetch_skill_row(db, skill_id)
    return _skill_view(db, row)


def patch_skill(db, user: Principal, skill_id: str, body) -> dict[str, Any]:
    """Update skill metadata without touching status/eval/promote fields."""

    skill = fetch_skill(db, skill_id, user)
    current_version = int(skill["version"] or 1)
    if body.expected_version is not None and body.expected_version != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    fields = set(body.model_fields_set) - {"expected_version"}
    assignments: list[str] = []
    params: list[Any] = []
    changed: list[str] = []
    if "trigger_word" in fields:
        conflict = _trigger_conflict(
            db, body.trigger_word, exclude_skill_id=skill_id
        )
        if conflict is not None:
            raise Error(
                "trigger_word_conflict",
                409,
                skill_id=skill_id,
                trigger_word=body.trigger_word,
                conflict=conflict,
            )
        assignments.append("trigger_word=?")
        params.append(body.trigger_word)
        changed.append("trigger_word")
    if "recommended_strength" in fields:
        assignments.append("recommended_strength=?")
        params.append(float(body.recommended_strength))
        changed.append("recommended_strength")
    if "compatible_engine_versions" in fields:
        encoded = dumps(list(body.compatible_engine_versions or []))
        assignments.extend(
            ["compatible_engine_versions=?", "compatible_engine_versions_json=?"]
        )
        params.extend([encoded, encoded])
        changed.append("compatible_engine_versions")
    if "known_failures" in fields:
        assignments.append("known_failures_json=?")
        params.append(dumps(list(body.known_failures or [])))
        changed.append("known_failures")
    if "prohibited_uses" in fields:
        assignments.append("prohibited_uses_json=?")
        params.append(dumps(list(body.prohibited_uses or [])))
        changed.append("prohibited_uses")
    if "notes" in fields:
        assignments.append("notes=?")
        params.append(body.notes)
        changed.append("notes")
    if "tags" in fields:
        assignments.append("tags_json=?")
        params.append(dumps(list(body.tags or [])))
        changed.append("tags")
    if "license" in fields:
        assignments.append("license=?")
        params.append(body.license)
        changed.append("license")
    now = now_iso()
    assignments.extend(["updated_at=?", "version=COALESCE(version,1)+1"])
    params.extend([now, skill_id])
    db.execute(
        f"UPDATE skill SET {', '.join(assignments)} WHERE id=?", params
    )
    events.append(
        db,
        "skill.updated",
        skill_id,
        {
            "skill_id": skill_id,
            "changed": sorted(changed),
            "trigger_word": body.trigger_word if "trigger_word" in fields else None,
            "updated_by": user.agent,
            "agent": user.agent,
        },
        skill["series_id"],
    )
    return _skill_view(db, fetch_skill_row(db, skill_id))


def promote(request, db, user: Principal, skill_id: str, body) -> dict[str, Any]:
    skill = fetch_skill(db, skill_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(skill["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    status = skill["status"] or "draft"
    if status == SkillStatus.PROMOTED.value:
        raise Error("already_promoted", 409, id=skill_id, current_status=status)
    if status == SkillStatus.RETIRED.value:
        raise Error("invalid_state", 409, id=skill_id, current_status=status)
    eval_row = _latest_eval_for_skill(db, skill)
    if eval_row is None:
        raise Error(
            "evaluation_required",
            409,
            skill_id=skill_id,
            training_job_id=skill["training_job_id"],
            detail="promote requires a completed holdout evaluation",
        )
    eval_view = serialize_eval(eval_row)
    eval_metrics = eval_view.get("metrics") or {}
    eval_grade = str(
        eval_view.get("evaluation_grade")
        or eval_metrics.get("evaluation_grade")
        or (eval_view.get("evaluator") or {}).get("evaluation_grade")
        or "quality"
    ).strip().lower()
    structural_override = bool(
        eval_view.get("structural_promote_override")
        or eval_metrics.get("structural_promote_override")
    )
    legacy_override = bool(
        eval_view.get("legacy_promote_override")
        or eval_metrics.get("legacy_promote_override")
    )
    fake_promote_allowed = bool(
        eval_view.get("fake_promote_allowed")
        or eval_metrics.get("fake_promote_allowed")
    )
    if eval_grade == "structural" and not structural_override:
        raise Error(
            "evaluation_structural_only",
            409,
            eval_id=eval_row["id"],
            evaluation_grade="structural",
            detail=(
                "structural evaluator output cannot satisfy the quality promotion gate; "
                "run a quality evaluator or explicitly set "
                "TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE=1 for smoke runs"
            ),
        )
    if eval_grade == "legacy" and not legacy_override:
        raise Error(
            "evaluation_legacy_only",
            409,
            eval_id=eval_row["id"],
            evaluation_grade="legacy",
            detail=(
                "legacy evaluator output without quality_* evidence cannot satisfy "
                "the promotion gate; use the quality evaluator or explicitly set "
                "TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1 for smoke runs"
            ),
        )
    if eval_grade == "fake" and not fake_promote_allowed:
        raise Error(
            "evaluation_fake_only",
            409,
            eval_id=eval_row["id"],
            evaluation_grade="fake",
            detail=(
                "FakeEvaluator output cannot satisfy the promotion gate for a "
                "non-mock training job; configure a command quality evaluator"
            ),
        )
    if not eval_view["thresholds_met"] or eval_view["verdict"] != "pass":
        raise Error(
            "evaluation_below_threshold",
            409,
            eval_id=eval_row["id"],
            metrics=eval_view["metrics"],
            thresholds=eval_view["thresholds"],
            baseline_comparison=eval_view["baseline_comparison"],
        )
    conflict = _trigger_conflict(db, skill["trigger_word"], exclude_skill_id=skill_id)
    if conflict is not None:
        raise Error(
            "trigger_word_conflict",
            409,
            skill_id=skill_id,
            trigger_word=skill["trigger_word"],
            conflict=conflict,
        )
    targets = [
        skill_id,
        skill["name"],
        skill["training_job_id"],
        skill["dataset_id"],
        f"skill:{skill_id}",
        f"job:{skill['training_job_id']}",
        "*",
    ]
    approval_row = None
    explicit = body.approval_request_id if body is not None else None
    if explicit:
        approval_row = approvals.require_approval(
            db,
            approval_request_id=explicit,
            allowed_types=approvals.PROMOTE_APPROVAL_TYPES,
            targets=targets,
        )
    elif has_scope(db, user, "admin"):
        try:
            approval_row = approvals.require_approval(
                db,
                approval_request_id=None,
                allowed_types=approvals.PROMOTE_APPROVAL_TYPES,
                targets=targets,
                allow_bypass=True,
            )
        except Error:
            approval_row = None
    else:
        approval_row = approvals.require_approval(
            db,
            approval_request_id=None,
            allowed_types=approvals.PROMOTE_APPROVAL_TYPES,
            targets=targets,
            allow_bypass=False,
        )
    now = now_iso()
    db.execute(
        "UPDATE skill SET status=?, approval_id=?, promoted_by=?, promoted_at=?, "
        "last_eval_id=?, last_eval_metrics_json=?, updated_at=?, version=version+1 WHERE id=?",
        (
            SkillStatus.PROMOTED.value,
            approval_row["id"] if approval_row is not None else skill["approval_id"],
            user.agent,
            now,
            eval_row["id"],
            dumps(eval_view["metrics"]),
            now,
            skill_id,
        ),
    )
    events.append(
        db,
        "skill.promoted",
        skill_id,
        {
            "skill_id": skill_id,
            "name": skill["name"],
            "semver": skill["semver"],
            "trigger_word": skill["trigger_word"],
            "kind": skill["kind"],
            "training_job_id": skill["training_job_id"],
            "dataset_id": skill["dataset_id"],
            "eval_id": eval_row["id"],
            "approval_id": approval_row["id"] if approval_row is not None else None,
            "promoted_by": user.agent,
            "model_sha256": skill["model_sha256"],
            "license": skill["license"],
        },
        skill["series_id"],
    )
    return _skill_view(db, fetch_skill_row(db, skill_id))


def bake(request, db, user: Principal, skill_id: str, body) -> dict[str, Any]:
    skill = fetch_skill(db, skill_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(skill["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    status = skill["status"] or "draft"
    if status != SkillStatus.PROMOTED.value:
        raise Error(
            "skill_not_promoted",
            409,
            id=skill_id,
            current_status=status,
            detail="only promoted skills can be baked",
        )
    adapters = request.app.state.training_adapters
    baker = getattr(adapters, "baker", None)
    if baker is None:
        raise Error("baker_unavailable", 503)
    quant = body.quant if body is not None else "int4"
    base_checkpoint = body.base_checkpoint if body is not None else None
    lora_artifact: dict[str, Any] = {}
    if skill["training_job_id"]:
        job_row = db.execute(
            "SELECT artifact_json FROM training_job WHERE id=?",
            (skill["training_job_id"],),
        ).fetchone()
        if job_row is not None:
            parsed = load_json(job_row["artifact_json"], {})
            if isinstance(parsed, Mapping):
                lora_artifact = dict(parsed)
    lora_path = str(lora_artifact.get("path") or "")
    context = {
        "quant": quant,
        "base_checkpoint": base_checkpoint or skill["base_model"],
        "lora_path": lora_path,
        "lora_artifact": lora_artifact,
        "lora_sha256": lora_artifact.get("model_sha256") or skill["model_sha256"],
        "skill_id": skill_id,
    }
    skill_view = dict(skill)
    skill_view["lora_path"] = lora_path
    skill_view["artifact"] = lora_artifact
    try:
        if callable(baker) and not hasattr(baker, "bake"):
            raw_result = jobs._maybe_await(baker(skill_view, context))
        elif hasattr(baker, "bake"):
            raw_result = jobs._maybe_await(baker.bake(skill_view, context))
        else:
            raise Error("baker_unavailable", 503)
    except TrainingCancelled as exc:
        raise Error("bake_cancelled", 409, detail=exc.detail[:300]) from exc
    except TrainingFailed as exc:
        status = 503 if exc.code.endswith(("not_configured", "unavailable")) else 409
        raise Error(exc.code, status, detail=exc.detail[:300]) from exc
    data = dict(raw_result) if isinstance(raw_result, Mapping) else {}
    lora_sha = str(data.get("lora_sha256") or skill["model_sha256"] or "")
    base = str(data.get("base_checkpoint") or context["base_checkpoint"])
    planned = bool(data.get("planned", False))
    placeholder_flag = bool(data.get("placeholder", True))
    raw_model_sha = data.get("model_sha256")
    if raw_model_sha is None and not planned:
        model_sha: str | None = hashlib.sha256(
            f"baked:{skill_id}:{lora_sha}:{quant}:{base}".encode()
        ).hexdigest()
    else:
        model_sha = str(raw_model_sha) if raw_model_sha is not None else None
    path = str(
        data.get("checkpoint_path")
        or data.get("path")
        or f"models/loras/baked/{skill_id}/{quant}.safetensors"
    )
    lora_arg = lora_path or f"{skill['id']}"
    command = data.get("command") if isinstance(data.get("command"), list) else [
        "tela",
        "quantize",
        "--in",
        base,
        "-o",
        path,
        "--format",
        quant,
        "--lora",
        f"{lora_arg}:1:fold",
    ]
    metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
    bake_id = "bake_" + uuid4().hex
    now = now_iso()
    db.execute(
        "INSERT INTO skill_bake(id,skill_id,kind,quant,base_checkpoint,lora_sha256,model_sha256,"
        "checkpoint_path,command_json,metadata_json,placeholder,created_by,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            bake_id,
            skill_id,
            str(data.get("kind") or "baked_checkpoint"),
            quant,
            base,
            lora_sha,
            model_sha,
            path,
            dumps(command),
            dumps(dict(metadata)),
            int(placeholder_flag),
            user.agent,
            now,
        ),
    )
    row = db.execute("SELECT * FROM skill_bake WHERE id=?", (bake_id,)).fetchone()
    bake_view = serialize_bake(row)
    db.execute(
        "UPDATE skill SET baked_json=?, updated_at=?, version=version+1 WHERE id=?",
        (dumps(bake_view), now, skill_id),
    )
    events.append(
        db,
        "skill.baked",
        skill_id,
        {
            "skill_id": skill_id,
            "bake_id": bake_id,
            "quant": quant,
            "path": path,
            "model_sha256": model_sha,
            "placeholder": placeholder_flag,
            "planned": planned,
            "baked_by": user.agent,
        },
        skill["series_id"],
    )
    return bake_view


def retire(request, db, user: Principal, skill_id: str, body) -> dict[str, Any]:
    skill = fetch_skill(db, skill_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(skill["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    status = skill["status"] or "draft"
    if status == SkillStatus.RETIRED.value:
        raise Error("already_retired", 409, id=skill_id, current_status=status)
    now = now_iso()
    reason = body.reason if body is not None else None
    db.execute(
        "UPDATE skill SET status=?, retired_at=?, retire_reason=?, updated_at=?, "
        "version=version+1 WHERE id=?",
        (SkillStatus.RETIRED.value, now, reason, now, skill_id),
    )
    events.append(
        db,
        "skill.retired",
        skill_id,
        {
            "skill_id": skill_id,
            "name": skill["name"],
            "semver": skill["semver"],
            "reason": reason,
            "retired_by": user.agent,
        },
        skill["series_id"],
    )
    return _skill_view(db, fetch_skill_row(db, skill_id))


def _license_blocked(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text in ("unlicensed", "forbidden", "prohibited", "no_license", "none")


def _consent_blocked(value: Any) -> bool:
    if isinstance(value, Mapping):
        if value.get("revoked") or value.get("revoked_at"):
            return True
        if value.get("allow_training") is False or value.get("training") is False:
            return True
        if str(value.get("scope") or "").lower() in ("none", "no_training"):
            return True
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("revoked", "none", "forbidden"):
            return True
    return False


def export_skill(
    db,
    user: Principal,
    skill_id: str,
    *,
    approval_request_id: str | None = None,
) -> dict[str, Any]:
    skill = fetch_skill(db, skill_id, user)
    status = skill["status"] or "draft"
    if status != SkillStatus.PROMOTED.value:
        raise Error(
            "skill_not_promoted",
            409,
            id=skill_id,
            current_status=status,
            detail="only promoted skills can be exported",
        )
    targets = [
        skill_id,
        skill["name"],
        skill["training_job_id"],
        skill["dataset_id"],
        f"skill:{skill_id}",
        f"job:{skill['training_job_id']}",
        f"dataset:{skill['dataset_id']}",
        "*",
    ]
    approval_row = approvals.require_approval(
        db,
        approval_request_id=approval_request_id,
        allowed_types=approvals.EXPORT_APPROVAL_TYPES,
        targets=targets,
        allow_bypass=False,
    )
    dataset_view = None
    training_items: list[dict[str, Any]] = []
    eval_items: list[dict[str, Any]] = []
    if skill["dataset_id"]:
        dataset_row = datasets.fetch_dataset(db, skill["dataset_id"], user)
        if (dataset_row["status"] or "draft") != "frozen":
            raise Error(
                "dataset_not_frozen",
                409,
                dataset_id=skill["dataset_id"],
                dataset_status=dataset_row["status"] or "draft",
            )
        if _license_blocked(dataset_row["license"]):
            raise Error(
                "license_not_exportable",
                409,
                dataset_id=skill["dataset_id"],
                license=dataset_row["license"],
            )
        dataset_consent = load_json(dataset_row["consent_json"], None)
        if _consent_blocked(dataset_consent):
            raise Error(
                "consent_not_exportable",
                409,
                dataset_id=skill["dataset_id"],
            )
        manifest = load_json(dataset_row["manifest_json"], None)
        if not isinstance(manifest, dict):
            raise Error("manifest_missing", 409, dataset_id=skill["dataset_id"])
        if manifest.get("manifest_hash") != dataset_row["manifest_hash"]:
            raise Error("manifest_hash_mismatch", 409, dataset_id=skill["dataset_id"])
        for item in manifest.get("items") or []:
            if not isinstance(item, dict):
                continue
            if _license_blocked(item.get("license")):
                raise Error(
                    "license_not_exportable",
                    409,
                    dataset_id=skill["dataset_id"],
                    item_id=item.get("id"),
                    license=item.get("license"),
                )
            if _consent_blocked(item.get("consent")):
                raise Error(
                    "consent_not_exportable",
                    409,
                    dataset_id=skill["dataset_id"],
                    item_id=item.get("id"),
                )
            if not item.get("sha256"):
                raise Error(
                    "item_checksum_missing",
                    409,
                    dataset_id=skill["dataset_id"],
                    item_id=item.get("id"),
                )
            item_view = {
                "id": item.get("id"),
                "source_type": item.get("source_type"),
                "source_id": item.get("source_id"),
                "source_review_id": item.get("source_review_id"),
                "path": item.get("path"),
                "sha256": item.get("sha256"),
                "split": item.get("split"),
                "negative": bool(item.get("negative")),
                "caption": item.get("caption"),
                "tags": item.get("tags") or [],
                "license": item.get("license"),
                "consent": redact(item.get("consent")),
                "eval_only": bool(item.get("negative")),
            }
            if item.get("negative"):
                eval_items.append(item_view)
            else:
                training_items.append(item_view)
        dataset_view = {
            "id": dataset_row["id"],
            "name": dataset_row["name"],
            "series_id": dataset_row["series_id"],
            "kind": dataset_row["kind"],
            "license": dataset_row["license"],
            "consent": redact(dataset_consent),
            "manifest_hash": dataset_row["manifest_hash"],
            "manifest_path": dataset_row["manifest_path"],
            "frozen_at": dataset_row["frozen_at"],
            "items": training_items,
            "splits": manifest.get("splits") or {
                "train": [i["id"] for i in training_items if i["split"] == "train"],
                "val": [i["id"] for i in training_items if i["split"] == "val"]
                + [i["id"] for i in eval_items],
            },
            "negative_items": eval_items,
            "item_count": len(training_items) + len(eval_items),
            "train_count": len([i for i in training_items if i["split"] == "train"]),
            "val_count": len(
                [i for i in training_items if i["split"] == "val"] + eval_items
            ),
            "approved_only": True,
            "contains_unapproved": False,
        }

    job_view = None
    if skill["training_job_id"]:
        job_row = db.execute(
            "SELECT * FROM training_job WHERE id=?", (skill["training_job_id"],)
        ).fetchone()
        if job_row is not None:
            config = load_json(job_row["config_json"], {})
            env_lock = load_json(job_row["env_lock"], None)
            metrics = load_json(job_row["metrics_json"], {})
            artifact = load_json(job_row["artifact_json"], {})
            job_view = {
                "id": job_row["id"],
                "status": job_row["status"],
                "skill_type": job_row["skill_type"],
                "base_model": job_row["base_model"],
                "base_checkpoint": job_row["base_checkpoint"],
                "trainer_adapter": job_row["trainer_adapter"],
                "trainer_version": job_row["trainer_version"],
                "config": redact(config if isinstance(config, dict) else {}),
                "config_hash": job_row["config_hash"],
                "manifest_hash": job_row["manifest_hash"],
                "env_lock": redact(env_lock),
                "metrics": redact(metrics if isinstance(metrics, dict) else {}),
                "model_sha256": job_row["model_sha256"],
                "artifact": redact(artifact if isinstance(artifact, dict) else {}),
            }
    baked = load_json(skill["baked_json"], None)
    artifacts = []
    if isinstance(baked, dict):
        artifacts.append(
            {
                "kind": "baked_checkpoint",
                "path": baked.get("path"),
                "model_sha256": baked.get("model_sha256"),
                "quant": baked.get("quant"),
                "base_checkpoint": baked.get("base_checkpoint"),
                "placeholder": bool(baked.get("placeholder", True)),
                "planned": bool(baked.get("planned", False)),
                "metadata": redact(baked.get("metadata") or {}),
            }
        )
    if job_view and job_view.get("artifact"):
        artifacts.append(redact(job_view["artifact"]))
    skill_view = _skill_view(db, skill)
    export_id = "exp_" + canonical_hash(
        {
            "skill_id": skill_id,
            "model_sha256": skill["model_sha256"],
            "manifest_hash": skill_view["model_card"].get("dataset_manifest_hash"),
            "approval_id": approval_row["id"],
        }
    )[:16]
    package = {
        "export_version": 1,
        "export_id": export_id,
        "generated_at": now_iso(),
        "generated_by": user.agent,
        "skill": skill_view,
        "dataset": dataset_view,
        "training_job": job_view,
        "artifacts": artifacts,
        "approval": approvals.approval_summary(approval_row),
        "external_gpu": {
            "required": True,
            "owner_approval_required": True,
            "trainer_adapter": (job_view or {}).get("trainer_adapter"),
            "notes": "Export package metadata only; no model weights are bundled.",
        },
        "redactions": {
            "secrets_removed": True,
            "redacted_fields": ["env_lock secrets", "config secrets", "approval payload"],
        },
        "contains_secrets": False,
        "approved": True,
    }
    events.append(
        db,
        "skill.exported",
        skill_id,
        {
            "skill_id": skill_id,
            "export_id": export_id,
            "approval_id": approval_row["id"],
            "exported_by": user.agent,
            "contains_secrets": False,
            "item_count": len(training_items) + len(eval_items),
        },
        skill["series_id"],
    )
    return package
