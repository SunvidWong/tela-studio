"""Voice card / consent routes (plan v4.7 module 19 & section 22)."""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from ..core.auth import Principal, require
from ..core.errors import Error
from ..providers.base import Usage
from .common import (
    OptionalKey,
    dumps,
    ensure_ready,
    fetch_voice,
    load_json,
    now_iso,
    require_any,
    run_write,
    validate_optional_path,
)
from .consent import (
    parse_consent_scope,
    parse_expiry,
    require_consent,
    validate_consent_scope,
)
from .serializers import serialize_approval, serialize_voice
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])

VoiceWriter = Annotated[Principal, Depends(require_any("voice", "train"))]
Voicer = Annotated[Principal, Depends(require("voice"))]
Reader = Annotated[Principal, Depends(require("read"))]

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
HashText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=8,
        max_length=256,
        pattern=r"^[A-Za-z0-9+/=_-]{8,256}$",
    ),
]


def _validate_metadata(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("metadata must be an object")
    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"metadata must be JSON-serializable: {exc}") from exc
    if len(encoded) > 16384:
        raise ValueError("metadata is too large")
    return value


class VoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short
    role: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    language: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=20)] = "en"
    description: Long | None = None
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    ref_audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    consent_hash: HashText | None = None
    consent_scope: list[str] = Field(default_factory=list)
    consent_signed_at: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    expires_at: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("consent_scope", mode="before")
    @classmethod
    def _scope(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            return parse_consent_scope(value)
        return value

    @field_validator("consent_scope")
    @classmethod
    def _scope_values(cls, value):
        return validate_consent_scope(value)

    @field_validator("expires_at")
    @classmethod
    def _expiry(cls, value):
        if value is None:
            return None
        parse_expiry(value)  # raises ValueError -> 422 invalid_input
        return value

    @field_validator("consent_signed_at")
    @classmethod
    def _signed_at(cls, value):
        if value is None:
            return None
        try:
            parse_expiry(value)
        except ValueError as exc:
            raise ValueError("consent_signed_at must be an ISO date/datetime") from exc
        return value

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value):
        return _validate_metadata(value)

    @model_validator(mode="after")
    def _consent_fields(self):
        if self.consent_hash:
            if not self.consent_scope:
                raise ValueError("consent_scope is required when consent_hash is set")
            if not self.expires_at:
                raise ValueError("expires_at is required when consent_hash is set")
        return self


class VoiceDesignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    language: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=20)] = "en"
    role: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value):
        return _validate_metadata(value)


class VoiceCloneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref_audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    description: Long | None = None
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value):
        return _validate_metadata(value)


class RevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


def _query_filter(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > 80 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise Error("invalid_input", 422, fields=[field])
    return text


@router.get("/voices")
def list_voices(
    request: Request,
    user: Reader,
    status: str | None = None,
    language: str | None = None,
    role: str | None = None,
):
    status = _query_filter(status, "status")
    language = _query_filter(language, "language")
    role = _query_filter(role, "role")
    with request.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM voice_profile WHERE (? IS NULL OR status=?) "
            "AND (? IS NULL OR language=?) AND (? IS NULL OR role=?) "
            "ORDER BY created_at DESC, id",
            (status, status, language, language, role, role),
        ).fetchall()
        return [serialize_voice(row) for row in rows]


