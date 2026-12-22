"""Term glossary support for dialogue / subtitle translation.

Glossary entries pin fixed translations for character names, places and
franchise terminology (for example ``Ollie -> 奥利`` or ``Stella -> 斯特拉``).
They can be supplied per request or persisted per series and are merged with
request entries taking precedence.

The translation pipeline:

* injects the relevant entries into the provider prompt (system prompt + JSON
  body) so the model uses the exact target wording;
* validates every translated line whose source text contains a glossary term
  (or alias) and requires the target wording to appear;
* optionally performs one repair pass per batch listing the exact missing
  terms;
* optionally back-translates the result and reports similarity / source-term
  retention for consistency checks.

Modes: ``off`` (no checks), ``warn`` (report violations in metadata) and
``enforce`` (fail with ``adapter_invalid_output`` when violations remain).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

MAX_GLOSSARY_ENTRIES = 200
MAX_GLOSSARY_TERM_CHARS = 100
MAX_GLOSSARY_ALIASES = 8
GLOSSARY_MODES = ("off", "warn", "enforce")
GLOSSARY_SCHEMA = "tela.audio.glossary.v1"


class GlossaryError(ValueError):
    """Invalid glossary payload."""


@dataclass(frozen=True)
class GlossaryEntry:
    source: str
    target: str
    aliases: tuple[str, ...] = ()
    case_sensitive: bool = True
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
        }
        if self.aliases:
            payload["aliases"] = list(self.aliases)
        if not self.case_sensitive:
            payload["case_sensitive"] = False
        if self.notes:
            payload["notes"] = self.notes
        return payload

    def source_terms(self) -> tuple[str, ...]:
        return (self.source, *self.aliases)


def _clean_term(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise GlossaryError(f"glossary {field_name} must be a string")
    text = value.strip()
    if not text:
        raise GlossaryError(f"glossary {field_name} must not be empty")
    if len(text) > MAX_GLOSSARY_TERM_CHARS:
        raise GlossaryError(
            f"glossary {field_name} exceeds {MAX_GLOSSARY_TERM_CHARS} characters"
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise GlossaryError(f"glossary {field_name} must not contain control characters")
    return text


def _coerce_entry(raw: Any) -> GlossaryEntry:
    if isinstance(raw, GlossaryEntry):
        return raw
    dump = getattr(raw, "model_dump", None)
    if callable(dump) and not isinstance(raw, (Mapping, str, bytes)):
        raw = dump()
    if isinstance(raw, Mapping):
        source = _clean_term(raw.get("source", raw.get("from", raw.get("term"))), "source")
        target = _clean_term(raw.get("target", raw.get("to", raw.get("translation"))), "target")
        aliases_raw = raw.get("aliases")
        aliases: list[str] = []
        if aliases_raw is not None:
            if not isinstance(aliases_raw, Sequence) or isinstance(aliases_raw, (bytes, bytearray)):
                raise GlossaryError("glossary aliases must be a string array")
            if isinstance(aliases_raw, str):
                raise GlossaryError("glossary aliases must be a string array")
            if len(aliases_raw) > MAX_GLOSSARY_ALIASES:
                raise GlossaryError(f"glossary entry supports at most {MAX_GLOSSARY_ALIASES} aliases")
            for alias in aliases_raw:
                cleaned = _clean_term(alias, "alias")
                if cleaned not in aliases and cleaned != source:
                    aliases.append(cleaned)
        case_sensitive = raw.get("case_sensitive", True)
        if not isinstance(case_sensitive, bool):
            raise GlossaryError("glossary case_sensitive must be a boolean")
        notes_raw = raw.get("notes")
        notes = None
        if notes_raw is not None:
            if not isinstance(notes_raw, str):
                raise GlossaryError("glossary notes must be a string")
            notes = notes_raw.strip()[:500] or None
        return GlossaryEntry(
            source=source,
            target=target,
            aliases=tuple(aliases),
            case_sensitive=case_sensitive,
            notes=notes,
        )
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        if len(raw) != 2:
            raise GlossaryError("glossary pair must contain [source, target]")
        return GlossaryEntry(
            source=_clean_term(raw[0], "source"),
            target=_clean_term(raw[1], "target"),
        )
    raise GlossaryError("glossary entries must be objects or [source, target] pairs")


def parse_glossary(raw: Any) -> tuple[GlossaryEntry, ...]:
    """Normalize mapping / list payloads into validated glossary entries."""

    if raw is None:
        return ()
    items: list[Any]
    if isinstance(raw, Mapping):
        if "entries" in raw and isinstance(raw.get("entries"), Sequence) and not isinstance(
            raw.get("entries"), (str, bytes, bytearray)
        ):
            items = list(raw["entries"])
        else:
            items = []
            for source, value in raw.items():
                if isinstance(value, Mapping):
                    entry = {"source": source, **dict(value)}
                else:
                    entry = {"source": source, "target": value}
                items.append(entry)
    elif isinstance(raw, str):
        raise GlossaryError("glossary must be an object or an array of entries")
    elif isinstance(raw, Sequence):
        items = list(raw)
    else:
        raise GlossaryError("glossary must be an object or an array of entries")
    if len(items) > MAX_GLOSSARY_ENTRIES:
        raise GlossaryError(f"glossary supports at most {MAX_GLOSSARY_ENTRIES} entries")
    entries: list[GlossaryEntry] = []
    seen: dict[tuple[str, bool], int] = {}
    for item in items:
        entry = _coerce_entry(item)
        key = (entry.source.casefold(), entry.case_sensitive)
        if key in seen:
            # Later duplicate overrides the earlier target but keeps aliases order.
            entries[seen[key]] = entry
        else:
            seen[key] = len(entries)
            entries.append(entry)
    return tuple(entries)


def normalize_glossary_mode(value: Any, default: str = "enforce") -> str:
    if value is None:
        return default
    mode = str(value).strip().lower()
    if not mode:
        return default
    if mode not in GLOSSARY_MODES:
        raise GlossaryError(
            f"invalid glossary_mode={value!r}; expected one of {', '.join(GLOSSARY_MODES)}"
        )
    return mode


def merge_glossary(
    base: Sequence[GlossaryEntry],
    override: Sequence[GlossaryEntry],
) -> tuple[GlossaryEntry, ...]:
    """Merge series glossary with request glossary (request entries win)."""

    merged: dict[tuple[str, bool], GlossaryEntry] = {}
    for entry in base:
        merged[(entry.source.casefold(), entry.case_sensitive)] = entry
    for entry in override:
        merged[(entry.source.casefold(), entry.case_sensitive)] = entry
    return tuple(merged.values())


def _term_pattern(term: str, case_sensitive: bool) -> re.Pattern[str]:
    escaped = re.escape(term)
    # Word-boundary matching for Latin terms avoids ``Ollie`` matching
    # ``collie`` / ``ollies``; CJK terms use plain substring matching.
    if re.match(r"^[A-Za-z0-9][A-Za-z0-9 _.'-]*$", term):
        body = rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    else:
        body = escaped
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(body, flags)


def term_present(text: str, term: str, *, case_sensitive: bool = True) -> bool:
    if not isinstance(text, str) or not text or not term:
        return False
    return bool(_term_pattern(term, case_sensitive).search(text))


def glossary_term_hits(text: str, entry: GlossaryEntry) -> list[str]:
    return [
        term
        for term in entry.source_terms()
        if term_present(text, term, case_sensitive=entry.case_sensitive)
    ]


def relevant_entries(
    texts: Sequence[str],
    entries: Sequence[GlossaryEntry],
) -> tuple[GlossaryEntry, ...]:
    """Filter entries whose source terms appear in the given lines."""

    relevant: list[GlossaryEntry] = []
    for entry in entries:
        if any(glossary_term_hits(text, entry) for text in texts):
            relevant.append(entry)
    return tuple(relevant)


def parse_glossary_flexible(raw: Any) -> tuple[GlossaryEntry, ...]:
    """Parsing tolerant of Pydantic models (``model_dump``)."""

    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        if "entries" in raw and isinstance(raw.get("entries"), Sequence) and not isinstance(
            raw.get("entries"), (str, bytes, bytearray)
        ):
            candidates = list(raw["entries"])
        elif any(key in raw for key in ("source", "from", "term")):
            candidates = [raw]
        else:
            return parse_glossary(raw)
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        candidates = list(raw)
    else:
        candidates = [raw]
    normalized = []
    for item in candidates:
        dump = getattr(item, "model_dump", None)
        if callable(dump):
            item = dump()
        normalized.append(item)
    return parse_glossary(normalized)


def validate_glossary_field(value: Any) -> list[dict[str, Any]] | None:
    """Pydantic field validator helper: normalize to JSON-friendly dicts."""

    if value is None:
        return None
    try:
        entries = parse_glossary_flexible(value)
    except GlossaryError as exc:
        raise ValueError(str(exc)) from exc
    return [entry.to_dict() for entry in entries]


def resolve_series_glossary(
    db,
    series_id: str | None,
    request_glossary: Any = None,
) -> tuple[GlossaryEntry, ...]:
    """Series glossary first, then request entries (request overrides)."""

    base = load_series_glossary(db, series_id)
    override = parse_glossary_flexible(request_glossary)
    if not base:
        return override
    if not override:
        return base
    return merge_glossary(base, override)


@dataclass(frozen=True)
class GlossaryViolation:
    line_index: int
    source_term: str
    target_term: str
    source_text: str
    translated_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_index": self.line_index,
            "source_term": self.source_term,
            "target_term": self.target_term,
            "code": "missing_glossary_term",
        }


@dataclass
class GlossaryValidation:
    entries: tuple[GlossaryEntry, ...] = ()
    matched_lines: list[int] = field(default_factory=list)
    term_hits: int = 0
    violations: list[GlossaryViolation] = field(default_factory=list)
    mode: str = "enforce"

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "term_count": len(self.entries),
            "entries": [entry.to_dict() for entry in self.entries],
            "matched_lines": list(self.matched_lines),
            "term_hits": self.term_hits,
            "violation_count": len(self.violations),
            "violations": [violation.to_dict() for violation in self.violations],
            "consistent": self.ok,
        }


def validate_glossary_translation(
    source_texts: Sequence[str],
    translated_texts: Sequence[str],
    entries: Sequence[GlossaryEntry],
    *,
    mode: str = "enforce",
) -> GlossaryValidation:
    """Check that every source glossary term maps to its fixed target term."""

    validation = GlossaryValidation(entries=tuple(entries), mode=mode)
    if not entries or mode == "off":
        return validation
    for line_index, (source, translated) in enumerate(
        zip(source_texts, translated_texts, strict=False)
    ):
        line_matched = False
        for entry in entries:
            hits = glossary_term_hits(source, entry)
            if not hits:
                continue
            line_matched = True
            validation.term_hits += len(hits)
            if not term_present(
                translated, entry.target, case_sensitive=entry.case_sensitive
            ):
                validation.violations.append(
                    GlossaryViolation(
                        line_index=line_index,
                        source_term=entry.source,
                        target_term=entry.target,
                        source_text=source,
                        translated_text=translated,
                    )
                )
        if line_matched:
            validation.matched_lines.append(line_index)
    return validation


def glossary_prompt_lines(entries: Sequence[GlossaryEntry]) -> str:
    lines: list[str] = []
    for entry in entries:
        targets = f"{entry.source} -> {entry.target}"
        if entry.aliases:
            targets += f" (aliases: {', '.join(entry.aliases)})"
        if entry.notes:
            targets += f" [{entry.notes}]"
        lines.append(f"- {targets}")
    return "\n".join(lines)


def glossary_payload(entries: Sequence[GlossaryEntry]) -> list[dict[str, Any]]:
    return [
        {
            "source": entry.source,
            "target": entry.target,
            **({"aliases": list(entry.aliases)} if entry.aliases else {}),
            **({"case_sensitive": False} if not entry.case_sensitive else {}),
            **({"notes": entry.notes} if entry.notes else {}),
        }
        for entry in entries
    ]


def repair_instructions(violations: Sequence[GlossaryViolation]) -> list[dict[str, Any]]:
    return [
        {
            "line_index": violation.line_index,
            "source_term": violation.source_term,
            "required_target": violation.target_term,
            "message": (
                f"Line {violation.line_index} mentions {violation.source_term!r}; "
                f"its translation MUST contain {violation.target_term!r} verbatim."
            ),
        }
        for violation in violations
    ]


def validate_back_translation(
    source_texts: Sequence[str],
    back_translations: Sequence[str],
    entries: Sequence[GlossaryEntry],
    *,
    min_similarity: float = 0.45,
) -> dict[str, Any]:
    """Compare back-translated lines with the source and check term retention."""

    similarities: list[float] = []
    retention: list[dict[str, Any]] = []
    term_violations: list[dict[str, Any]] = []
    for index, (source, back) in enumerate(
        zip(source_texts, back_translations, strict=False)
    ):
        similarities.append(
            round(
                SequenceMatcher(
                    None,
                    _normalize_for_compare(source),
                    _normalize_for_compare(back),
                ).ratio(),
                4,
            )
        )
        for entry in entries:
            hits = glossary_term_hits(source, entry)
            if not hits:
                continue
            retained = any(
                term_present(back, term, case_sensitive=False)
                for term in entry.source_terms()
            )
            retention.append(
                {
                    "line_index": index,
                    "source_term": entry.source,
                    "retained": retained,
                }
            )
            if not retained:
                term_violations.append(
                    {
                        "line_index": index,
                        "source_term": entry.source,
                        "expected_target": entry.target,
                        "code": "back_translation_lost_term",
                    }
                )
    mean_similarity = (
        round(sum(similarities) / len(similarities), 4) if similarities else None
    )
    min_sim = round(min(similarities), 4) if similarities else None
    retained_count = sum(1 for item in retention if item["retained"])
    passed = (
        bool(similarities)
        and (mean_similarity or 0.0) >= min_similarity
        and not term_violations
    )
    return {
        "checked_lines": len(source_texts),
        "back_translated_lines": len(back_translations),
        "mean_similarity": mean_similarity,
        "min_similarity": min_sim,
        "similarities": similarities,
        "glossary_terms_checked": len(retention),
        "glossary_terms_retained": retained_count,
        "glossary_retention": (
            round(retained_count / len(retention), 4) if retention else None
        ),
        "glossary_violations": term_violations,
        "min_similarity_threshold": min_similarity,
        "passed": passed,
    }


def _normalize_for_compare(text: str) -> str:
    lowered = str(text or "").casefold()
    return "".join(ch for ch in lowered if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


# ---------------------------------------------------------------------------
# Series glossary persistence (table created by ``audio_api.migrations``)
# ---------------------------------------------------------------------------


def load_series_glossary(db, series_id: str | None) -> tuple[GlossaryEntry, ...]:
    if not series_id:
        return ()
    row = db.execute(
        "SELECT entries_json FROM series_glossary WHERE series_id=?", (series_id,)
    ).fetchone()
    if row is None:
        return ()
    raw = row["entries_json"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]
    try:
        import json

        parsed = json.loads(raw) if isinstance(raw, str) else raw
        return parse_glossary(parsed)
    except (ValueError, TypeError, GlossaryError):
        return ()


def load_series_glossary_row(db, series_id: str) -> dict[str, Any] | None:
    row = db.execute(
        "SELECT entries_json, version, updated_by, updated_at FROM series_glossary "
        "WHERE series_id=?",
        (series_id,),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    try:
        import json

        entries = parse_glossary(json.loads(data.get("entries_json") or "[]"))
    except (ValueError, TypeError, GlossaryError):
        entries = ()
    return {
        "series_id": series_id,
        "entries": [entry.to_dict() for entry in entries],
        "count": len(entries),
        "version": int(data.get("version") or 1),
        "updated_by": data.get("updated_by"),
        "updated_at": data.get("updated_at"),
    }


def save_series_glossary(
    db,
    series_id: str,
    entries: Sequence[GlossaryEntry],
    *,
    updated_by: str | None,
    now: str,
) -> dict[str, Any]:
    import json

    existing = db.execute(
        "SELECT version FROM series_glossary WHERE series_id=?", (series_id,)
    ).fetchone()
    version = int(existing["version"] or 1) + 1 if existing is not None else 1
    payload = json.dumps(
        [entry.to_dict() for entry in entries],
        ensure_ascii=False,
        sort_keys=True,
    )
    if existing is None:
        db.execute(
            "INSERT INTO series_glossary(series_id, entries_json, version, updated_by, "
            "updated_at) VALUES(?,?,?,?,?)",
            (series_id, payload, version, updated_by, now),
        )
    else:
        db.execute(
            "UPDATE series_glossary SET entries_json=?, version=?, updated_by=?, "
            "updated_at=? WHERE series_id=?",
            (payload, version, updated_by, now, series_id),
        )
    return load_series_glossary_row(db, series_id) or {
        "series_id": series_id,
        "entries": [],
        "count": 0,
        "version": version,
        "updated_by": updated_by,
        "updated_at": now,
    }


__all__ = [
    "GLOSSARY_MODES",
    "GLOSSARY_SCHEMA",
    "MAX_GLOSSARY_ALIASES",
    "MAX_GLOSSARY_ENTRIES",
    "MAX_GLOSSARY_TERM_CHARS",
    "GlossaryEntry",
    "GlossaryError",
    "GlossaryValidation",
    "GlossaryViolation",
    "glossary_payload",
    "glossary_prompt_lines",
    "glossary_term_hits",
    "load_series_glossary",
    "load_series_glossary_row",
    "merge_glossary",
    "normalize_glossary_mode",
    "parse_glossary",
    "parse_glossary_flexible",
    "relevant_entries",
    "repair_instructions",
    "resolve_series_glossary",
    "save_series_glossary",
    "term_present",
    "validate_back_translation",
    "validate_glossary_field",
    "validate_glossary_translation",
]
