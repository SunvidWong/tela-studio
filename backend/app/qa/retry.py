"""Seed-retry decision helpers for multi-seed render/QA runners.

A runner that renders the same prompt with several seeds and accepts the first
QA-green result has no way to tell a *random* miss from a *systematic* one.
The EP003 s3 diagnosis
(``evals/daily-english-pipe/EP003-S03-SILENCE.md`` section 5.3) recorded the
cost: seven seeds, 41.5 minutes of GPU time, and every single one failed on the
exact same ``L1/silence`` warning — a prompt-level problem that no amount of
reseeding can fix.

This module turns a QA report into a stable *outcome signature* (which checks
came back WARN or FAIL, regardless of timestamps or scores) and answers one
question for the runner: given the signatures seen so far, is another seed
still worth the GPU time?

Design notes
------------
* The signature deliberately ignores measured values, timecodes and scores.
  Two seeds "fail the same way" when the set of non-PASS checks matches, even
  though the silent segments sit at different timestamps.
* A green result has an empty signature; :func:`should_stop_seed_retry` never
  asks to stop on one, so a runner can feed every attempt in unconditionally.
* Errored/unparsable reports produce the sentinel ``qa_error`` token rather
  than an empty signature, so a crash loop is also detected as repetition
  instead of being mistaken for a pass.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .models import QAStatus

__all__ = [
    "DEFAULT_REPEAT_THRESHOLD",
    "ERROR_TOKEN",
    "SeedRetryDecision",
    "outcome_digest",
    "outcome_signature",
    "outcome_tokens",
    "should_stop_seed_retry",
]

#: Stop after this many consecutive identical non-green outcomes (the second
#: identical seed is already proof that reseeding is not the lever).
DEFAULT_REPEAT_THRESHOLD = 2

#: Token used when a report could not be read or produced no checks at all.
ERROR_TOKEN = "error:qa_error"

_NON_PASS = (QAStatus.FAIL.value, QAStatus.WARN.value)


def outcome_tokens(report: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Sorted ``"<severity>:<layer>/<check_id>"`` tokens for every non-PASS check.

    Returns an empty tuple for a fully green report and ``(ERROR_TOKEN,)`` when
    the report is missing or carries no checks.
    """
    if not isinstance(report, Mapping):
        return (ERROR_TOKEN,)
    checks = report.get("checks")
    if not isinstance(checks, Sequence) or isinstance(checks, (str, bytes)):
        return (ERROR_TOKEN,)
    tokens: set[str] = set()
    seen_any = False
    for check in checks:
        if not isinstance(check, Mapping):
            continue
        seen_any = True
        status = str(check.get("status") or "").lower()
        if status not in _NON_PASS:
            continue
        check_id = str(check.get("id") or check.get("check_id") or "unknown")
        layer = str(check.get("layer") or "unknown")
        tokens.add(f"{status}:{layer}/{check_id}")
    if not seen_any:
        return (ERROR_TOKEN,)
    return tuple(sorted(tokens))


def outcome_digest(tokens: Iterable[str]) -> str:
    """Short, stable digest of an outcome token set (``"green"`` when empty)."""
    ordered = sorted({str(token) for token in tokens})
    if not ordered:
        return "green"
    payload = "\n".join(ordered).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()[:16]}"


def outcome_signature(report: Mapping[str, Any] | None) -> dict[str, Any]:
    """Report-embeddable fingerprint of the non-PASS checks.

    Runners compare ``digest`` across seeds; ``tokens`` keeps the comparison
    human-readable in logs and attempt summaries.
    """
    tokens = outcome_tokens(report)
    return {
        "digest": outcome_digest(tokens),
        "tokens": list(tokens),
        "fail_count": sum(1 for token in tokens if token.startswith(f"{QAStatus.FAIL.value}:")),
        "warn_count": sum(1 for token in tokens if token.startswith(f"{QAStatus.WARN.value}:")),
        "green": not tokens,
    }


@dataclass(frozen=True)
class SeedRetryDecision:
    """Whether a multi-seed runner should keep burning GPU time."""

    stop: bool
    reason: str
    repeats: int
    digest: str | None = None
    tokens: tuple[str, ...] = ()

    @property
    def systematic(self) -> bool:
        """True when the repetition points at a prompt/system problem."""
        return self.stop and self.reason == "identical_outcome_repeated"

    def message(self) -> str:
        if self.reason == "green":
            return "latest seed is green; no retry needed"
        if self.reason == "identical_outcome_repeated":
            detail = ", ".join(self.tokens) or "no checks"
            return (
                f"{self.repeats} consecutive seeds returned the identical non-pass set "
                f"({detail}); this is a prompt/system problem, not seed randomness — "
                "stop reseeding and fix the input"
            )
        if self.reason == "no_results":
            return "no QA results yet; run the first seed"
        return "outcomes still differ between seeds; another seed may land"

    def to_dict(self) -> dict[str, Any]:
        return {
            "stop": self.stop,
            "reason": self.reason,
            "repeats": self.repeats,
            "digest": self.digest,
            "tokens": list(self.tokens),
            "message": self.message(),
        }


def _as_tokens(result: Mapping[str, Any] | Sequence[str] | str | None) -> tuple[str, ...]:
    """Accept a QA report, a pre-built signature, a token list or a digest."""
    if isinstance(result, str):
        return () if result == "green" else (result,)
    if isinstance(result, Mapping):
        if "checks" in result:
            return outcome_tokens(result)
        tokens = result.get("tokens")
        if isinstance(tokens, Sequence) and not isinstance(tokens, (str, bytes)):
            return tuple(sorted(str(token) for token in tokens))
        digest = result.get("digest")
        if isinstance(digest, str):
            return () if digest == "green" else (digest,)
        return outcome_tokens(result)
    if isinstance(result, Sequence):
        return tuple(sorted(str(token) for token in result))
    return (ERROR_TOKEN,)


def should_stop_seed_retry(
    results: Sequence[Mapping[str, Any] | Sequence[str] | str | None],
    *,
    repeat_threshold: int = DEFAULT_REPEAT_THRESHOLD,
) -> SeedRetryDecision:
    """Decide whether reseeding is still worth it.

    ``results`` is the ordered list of QA outcomes for the seeds tried so far
    (newest last).  Each entry may be a QA report dict, an
    :func:`outcome_signature` mapping, a token sequence or a digest string.

    Stops when the newest ``repeat_threshold`` outcomes share one identical
    non-green signature — the EP003 s3 evidence that another seed only buys
    another identical WARN.
    """
    if repeat_threshold < 2:
        raise ValueError("repeat_threshold must be at least 2")
    if not results:
        return SeedRetryDecision(stop=False, reason="no_results", repeats=0)

    signatures = [_as_tokens(result) for result in results]
    latest = signatures[-1]
    if not latest:
        return SeedRetryDecision(
            stop=True, reason="green", repeats=0, digest="green", tokens=()
        )

    repeats = 1
    for previous in reversed(signatures[:-1]):
        if previous != latest:
            break
        repeats += 1

    if repeats >= repeat_threshold:
        return SeedRetryDecision(
            stop=True,
            reason="identical_outcome_repeated",
            repeats=repeats,
            digest=outcome_digest(latest),
            tokens=latest,
        )
    return SeedRetryDecision(
        stop=False,
        reason="outcome_changed",
        repeats=repeats,
        digest=outcome_digest(latest),
        tokens=latest,
    )
