"""Small text helpers for subtitle / dialogue reconciliation."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]", re.UNICODE)


def normalize_text(text: str | None) -> str:
    """Lowercase and drop punctuation/whitespace for fuzzy comparisons."""

    if not text:
        return ""
    return _NON_WORD_RE.sub("", str(text).lower())


def text_similarity(expected: str | None, actual: str | None) -> float:
    """SequenceMatcher ratio over normalized text, rounded to 4 decimals."""

    left = normalize_text(expected)
    right = normalize_text(actual)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return round(SequenceMatcher(None, left, right).ratio(), 4)


def _tokens(text: str | None) -> list[str]:
    return _TOKEN_RE.findall(str(text or "").lower())


def _edit_distance(left: list[str], right: list[str]) -> int:
    if not left:
        return len(right)
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for i, ltoken in enumerate(left, start=1):
        current = [i]
        for j, rtoken in enumerate(right, start=1):
            cost = 0 if ltoken == rtoken else 1
            current.append(min(current[j - 1] + 1, previous[j] + 1, previous[j - 1] + cost))
        previous = current
    return previous[-1]


def word_error_rate(expected: str | None, actual: str | None) -> float:
    """Normalized edit distance at word level (CJK tokens are characters)."""

    expected_tokens = _tokens(expected)
    actual_tokens = _tokens(actual)
    if not expected_tokens:
        return 0.0 if not actual_tokens else 1.0
    return round(min(1.0, _edit_distance(expected_tokens, actual_tokens) / len(expected_tokens)), 4)
