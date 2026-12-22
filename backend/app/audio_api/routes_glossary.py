"""Per-series translation glossary endpoints (fixed character/term wording)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..core.auth import Principal, require
from ..core.errors import Error
from .common import OptionalKey, ensure_ready, now_iso, run_write
from .glossary import (
    GLOSSARY_SCHEMA,
    MAX_GLOSSARY_ALIASES,
    MAX_GLOSSARY_ENTRIES,
    MAX_GLOSSARY_TERM_CHARS,
    GlossaryError,
    load_series_glossary_row,
    parse_glossary_flexible,
    save_series_glossary,
)

router = APIRouter(dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require("read"))]
Producer = Annotated[Principal, Depends(require("produce"))]


class GlossaryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_GLOSSARY_TERM_CHARS,
        ),
    ]
    target: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_GLOSSARY_TERM_CHARS,
        ),
    ]
    aliases: list[
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=MAX_GLOSSARY_TERM_CHARS,
            ),
        ]
    ] = Field(default_factory=list, max_length=MAX_GLOSSARY_ALIASES)
    case_sensitive: bool = True
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class GlossaryReplaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[GlossaryItem] = Field(
        default_factory=list, max_length=MAX_GLOSSARY_ENTRIES
    )


def _series_row(db, series_id: str, user: Principal):
    row = db.execute("SELECT id FROM series WHERE id=?", (series_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="series", id=series_id)
    user.check(series_id)
    return row


@router.get("/series/{series_id}/glossary")
def get_series_glossary(request: Request, series_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        _series_row(db, series_id, user)
        row = load_series_glossary_row(db, series_id)
    if row is None:
        return {
            "schema": GLOSSARY_SCHEMA,
            "series_id": series_id,
            "entries": [],
            "count": 0,
            "version": 0,
            "updated_by": None,
            "updated_at": None,
        }
    return {"schema": GLOSSARY_SCHEMA, **row}


@router.put("/series/{series_id}/glossary")
def put_series_glossary(
    request: Request,
    series_id: str,
    user: Producer,
    body: GlossaryReplaceRequest,
    key: OptionalKey = None,
):
    try:
        entries = parse_glossary_flexible([item.model_dump() for item in body.entries])
    except GlossaryError as exc:
        raise Error("invalid_input", 422, fields=["entries"], detail=str(exc)) from exc
    payload = body.model_dump(mode="json")
    content = ["PUT", f"/api/v1/series/{series_id}/glossary", payload]

    def action(db):
        _series_row(db, series_id, user)
        saved = save_series_glossary(
            db,
            series_id,
            entries,
            updated_by=getattr(user, "agent", None),
            now=now_iso(),
        )
        return {"schema": GLOSSARY_SCHEMA, **saved}, 200

    return run_write(request, user, key, content, action)


@router.delete("/series/{series_id}/glossary")
def delete_series_glossary(
    request: Request,
    series_id: str,
    user: Producer,
    key: OptionalKey = None,
):
    content = ["DELETE", f"/api/v1/series/{series_id}/glossary", {}]

    def action(db):
        _series_row(db, series_id, user)
        saved = save_series_glossary(
            db,
            series_id,
            (),
            updated_by=getattr(user, "agent", None),
            now=now_iso(),
        )
        return {"schema": GLOSSARY_SCHEMA, **saved}, 200

    return run_write(request, user, key, content, action)
