"""Injectable adapters and deterministic fakes for the Training Skill API.

Nothing in this module touches the network, launches a trainer, allocates a
GPU or writes real model files.  Tests and local runs inject deterministic
fakes (``TrainingAdapters``); production wiring can replace any adapter with
an object exposing the same small protocol.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .common import canonical_hash

ALLOWED_SOURCE_TYPES = frozenset({"render", "ff", "character", "asset"})


@runtime_checkable
class SourceLookup(Protocol):
    def lookup(self, source_type: str, source_id: str) -> Any: ...


@dataclass
class SourceRecord:
    source_type: str
    source_id: str
    approved: bool = False
    verdict: str | None = None
    pass_flagged: bool = False
    redone: bool = False
    rejected: bool = False
    stale: bool = False
    path: str | None = None
    sha256: str | None = None
    content: bytes | str | None = None
    license: str | None = None
    consent: Any = None
    series_id: str | None = None
    caption: str | None = None
    tags: list[str] = field(default_factory=list)
    source_review_id: str | None = None
    approved_by: str | None = None
    retake_count: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


def _parse_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = [text]
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        return [part.strip() for part in text.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value)]


def normalize_source(raw: Any, source_type: str, source_id: str) -> SourceRecord | None:
    if raw is None:
        return None
    if isinstance(raw, SourceRecord):
        rec = SourceRecord(**{**raw.__dict__})
    elif isinstance(raw, Mapping):
        data = dict(raw)
        verdict = data.get("verdict", data.get("review_verdict"))
        verdict_text = str(verdict).strip().lower() if verdict is not None else None
        flags = set(_parse_tags(data.get("flags")) + _parse_tags(data.get("tags")))
        status = str(data.get("status") or "").strip().lower()
        retake_count = int(data.get("retake_count") or 0)
        stale = bool(data.get("stale") or data.get("is_stale") or status in ("stale", "superseded"))
        redone = bool(
            data.get("redone")
            or data.get("is_retake")
            or data.get("retake")
            or data.get("retaken")
            or retake_count > 0
            or status in ("redone", "retaken", "redo")
            or stale
        )
        pass_flagged = bool(
            data.get("pass_flagged")
            or data.get("flagged")
            or "pass-flagged" in flags
            or verdict_text == "pass-flagged"
        )
        rejected = bool(
            data.get("rejected")
            or verdict_text in ("fail", "rejected", "reject")
        )
        if "approved" in data:
            approved = bool(data.get("approved"))
        elif "is_approved" in data:
            approved = bool(data.get("is_approved"))
        elif status:
            approved = status in ("approved", "pass", "passed", "done", "ready")
        else:
            approved = verdict_text == "pass" and not pass_flagged and not stale
        rec = SourceRecord(
            source_type=str(data.get("source_type") or source_type),
            source_id=str(data.get("source_id") or source_id),
            approved=approved,
            verdict=verdict_text,
            pass_flagged=pass_flagged,
            redone=redone,
            rejected=rejected,
            stale=stale,
            path=data.get("path"),
            sha256=data.get("sha256"),
            content=data.get("content"),
            license=data.get("license"),
            consent=data.get("consent"),
            series_id=data.get("series_id"),
            caption=data.get("caption"),
            tags=_parse_tags(data.get("tags")),
            source_review_id=data.get("source_review_id"),
            approved_by=data.get("approved_by"),
            retake_count=retake_count,
            meta=dict(data.get("meta") or {}) if isinstance(data.get("meta"), Mapping) else {},
        )
    else:
        return None
    if not rec.source_type:
        rec.source_type = source_type
    if not rec.source_id:
        rec.source_id = source_id
    return rec


class FakeSourceLookup:
    """In-memory approved/rejected source registry for deterministic tests."""

    def __init__(self, records: Mapping[tuple[str, str], Any] | None = None):
        self.records: dict[tuple[str, str], SourceRecord] = {}
        for key, value in (records or {}).items():
            source_type, source_id = key
            normalized = normalize_source(value, source_type, source_id)
            if normalized is not None:
                self.records[(source_type, source_id)] = normalized

    def register(self, source_type: str, source_id: str, **fields) -> SourceRecord:
        source_type = str(source_type).strip().lower()
        if source_type not in ALLOWED_SOURCE_TYPES:
            raise ValueError(f"unsupported source_type {source_type!r}")
        record = normalize_source({"source_type": source_type, "source_id": source_id, **fields}, source_type, source_id)
        assert record is not None
        self.records[(source_type, source_id)] = record
        return record

    def add_approved(self, source_type: str, source_id: str, **fields) -> SourceRecord:
        payload = {
            "approved": True,
            "verdict": "pass",
            "license": "internal",
            "path": f"approved/{source_type}/{source_id}",
            **fields,
        }
        return self.register(source_type, source_id, **payload)

    def add_rejected(
        self, source_type: str, source_id: str, verdict: str = "fail", **fields
    ) -> SourceRecord:
        payload = {
            "approved": False,
            "rejected": True,
            "verdict": verdict,
            "license": "internal",
            "path": f"rejected/{source_type}/{source_id}",
            **fields,
        }
        return self.register(source_type, source_id, **payload)

    def add_pass_flagged(self, source_type: str, source_id: str, **fields) -> SourceRecord:
        payload = {
            "approved": True,
            "pass_flagged": True,
            "verdict": "pass-flagged",
            "path": f"flagged/{source_type}/{source_id}",
            **fields,
        }
        return self.register(source_type, source_id, **payload)

    def add_redone(self, source_type: str, source_id: str, **fields) -> SourceRecord:
        payload = {
            "approved": True,
            "verdict": "pass",
            "redone": True,
            "retake_count": 1,
            "path": f"redone/{source_type}/{source_id}",
            **fields,
        }
        return self.register(source_type, source_id, **payload)

    def lookup(self, source_type: str, source_id: str) -> SourceRecord | None:
        return self.records.get((str(source_type).strip().lower(), str(source_id)))


class TrainingFailed(Exception):
    def __init__(self, code: str = "trainer_failed", *, detail: str = "", step: int | None = None):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail
        self.step = step


class TrainingCancelled(Exception):
    def __init__(self, detail: str = "cancelled"):
        super().__init__(detail)
        self.detail = detail


@dataclass
class TrainResult:
    status: str = "succeeded"
    metrics: dict[str, Any] = field(default_factory=dict)
    model_sha256: str | None = None
    env_lock: dict[str, Any] | None = None
    artifact: dict[str, Any] = field(default_factory=dict)
    checkpoint_count: int = 0


class FakeTrainer:
    """Deterministic synchronous trainer with simulated progress/checkpoints."""

    name = "fake-trainer"
    version = "0.1.0-fake"

    def __init__(
        self,
        *,
        behavior: Mapping[str, Any] | None = None,
        steps: int | None = None,
        checkpoint_every: int | None = None,
        fail_at_step: int | None = None,
        cancel_at_step: int | None = None,
        env_lock: Mapping[str, Any] | None = None,
    ):
        base: dict[str, Any] = {}
        if behavior:
            base.update(dict(behavior))
        if steps is not None:
            base["steps"] = steps
        if checkpoint_every is not None:
            base["checkpoint_every"] = checkpoint_every
        if fail_at_step is not None:
            base["fail_at_step"] = fail_at_step
        if cancel_at_step is not None:
            base["cancel_at_step"] = cancel_at_step
        self.behavior = base
        self._env_lock = dict(env_lock) if env_lock else None

    def env_lock(self) -> dict[str, Any]:
        if self._env_lock:
            return dict(self._env_lock)
        return {
            "pip_freeze": [
                "torch==2.9.0",
                "diffusers==0.36.0",
                "transformers==4.58.0",
                "safetensors==0.6.2",
            ],
            "trainer": self.name,
            "trainer_version": self.version,
            "trainer_commit": "0" * 40,
            "cuda": "13.3",
            "python": "3.12.9",
        }

    def prepare(self, job: Mapping[str, Any], manifest: Mapping[str, Any]) -> dict[str, Any]:
        config = dict(job.get("config") or {})
        simulate = {}
        if isinstance(config.get("simulate"), Mapping):
            simulate.update(dict(config["simulate"]))
        behavior = {**self.behavior, **simulate}
        return {
            "trainer": self.name,
            "trainer_version": self.version,
            "config": config,
            "behavior": behavior,
            "dataset_id": job.get("dataset_id"),
            "manifest_hash": manifest.get("manifest_hash"),
            "env_lock": self.env_lock(),
        }

    def run(
        self,
        job: Mapping[str, Any],
        prepared: Mapping[str, Any],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> TrainResult:
        job_id = str(job.get("id"))
        config = dict(prepared.get("config") or {})
        behavior = dict(prepared.get("behavior") or {})
        configured_steps = int(config.get("steps") or 4)
        total = int(behavior.get("steps") or min(max(configured_steps, 1), 4))
        total = max(1, min(total, 100))
        checkpoint_every = int(behavior.get("checkpoint_every", 1) or 0)
        fail_at = behavior.get("fail_at_step")
        cancel_at = behavior.get("cancel_at_step")
        losses: list[float] = []
        last_loss = 0.0
        checkpoints = 0
        manifest_hash = str(prepared.get("manifest_hash") or job.get("manifest_hash") or "")
        config_hash = str(job.get("config_hash") or "")
        for step in range(1, total + 1):
            if cancel_at is not None and step == int(cancel_at):
                raise TrainingCancelled(f"cancelled at step {step}")
            last_loss = round(max(0.05, 0.5 - 0.07 * step), 6)
            losses.append(last_loss)
            progress = round(step / total * 100.0, 4)
            emit(
                "progress",
                {
                    "step": step,
                    "total_steps": total,
                    "progress": progress,
                    "epoch": 1,
                    "loss": last_loss,
                },
            )
            if fail_at is not None and step == int(fail_at):
                raise TrainingFailed(
                    "simulated_failure",
                    detail=f"fake trainer failed at step {step}",
                    step=step,
                )
            if checkpoint_every and step % checkpoint_every == 0:
                checkpoint_path = (
                    f"training/runs/{job_id}/checkpoints/step_{step:04d}.safetensors"
                )
                sha = canonical_hash(
                    {"job_id": job_id, "step": step, "manifest_hash": manifest_hash, "loss": last_loss}
                )
                checkpoints += 1
                emit(
                    "checkpoint",
                    {
                        "step": step,
                        "epoch": 1,
                        "path": checkpoint_path,
                        "sha256": sha,
                        "size_bytes": 0,
                        "placeholder": True,
                        "metrics": {"loss": last_loss},
                    },
                )
        model_sha256 = hashlib.sha256(
            f"{job_id}:{manifest_hash}:{config_hash}".encode()
        ).hexdigest()
        artifact = {
            "kind": "lora",
            "path": f"models/loras/{job_id}/lora.safetensors",
            "placeholder": True,
            "size_bytes": 0,
            "model_sha256": model_sha256,
        }
        return TrainResult(
            status="succeeded",
            metrics={
                "final_loss": last_loss,
                "train_loss": losses,
                "steps": total,
                "configured_steps": configured_steps,
                "simulated": True,
            },
            model_sha256=model_sha256,
            env_lock=self.env_lock(),
            artifact=artifact,
            checkpoint_count=checkpoints,
        )


DEFAULT_HOLDOUT_PROMPTS: tuple[str, ...] = (
    "3dsrx, Ollie hops across the sunny beach and finds a bright yellow shell.",
    "3dsrx, Ollie and Pinch build a sandcastle beside the gentle blue waves.",
    "3dsrx, Ollie waves hello to a friendly crab near a tide pool.",
    "3dsrx, Pinch slides down a smooth green hill with Ollie cheering below.",
    "3dsrx, Ollie shares an apple with Pinch on a picnic blanket in the park.",
    "3dsrx, Ollie counts seashells along the shore while seagulls fly overhead.",
    "3dsrx, Ollie paints a rainbow on a big white easel in the classroom.",
    "3dsrx, Pinch hides behind a leafy bush and Ollie tiptoes past.",
    "3dsrx, Ollie opens a red umbrella as soft rain starts to fall.",
    "3dsrx, Ollie and Pinch watch a small paper boat float down a stream.",
    "3dsrx, Ollie stretches high in the morning sun beside a garden fence.",
    "3dsrx, Ollie says goodbye to Pinch at the gate as the sun sets.",
)

DEFAULT_EVAL_SEED = 20261219


class FakeEvaluator:
    """Deterministic independent evaluator (never the training model itself)."""

    name = "fake-independent-evaluator"
    version = "0.1.0-fake"

    def __init__(self, metrics: Mapping[str, Any] | None = None):
        self.forced = dict(metrics) if metrics else None

    def evaluate(
        self, job: Mapping[str, Any], request: Mapping[str, Any]
    ) -> dict[str, Any]:
        if self.forced is not None:
            scores = dict(self.forced)
            for key in ("style_consistency", "character_consistency", "qa_pass_rate", "fail_recall"):
                scores[key] = float(scores.get(key, 0.0))
        else:
            key = {
                "job_id": job.get("id"),
                "model_sha256": job.get("model_sha256"),
                "seed": request.get("seed"),
                "eval_set_hash": request.get("eval_set_hash"),
            }
            digest = hashlib.sha256(
                json.dumps(key, sort_keys=True, ensure_ascii=False).encode("utf8")
            ).hexdigest()
            h = int(digest[:16], 16)
            scores = {
                "style_consistency": round(0.80 + (h % 15) / 100.0, 4),
                "character_consistency": round(0.80 + ((h >> 8) % 15) / 100.0, 4),
                "qa_pass_rate": round(0.84 + ((h >> 16) % 14) / 100.0, 4),
                "fail_recall": round(0.78 + ((h >> 24) % 20) / 100.0, 4),
            }
        return {
            **scores,
            "evaluation_grade": "fake",
            "quality_judgement": False,
            "sample_count": request.get("sample_count"),
            "seed": request.get("seed"),
            "eval_set_hash": request.get("eval_set_hash"),
            "ab_blind_review_required": True,
            "ab_blind_review_completed": False,
            "self_evaluated": False,
        }


class FakeBaker:
    """Fake ``tela quantize --lora`` adapter; returns placeholder metadata only."""

    name = "fake-tela-quantize"
    version = "0.5.20-fake"

    def bake(self, skill: Mapping[str, Any], request: Mapping[str, Any]) -> dict[str, Any]:
        quant = str(request.get("quant") or "int4")
        lora_sha = str(skill.get("model_sha256") or "")
        base_checkpoint = request.get("base_checkpoint") or skill.get("base_model") or "unknown-base"
        baked_sha = hashlib.sha256(
            f"baked:{skill.get('id')}:{lora_sha}:{quant}:{base_checkpoint}".encode()
        ).hexdigest()
        skill_id = str(skill.get("id"))
        path = f"models/loras/baked/{skill_id}/{quant}.safetensors"
        lora_ref = str(skill.get("lora_path") or skill_id)
        command = [
            "tela",
            "quantize",
            "--in",
            str(base_checkpoint),
            "-o",
            path,
            "--format",
            quant,
            "--lora",
            f"{lora_ref}:1:fold",
        ]
        return {
            "kind": "baked_checkpoint",
            "quant": quant,
            "base_checkpoint": str(base_checkpoint),
            "lora_sha256": lora_sha,
            "model_sha256": baked_sha,
            "path": path,
            "checkpoint_path": path,
            "command": command,
            "engine": "tela",
            "engine_version": "0.5.20",
            "placeholder": True,
            "size_bytes": 0,
            "metadata": {
                "method": "fake_tela_quantize_lora",
                "skill_id": skill_id,
                "semver": skill.get("semver"),
                "trigger_word": skill.get("trigger_word"),
                "real_model_modified": False,
            },
        }


class FakeGpuLeaseClient:
    """In-memory exclusive GPU lease fake (never touches a real GPU)."""

    def __init__(self, *, busy: bool = False):
        self.busy = busy
        self.active: dict[str, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []

    def acquire(self, job_id: str, *, vram_mb: int = 80000, mode: str = "exclusive") -> dict[str, Any]:
        if self.busy:
            raise RuntimeError("gpu_busy")
        token = "gpu_" + hashlib.sha256(f"lease:{job_id}".encode()).hexdigest()[:24]
        record = {
            "id": "glease_" + hashlib.sha256(f"gl:{job_id}".encode()).hexdigest()[:16],
            "lease_token": token,
            "job_id": job_id,
            "vram_mb": int(vram_mb),
            "mode": mode,
            "state": "active",
        }
        self.active[token] = record
        self.history.append({"event": "acquire", **record})
        return dict(record)

    def release(self, token: str) -> bool:
        existed = self.active.pop(token, None) is not None
        self.history.append({"event": "release", "lease_token": token, "released": existed})
        return existed


@dataclass
class TrainingAdapters:
    source_lookup: Any = field(default_factory=FakeSourceLookup)
    trainer: Any = field(default_factory=FakeTrainer)
    evaluator: Any = field(default_factory=FakeEvaluator)
    baker: Any = field(default_factory=FakeBaker)
    gpu_lease: Any = field(default_factory=FakeGpuLeaseClient)
    thresholds: dict[str, float] = field(
        default_factory=lambda: {
            "style_consistency": 0.70,
            "character_consistency": 0.70,
            "qa_pass_rate": 0.80,
            "fail_recall": 0.70,
        }
    )

    def trainer_name(self) -> str:
        trainer = self.trainer
        return str(getattr(trainer, "name", None) or "fake-trainer")

    def trainer_version(self) -> str:
        trainer = self.trainer
        return str(getattr(trainer, "version", None) or "0.1.0-fake")
