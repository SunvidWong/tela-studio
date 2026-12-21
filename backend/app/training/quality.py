"""Quality-grade evaluator helpers: paired A/B VLM rubric contract and gate.

The structural evaluator (``scripts/adapters/training_eval.py``) is
deliberately not a quality judge.  The quality evaluator
(``scripts/adapters/training_eval_quality.py``) emits ``score_grade="quality"``
plus ``quality_*`` metrics from a blinded paired comparison of base vs
candidate samples.  This module centralises the metric names, sample-provenance
validation and the anti-gaming promotion gate shared by
``CommandEvaluatorAdapter``, ``skills.run_eval`` and
``serializers.serialize_eval``.

Gate rules:

* explicit quality grade must carry all required ``quality_*`` metrics and
  ``paired_comparison=true`` (old legacy score keys are never accepted as
  quality evidence),
* paired comparison is fixed at 1.0 (cannot be overridden),
* a minimum number of paired samples is required
  (``TELA_QUALITY_MIN_SAMPLES``, default 4; overrides can only raise it),
* caller-supplied image pairs are recorded with provenance and cannot satisfy
  the default gate: samples must be server-validated job artifacts
  (``training/jobs/<job_id>/quality_samples/manifest.json`` bound to the job
  artifact sha256), unless ``TELA_QUALITY_ALLOW_CALLER_PAIRS=1`` is explicitly
  set,
* configurable thresholds apply to the mean score, paired win rate, minimum
  dimension score, score delta and bidirectional order consistency
  (``TELA_QUALITY_MIN_SCORE`` 0.70, ``TELA_QUALITY_MIN_WIN_RATE`` 0.60,
  ``TELA_QUALITY_MIN_DIMENSION_SCORE`` 0.60,
  ``TELA_QUALITY_MIN_SCORE_DELTA`` 0.0,
  ``TELA_QUALITY_MIN_ORDER_CONSISTENCY`` 0.50).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

QUALITY_DIMENSIONS = (
    "aesthetics",
    "character_consistency",
    "integrity",
    "text_watermark",
    "coherence",
)
QUALITY_DIMENSION_KEYS = tuple(f"quality_{dim}" for dim in QUALITY_DIMENSIONS)
QUALITY_CORE_KEYS = (
    "quality_mean_score",
    "quality_win_rate",
    "quality_min_dimension_score",
    *QUALITY_DIMENSION_KEYS,
    "quality_order_consistency",
    "quality_provenance_bound",
)
QUALITY_COUNT_KEYS = (
    "quality_sample_count",
    "quality_candidate_wins",
    "quality_base_wins",
    "quality_ties",
    "quality_unique_image_count",
    "quality_inconsistent_pairs",
)
QUALITY_REQUIRED_METRIC_KEYS = (
    *QUALITY_CORE_KEYS,
    "quality_base_mean_score",
    "quality_score_delta",
    "quality_strict_win_rate",
    "quality_paired_comparison",
    "quality_bidirectional",
    *QUALITY_COUNT_KEYS,
)
QUALITY_METRIC_KEYS = QUALITY_REQUIRED_METRIC_KEYS
QUALITY_GATE_KEYS = (
    "quality_mean_score",
    "quality_win_rate",
    "quality_min_dimension_score",
    "quality_score_delta",
    "quality_order_consistency",
    "quality_sample_count",
    "quality_paired_comparison",
    "quality_provenance_bound",
)
QUALITY_PROVENANCE_JOB = "job_artifacts"
QUALITY_PROVENANCE_CALLER = "caller_supplied"
QUALITY_SAMPLES_RELATIVE_DIR = Path("training") / "jobs"
QUALITY_SAMPLES_SUBDIR = "quality_samples"
DEFAULT_QUALITY_MIN_SCORE = 0.70
DEFAULT_QUALITY_MIN_WIN_RATE = 0.60
DEFAULT_QUALITY_MIN_DIMENSION_SCORE = 0.60
DEFAULT_QUALITY_MIN_SCORE_DELTA = 0.0
DEFAULT_QUALITY_MIN_ORDER_CONSISTENCY = 0.50
DEFAULT_QUALITY_MIN_SAMPLES = 4
MIN_QUALITY_SAMPLES = 1
MAX_QUALITY_SAMPLES = 64
MAX_QUALITY_IMAGE_BYTES = 32 * 1024 * 1024
MAX_QUALITY_SAMPLES_SCHEMA = 64
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


class QualitySamplesError(ValueError):
    """Raised when caller/job quality samples fail validation."""


def _env_number(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float,
    maximum: float,
    integer: bool = False,
) -> float:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        value: float = float(default)
    else:
        text = str(raw).strip()
        try:
            value = float(int(text)) if integer else float(text)
            if integer and str(int(text)) != text.lstrip("+"):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError(f"invalid {name}={raw!r}") from None
        if isinstance(value, bool) or not math.isfinite(value):
            raise ValueError(f"invalid {name}={raw!r}")
        if value < minimum or value > maximum:
            raise ValueError(
                f"{name} must be between {minimum} and {maximum} (got {raw!r})"
            )
    if value < minimum or value > maximum:
        raise ValueError(
            f"{name} must be between {minimum} and {maximum} (got {value!r})"
        )
    return value


def _env_flag(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"invalid boolean {name}={raw!r}")


def quality_min_samples(env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return int(
        _env_number(
            source,
            "TELA_QUALITY_MIN_SAMPLES",
            float(DEFAULT_QUALITY_MIN_SAMPLES),
            minimum=float(MIN_QUALITY_SAMPLES),
            maximum=float(MAX_QUALITY_SAMPLES),
            integer=True,
        )
    )


def quality_allow_caller_pairs(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return _env_flag(source, "TELA_QUALITY_ALLOW_CALLER_PAIRS", False)


def quality_thresholds(
    adapters: Any = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, float]:
    source = os.environ if env is None else env
    thresholds = {
        "quality_mean_score": float(
            _env_number(
                source,
                "TELA_QUALITY_MIN_SCORE",
                DEFAULT_QUALITY_MIN_SCORE,
                minimum=0.0,
                maximum=1.0,
            )
        ),
        "quality_win_rate": float(
            _env_number(
                source,
                "TELA_QUALITY_MIN_WIN_RATE",
                DEFAULT_QUALITY_MIN_WIN_RATE,
                minimum=0.0,
                maximum=1.0,
            )
        ),
        "quality_min_dimension_score": float(
            _env_number(
                source,
                "TELA_QUALITY_MIN_DIMENSION_SCORE",
                DEFAULT_QUALITY_MIN_DIMENSION_SCORE,
                minimum=0.0,
                maximum=1.0,
            )
        ),
        "quality_score_delta": float(
            _env_number(
                source,
                "TELA_QUALITY_MIN_SCORE_DELTA",
                DEFAULT_QUALITY_MIN_SCORE_DELTA,
                minimum=-1.0,
                maximum=1.0,
            )
        ),
        "quality_order_consistency": float(
            _env_number(
                source,
                "TELA_QUALITY_MIN_ORDER_CONSISTENCY",
                DEFAULT_QUALITY_MIN_ORDER_CONSISTENCY,
                minimum=0.0,
                maximum=1.0,
            )
        ),
        "quality_sample_count": float(quality_min_samples(source)),
        "quality_paired_comparison": 1.0,
        "quality_provenance_bound": 0.0
        if quality_allow_caller_pairs(source)
        else 1.0,
    }
    overrides = getattr(adapters, "thresholds", None) or {}
    if isinstance(overrides, Mapping):
        for key, value in overrides.items():
            name = str(key)
            if not name.startswith("quality_"):
                continue
            if name in ("quality_paired_comparison", "quality_provenance_bound"):
                # Fixed by contract / env; adapters.thresholds cannot loosen them.
                continue
            if isinstance(value, bool):
                raise ValueError(f"invalid quality threshold {name}: {value!r}")
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(
                    f"invalid quality threshold {name}: {value!r}"
                ) from None
            if not math.isfinite(number):
                raise ValueError(f"invalid quality threshold {name}: {value!r}")
            if name == "quality_sample_count":
                if number < 0.0:
                    raise ValueError(
                        f"invalid quality threshold {name}: {value!r}"
                    )
                thresholds[name] = max(thresholds[name], number)
                continue
            if name == "quality_score_delta":
                if not -1.0 <= number <= 1.0:
                    raise ValueError(
                        f"invalid quality threshold {name}: {value!r} (expected -1..1)"
                    )
                thresholds[name] = number
                continue
            if name not in thresholds:
                continue
            if not 0.0 <= number <= 1.0:
                raise ValueError(
                    f"invalid quality threshold {name}: {value!r} (expected 0..1)"
                )
            thresholds[name] = number
    return thresholds


def has_quality_metrics(metrics: Mapping[str, Any] | None) -> bool:
    if not isinstance(metrics, Mapping):
        return False
    return any(
        str(key).startswith("quality_") and str(key) != "quality_judgement"
        for key in metrics
    )


def canonical_quality_samples_dir(data_root: Path, job_id: Any) -> Path:
    return (
        Path(data_root).resolve()
        / QUALITY_SAMPLES_RELATIVE_DIR
        / str(job_id)
        / QUALITY_SAMPLES_SUBDIR
    ).resolve()


def _resolve_within_root(data_root: Path, raw: Any, label: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise QualitySamplesError(f"{label} path is empty")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = data_root / candidate
    candidate = candidate.resolve()
    if not candidate.is_relative_to(data_root):
        raise QualitySamplesError(f"{label} escapes data_root")
    return candidate


def _sha256_file(path: Path) -> tuple[str, bytes]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), data


def _manifest_sample_list(document: Any) -> list[Any] | None:
    if isinstance(document, list):
        return document
    if isinstance(document, Mapping):
        for key in ("sample_pairs", "samples", "pairs", "items"):
            value = document.get(key)
            if isinstance(value, list):
                return value
    return None


def load_quality_samples_for_validation(
    data_root: str | os.PathLike[str],
    job_id: Any,
    request: Mapping[str, Any],
    *,
    artifact_sha256: Any,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve and validate sample pairs for a quality evaluation request.

    Returns a normalized record with per-image sha256 values and provenance.
    Caller-supplied pairs are accepted for evaluation/reporting but recorded as
    ``caller_supplied``; only a canonical job-bound manifest under
    ``training/jobs/<job_id>/quality_samples/`` whose ``source`` is
    ``server_sampled``/``job_artifacts`` and whose ``artifact_sha256`` matches
    the job artifact is marked ``job_artifacts``.
    """

    root = Path(data_root).expanduser().resolve()
    source = dict(os.environ if env is None else env)
    raw_pairs: Any = request.get("sample_pairs")
    manifest_path: Path | None = None
    manifest_sha256: str | None = None
    provenance = QUALITY_PROVENANCE_CALLER
    claim_ignored = False
    canonical_dir = canonical_quality_samples_dir(root, job_id)
    if raw_pairs is None or (isinstance(raw_pairs, list) and not raw_pairs):
        manifest_raw = request.get("samples_manifest") or source.get(
            "TELA_EVALUATOR_SAMPLES_MANIFEST"
        )
        if not manifest_raw or not str(manifest_raw).strip():
            raise QualitySamplesError(
                "quality evaluation requires sample_pairs or samples_manifest"
            )
        manifest_path = _resolve_within_root(
            root, manifest_raw, "samples_manifest"
        )
        if not manifest_path.is_file():
            raise QualitySamplesError(
                f"samples_manifest does not exist: {manifest_path.name}"
            )
        manifest_bytes = manifest_path.read_bytes()
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        try:
            document = json.loads(manifest_bytes.decode("utf8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QualitySamplesError(
                f"samples_manifest is invalid JSON: {exc}"
            ) from None
        canonical = manifest_path.is_relative_to(canonical_dir)
        claims_server = (
            isinstance(document, Mapping)
            and str(document.get("source") or document.get("sample_source") or "")
            .strip()
            .lower()
            in ("server_sampled", "job_artifacts")
        )
        claim_ignored = bool(claims_server and not canonical)
        if claims_server and canonical:
            if str(document.get("job_id") or "").strip() != str(job_id):
                raise QualitySamplesError(
                    "server_sampled manifest job_id does not match this job"
                )
            declared_artifact = str(
                document.get("artifact_sha256")
                or document.get("model_sha256")
                or ""
            ).strip().lower()
            expected_artifact = str(artifact_sha256 or "").strip().lower()
            if not expected_artifact or declared_artifact != expected_artifact:
                raise QualitySamplesError(
                    "server_sampled manifest artifact_sha256 does not match job artifact"
                )
            raw_pairs = _manifest_sample_list(document)
            if not isinstance(raw_pairs, list) or not raw_pairs:
                raise QualitySamplesError(
                    "server_sampled manifest has no samples"
                )
            provenance = QUALITY_PROVENANCE_JOB
        else:
            raw_pairs = _manifest_sample_list(document)
            if not isinstance(raw_pairs, list):
                raise QualitySamplesError(
                    "samples_manifest must be a JSON list or an object with "
                    "samples/sample_pairs"
                )
    if not isinstance(raw_pairs, list):
        raise QualitySamplesError("sample_pairs must be a list")
    if not raw_pairs:
        raise QualitySamplesError("no paired samples provided (sample_pairs is empty)")
    if len(raw_pairs) > MAX_QUALITY_SAMPLES_SCHEMA:
        raise QualitySamplesError(
            f"too many paired samples ({len(raw_pairs)} > {MAX_QUALITY_SAMPLES_SCHEMA})"
        )
    prompt_set = request.get("eval_set")
    prompts = [str(item) for item in prompt_set] if isinstance(prompt_set, list) else []
    samples: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_shas: dict[str, str] = {}
    for index, item in enumerate(raw_pairs):
        if not isinstance(item, Mapping):
            raise QualitySamplesError(f"sample pair {index} must be an object")
        sample_id = str(item.get("id") or f"pair_{index + 1:03d}").strip()
        if not sample_id:
            raise QualitySamplesError(f"sample pair {index} has an empty id")
        if sample_id in seen_ids:
            raise QualitySamplesError(f"duplicate sample pair id {sample_id!r}")
        seen_ids.add(sample_id)
        base_raw = (
            item.get("base_image")
            or item.get("base")
            or item.get("base_path")
            or ""
        )
        candidate_raw = (
            item.get("candidate_image")
            or item.get("candidate")
            or item.get("lora_image")
            or item.get("lora")
            or ""
        )
        if not str(base_raw).strip() or not str(candidate_raw).strip():
            raise QualitySamplesError(
                f"sample pair {sample_id} requires both base_image and candidate_image"
            )
        base_path = _resolve_within_root(
            root, base_raw, f"sample {sample_id} base_image"
        )
        candidate_path = _resolve_within_root(
            root, candidate_raw, f"sample {sample_id} candidate_image"
        )
        for role, path in (("base", base_path), ("candidate", candidate_path)):
            if not path.is_file():
                raise QualitySamplesError(
                    f"sample {sample_id} {role} image does not exist: {path.name}"
                )
            size = path.stat().st_size
            if size <= 0:
                raise QualitySamplesError(
                    f"sample {sample_id} {role} image is empty: {path.name}"
                )
            if size > MAX_QUALITY_IMAGE_BYTES:
                raise QualitySamplesError(
                    f"sample {sample_id} {role} image is too large: {path.name}"
                )
        base_sha, base_data = _sha256_file(base_path)
        candidate_sha, candidate_data = _sha256_file(candidate_path)
        for role, data in (("base", base_data), ("candidate", candidate_data)):
            if not (
                data.startswith(_PNG_MAGIC) or data.startswith(_JPEG_MAGIC)
            ):
                raise QualitySamplesError(
                    f"sample {sample_id} {role} image must be PNG or JPEG"
                )
        if base_sha == candidate_sha:
            raise QualitySamplesError(
                f"sample {sample_id} base and candidate images are identical"
            )
        if provenance == QUALITY_PROVENANCE_JOB:
            if (
                not base_path.is_relative_to(canonical_dir)
                or not candidate_path.is_relative_to(canonical_dir)
            ):
                raise QualitySamplesError(
                    f"server_sampled sample {sample_id} image escapes the job "
                    "quality_samples directory"
                )
            declared_base = str(item.get("base_sha256") or "").strip().lower()
            declared_candidate = str(
                item.get("candidate_sha256") or ""
            ).strip().lower()
            if not declared_base or not declared_candidate:
                raise QualitySamplesError(
                    f"server_sampled sample {sample_id} requires "
                    "base_sha256/candidate_sha256"
                )
            if declared_base != base_sha or declared_candidate != candidate_sha:
                raise QualitySamplesError(
                    f"server_sampled sample {sample_id} image sha256 mismatch"
                )
        for role, digest in (("base", base_sha), ("candidate", candidate_sha)):
            if digest in seen_shas:
                raise QualitySamplesError(
                    f"duplicate image content detected: sample {sample_id} {role} "
                    f"matches {seen_shas[digest]}"
                )
            seen_shas[digest] = f"sample {sample_id} {role}"
        prompt_raw = item.get("prompt")
        if not isinstance(prompt_raw, str) or not prompt_raw.strip():
            prompt_raw = prompts[index] if index < len(prompts) else ""
        samples.append(
            {
                "id": sample_id,
                "index": index,
                "prompt": str(prompt_raw).strip()[:4000],
                "base_path": base_path,
                "candidate_path": candidate_path,
                "base_sha256": base_sha,
                "candidate_sha256": candidate_sha,
            }
        )
    manifest_rel = (
        manifest_path.relative_to(root).as_posix()
        if manifest_path is not None and manifest_path.is_relative_to(root)
        else (str(manifest_path) if manifest_path is not None else None)
    )
    return {
        "samples": samples,
        "sample_provenance": provenance,
        "samples_manifest_sha256": manifest_sha256,
        "samples_manifest_path": manifest_rel,
        "server_manifest": provenance == QUALITY_PROVENANCE_JOB,
        "claim_ignored": claim_ignored,
        "unique_image_count": len(seen_shas),
    }