@router.get("/voices/{voice_id}")
def get_voice(request: Request, voice_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return serialize_voice(fetch_voice(db, voice_id))


@router.post("/voices:design")
def design_voice(
    request: Request,
    user: VoiceWriter,
    body: VoiceDesignRequest,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json")
    content = ["POST", "/api/v1/voices:design", payload]

    def action(db):
        state = request.app.state
        adapters = state.audio_adapters
        designer = adapters.voice_designer
        provider = getattr(designer, "provider_id", body.provider or "fake-voice-design")
        model = getattr(designer, "model", "voice-design-fake")
        from .adapters import VoiceDesignRequest as AdapterDesignRequest

        adapter_request = AdapterDesignRequest(
            name=body.name,
            description=body.description,
            language=body.language,
            role=body.role,
            style=body.style,
            provider_hint=body.provider,
        )
        h = content_hash(payload)
        try:
            result = run_provider_call(
                adapters,
                task="voice.design",
                episode_id=None,
                series_id=None,
                provider=provider,
                model=model,
                estimate_usage=Usage(calls=1),
                data_types=("audio",),
                content_hash_value=h,
                call=lambda: designer.design(adapter_request),
            )
        except Exception as exc:
            raise Error(
                "provider_failed",
                502,
                provider=provider,
                detail=f"{type(exc).__name__}: {exc}"[:300],
            ) from exc
        now = now_iso()
        voice_id = "voice_" + uuid4().hex
        design_payload = dict(result.metadata or {})
        design_payload.setdefault("request", payload)
        design_payload.update(
            provider=result.provider,
            model=result.model,
            model_snapshot=result.model_snapshot,
            request_id=result.request_id,
        )
        db.execute(
            "INSERT INTO voice_profile(id,name,provider,consent_hash,consent_scope,expires_at,"
            "revoked_at,status,role,language,description,style,ref_audio_path,model,model_snapshot,"
            "clone_status,voice_design_json,metadata_json,consent_signed_at,created_by,created_at,updated_at) "
            "VALUES(?,?,?,NULL,'[]',NULL,NULL,'designed',?,?,?,?,NULL,?,?,NULL,?,?,NULL,?,?,?)",
            (
                voice_id,
                body.name,
                result.provider,
                body.role,
                body.language,
                body.description,
                result.metadata.get("style", body.style) if result.metadata else body.style,
                result.model,
                result.model_snapshot,
                dumps(design_payload),
                dumps(body.metadata),
                user.agent,
                now,
                now,
            ),
        )
        record_provider_call(
            db,
            task="voice.design",
            provider=result.provider,
            model=result.model,
            model_snapshot=result.model_snapshot,
            request_id=result.request_id,
            series_id=None,
            episode_id=None,
            content_hash_value=h,
            data_types=("audio",),
            usage=result.usage,
            cost_microcredits=result.cost_microcredits,
        )
        from ..core import events

        events.append(
            db,
            "voice.designed",
            voice_id,
            {
                "voice_id": voice_id,
                "provider": result.provider,
                "model": result.model,
                "language": body.language,
                "agent": user.agent,
            },
        )
        return (
            {
                "voice": serialize_voice(fetch_voice(db, voice_id)),
                "design": design_payload,
            },
            201,
        )

    return run_write(request, user, key, content, action)


@router.post("/voices")
def create_voice(
    request: Request,
    user: VoiceWriter,
    body: VoiceCreate,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json")
    content = ["POST", "/api/v1/voices", payload]

    def action(db):
        ref_audio_path = validate_optional_path(body.ref_audio_path, "ref_audio_path")
        now = now_iso()
        voice_id = "voice_" + uuid4().hex
        has_consent = bool(body.consent_hash)
        status = "active" if has_consent else "draft"
        scope = body.consent_scope if has_consent else []
        signed_at = body.consent_signed_at
        if has_consent and signed_at is None:
            signed_at = now
        db.execute(
            "INSERT INTO voice_profile(id,name,provider,consent_hash,consent_scope,expires_at,"
            "revoked_at,status,role,language,description,style,ref_audio_path,model,model_snapshot,"
            "clone_status,voice_design_json,metadata_json,consent_signed_at,created_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,NULL,?,?,?,?,?,?,NULL,NULL,NULL,'{}',?,?,?,?,?)",
            (
                voice_id,
                body.name,
                body.provider,
                body.consent_hash,
                dumps(scope),
                body.expires_at,
                status,
                body.role,
                body.language,
                body.description,
                body.style,
                ref_audio_path,
                dumps(body.metadata),
                signed_at,
                user.agent,
                now,
                now,
            ),
        )
        if has_consent:
            db.execute(
                "INSERT INTO voice_consent(id,voice_id,consent_hash,consent_scope,signed_at,"
                "expires_at,document_path,granted_by,created_by,created_at,revoked_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                (
                    "vc_" + uuid4().hex,
                    voice_id,
                    body.consent_hash,
                    dumps(scope),
                    signed_at,
                    body.expires_at,
                    ref_audio_path,
                    user.agent,
                    user.agent,
                    now,
                ),
            )
        from ..core import events

        events.append(
            db,
            "voice.created",
            voice_id,
            {
                "voice_id": voice_id,
                "name": body.name,
                "language": body.language,
                "has_consent": has_consent,
                "consent_scope": scope,
                "status": status,
                "agent": user.agent,
            },
        )
        return serialize_voice(fetch_voice(db, voice_id)), 201

    return run_write(request, user, key, content, action)


@router.post("/voices/{voice_id}/clone")
def clone_voice(
    request: Request,
    voice_id: str,
    user: VoiceWriter,
    body: VoiceCloneRequest | None = None,
    key: OptionalKey = None,
):
    body = body or VoiceCloneRequest()
    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/voices/{voice_id}/clone", payload]

    def action(db):
        voice = fetch_voice(db, voice_id)
        require_consent(voice, "clone")
        patch = {
            "ref_audio_path": validate_optional_path(body.ref_audio_path, "ref_audio_path"),
            "description": body.description,
            "style": body.style,
            "provider": body.provider,
            "metadata": body.metadata,
        }
        now = now_iso()
        approval_id = "apr_" + uuid4().hex
        approval_payload = {
            "voice_id": voice_id,
            "patch": patch,
            "requested_by": user.agent,
            "voice_status": voice.get("status"),
        }
        db.execute(
            "INSERT INTO approval_request(id,type,target,requested_by,status,decided_by,reason,"
            "created_at,payload_json,decided_at,updated_at) "
            "VALUES(?,?,?,?,'pending',NULL,NULL,?,?,NULL,?)",
            (
                approval_id,
                "voice_clone",
                voice_id,
                user.agent,
                now,
                dumps(approval_payload),
                now,
            ),
        )
        from ..core import events

        events.append(
            db,
            "approval.requested",
            approval_id,
            {
                "approval_id": approval_id,
                "type": "voice_clone",
                "target": voice_id,
                "requested_by": user.agent,
            },
        )
        approval = db.execute(
            "SELECT * FROM approval_request WHERE id=?", (approval_id,)
        ).fetchone()
        return (
            {
                "status": "pending_approval",
                "approval_id": approval_id,
                "approval": serialize_approval(approval),
                "voice": serialize_voice(voice),
            },
            202,
        )

    return run_write(request, user, key, content, action)


@router.post("/voices/{voice_id}/revoke")
def revoke_voice(
    request: Request,
    voice_id: str,
    user: Voicer,
    body: RevokeRequest | None = None,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json") if body else {}
    content = ["POST", f"/api/v1/voices/{voice_id}/revoke", payload]

    def action(db):
        from ..core import events

        voice = fetch_voice(db, voice_id)
        now = now_iso()
        revoked_at = voice.get("revoked_at") or now
        db.execute(
            "UPDATE voice_profile SET revoked_at=?, status='revoked', updated_at=? WHERE id=?",
            (revoked_at, now, voice_id),
        )
        db.execute(
            "UPDATE voice_consent SET revoked_at=? WHERE voice_id=? AND revoked_at IS NULL",
            (now, voice_id),
        )
        stale_jobs: list[str] = []
        for row in db.execute("SELECT id, voice_map_json, status, stale_at FROM dubbing_job"):
            voice_map = load_json(row["voice_map_json"], {})
            referenced = isinstance(voice_map, dict) and voice_id in voice_map.values()
            if not referenced:
                continue
            stale_jobs.append(row["id"])
            if row["status"] != "stale" or not row["stale_at"]:
                db.execute(
                    "UPDATE dubbing_job SET status='stale', stale_at=?, "
                    "stale_reason='voice_consent_revoked', updated_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
        stale_assets: list[str] = []
        for row in db.execute("SELECT id, voice_id, metadata_json, status, stale_at FROM audio_asset"):
            metadata = load_json(row["metadata_json"], {})
            referenced = row["voice_id"] == voice_id or _metadata_references_voice(
                metadata, voice_id
            )
            if not referenced:
                continue
            stale_assets.append(row["id"])
            if row["status"] != "stale" or not row["stale_at"]:
                db.execute(
                    "UPDATE audio_asset SET status='stale', stale_at=?, updated_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
        rejected_approvals: list[str] = []
        for row in db.execute(
            "SELECT id FROM approval_request WHERE type='voice_clone' AND target=? AND status='pending'",
            (voice_id,),
        ):
            rejected_approvals.append(row["id"])
            db.execute(
                "UPDATE approval_request SET status='rejected', decided_by='system:consent_revoked', "
                "reason='voice_consent_revoked', decided_at=?, updated_at=? WHERE id=?",
                (now, now, row["id"]),
            )
            events.append(
                db,
                "approval.decided",
                row["id"],
                {
                    "approval_id": row["id"],
                    "type": "voice_clone",
                    "target": voice_id,
                    "decision": "rejected",
                    "decided_by": "system:consent_revoked",
                },
            )
        reason = body.reason if body else None
        events.append(
            db,
            "voice.consent_revoked",
            voice_id,
            {
                "voice_id": voice_id,
                "reason": reason,
                "revoked_by": user.agent,
                "revoked_at": revoked_at,
                "stale_dubbing_jobs": stale_jobs,
                "stale_audio_assets": stale_assets,
                "rejected_approvals": rejected_approvals,
            },
        )
        return (
            {
                "voice": serialize_voice(fetch_voice(db, voice_id)),
                "revoked_at": revoked_at,
                "cascade": {
                    "dubbing_jobs": stale_jobs,
                    "audio_assets": stale_assets,
                    "rejected_approvals": rejected_approvals,
                },
                "event": "voice.consent_revoked",
            },
            200,
        )

    return run_write(request, user, key, content, action)


def _metadata_references_voice(value: Any, voice_id: str) -> bool:
    if isinstance(value, dict):
        if value.get("voice_id") == voice_id:
            return True
        voice_ids = value.get("voice_ids")
        if isinstance(voice_ids, (list, tuple, set)) and voice_id in voice_ids:
            return True
        voice_map = value.get("voice_map")
        if isinstance(voice_map, dict) and voice_id in voice_map.values():
            return True
        return any(_metadata_references_voice(item, voice_id) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_metadata_references_voice(item, voice_id) for item in value)
    if isinstance(value, str):
        return value == voice_id
    return False
