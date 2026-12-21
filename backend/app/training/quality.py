"""Quality-grade evaluator helpers: paired A/B VLM rubric contract and gate.

The structural evaluator (``scripts/adapters/training_eval.py``) is
deliberately not a quality judge.  The quality evaluator
(``scripts/adapters/training_eval_quality.py``) emits ``score_grade="quality"``
plus ``quality_*`` metrics from a blinded paired comparison of base vs
candidate samples.  This module centralises the metric names and the
anti-gaming promotion gate shared by ``CommandEvaluatorAdapter``,
``skills.run_eval`` and ``serializers.serialize_eval``:

* paired comparison is mandatory (``quality_paired_comparison`` threshold 1.0),
* a minimum number of paired samples is required
  (``TELA_QUALITY_MIN_SAMPLES``, default 4),
* configurable thresholds apply to the mean score, paired win rate and the
  minimum rubric dimension score (``TELA_QUALITY_MIN_SCORE`` default 0.70,
  ``TELA_QUALITY_MIN_WIN_RATE`` default 0.60,
  ``TELA_QUALITY_MIN_DIMENSION_SCORE`` default 0.60).
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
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
)
QUALITY_COUNT_KEYS = (
    "quality_sample_count",
    "quality_candidate_wins",
    "quality_base_wins",
    "quality_ties",
)
QUALITY_METRIC_KEYS = (
    *QUALITY_CORE_KEYS,
    *QUALITY_COUNT_KEYS,
    "quality_base_mean_score",
    "quality_score_delta",
    "quality_strict_win_rate",
    "quality_paired_comparison",
)
QUALITY_GATE_KEYS = (
    "quality_mean_score",
    "quality_win_rate",
    "quality_min_dimension_score",
    "quality_sample_count",
    "quality_paired_comparison",
)
DEFAULT_QUALITY_MIN_SCORE = 0.70
DEFAULT_QUALITY_MIN_WIN_RATE = 0.60
DEFAULT_QUALITY_MIN_DIMENSION_SCORE = 0.60
DEFAULT_QUALITY_MIN_SAMPLES = 4
MAX_QUALITY_SAMPLES = 64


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


def quality_min_samples(env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return int(
        _env_number(
            source,
            "TELA_QUALITY_MIN_SAMPLES",
            float(DEFAULT_QUALITY_MIN_SAMPLES),
            minimum=1,
            maximum=float(MAX_QUALITY_SAMPLES),
            integer=True,
        )
    )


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
        "quality_sample_count": float(quality_min_samples(source)),
        "quality_paired_comparison": 1.0,
    }
    overrides = getattr(adapters, "thresholds", None) or {}
    if isinstance(overrides, Mapping):
        for key, value in overrides.items():
            name = str(key)
            if not name.startswith("quality_"):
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
            thresholds[name] = number
    return thresholds


def has_quality_metrics(metrics: Mapping[str, Any] | None) -> bool:
    if not isinstance(metrics, Mapping):
        return False
    return any(
        str(key).startswith("quality_") and str(key) != "quality_judgement"
        for key in metrics
    )
