"""Voice card / consent routes (plan v4.7 module 19 & section 22)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from ..core.auth import Principal, require
from ..core.errors import Error
from ..providers.base import Usage
from .audio_probe import extension_for_format
from .common import (
    OptionalKey,
    atomic_write_bytes,
    dumps,
    ensure_ready,
    fetch_voice,
    load_json,
    now_iso,
    require_any,
    run_write,
    safe_component,
    validate_optional_path,
)
from .consent import (
    parse_consent_scope,
    parse_expiry,
    require_consent,
    validate_consent_scope,
)
from .errors import AdapterError
from .serializers import serialize_approval, serialize_voice, serialize_voice_consent
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])

DEFAULT_VOICE_CONSENT_MAX_BYTES = 10 * 1024 * 1024
VOICE_CONSENT_LIMIT_ENV = "TELA_VOICE_CONSENT_MAX_BYTES"
MAX_CONSENT_BASE64_CHARS = (
    ((DEFAULT_VOICE_CONSENT_MAX_BYTES + 2) // 3) * 4 + 512
)

# Consent documents are signed PDFs, scans (PNG/JPEG/WebP) or plain text.
CONSENT_DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".txt": "text/plain",
}

VoiceWriter = Annotated[Principal, Depends(require_any("voice", "train"))]
Voicer = Annotated[Principal, Depends(require("voice"))]
Reader = Annotated[Principal, Depends(require("read"))]
ConsentReader = Annotated[Principal, Depends(require_any("voice", "admin"))]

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
    ref_text: Long | None = None
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ref_text")
    @classmethod
    def _ref_text(cls, value):
        if value is None:
            return None
        return value.strip() or None

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value):
        return _validate_metadata(value)


class RevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


def _normalize_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        items: list[Any] = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        raise ValueError("tags must be a list of strings")
    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("tags entries must be strings")
        text = item.strip()
        if not text:
            continue
        if len(text) > 60:
            raise ValueError("tag is too long")
        if text not in result:
            result.append(text)
    if len(result) > 30:
        raise ValueError("too many tags")
    return result


class VoicePatch(BaseModel):
    """Non-consent voice-card fields only; consent is changed via /consent."""

    model_config = ConfigDict(extra="forbid")
    name: Short | None = None
    role: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    language: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=20)] | None = None
    description: Long | None = None
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    tags: list[Tag] | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value):
        if value is None:
            return None
        return _normalize_tags(value)

    @model_validator(mode="after")
    def _check_fields(self):
        fields = set(self.model_fields_set) - {"expected_version"}
        if not fields:
            raise ValueError("no fields to update")
        if "name" in fields and self.name is None:
            raise ValueError("name cannot be null")
        if "language" in fields and self.language is None:
            raise ValueError("language cannot be null")
        if "tags" in fields and self.tags is None:
            raise ValueError("tags cannot be null")
        return self


class ConsentAttachment(BaseModel):
    """Metadata for the signed consent document; document contents are rejected."""

    model_config = ConfigDict(extra="forbid")
    filename: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    sha256: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$"
        ),
    ] | None = None
    content_type: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    signed_by: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class VoiceConsentDocumentUpload(BaseModel):
    """Upload the signed consent document bytes (base64 or data URI)."""

    model_config = ConfigDict(extra="forbid")
    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    content_type: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    data_base64: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_CONSENT_BASE64_CHARS)
    ]
    signed_by: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    expected_version: int | None = Field(default=None, ge=1)


class VoiceConsentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent_hash: HashText
    consent_scope: list[str]
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    expires_at: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=64)]
    consent_signed_at: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    attachment: ConsentAttachment | None = None
    expected_version: int | None = Field(default=None, ge=1)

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
        scopes = validate_consent_scope(value)
        if not scopes:
            raise ValueError("consent_scope must not be empty")
        return scopes

    @field_validator("expires_at")
    @classmethod
    def _expiry(cls, value):
        parse_expiry(value)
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


def _consent_document_max_bytes(request: Request) -> int:
    override = getattr(request.app.state, "voice_consent_max_bytes", None)
    if override is not None:
        return max(1, min(int(override), DEFAULT_VOICE_CONSENT_MAX_BYTES))
    raw = os.getenv(VOICE_CONSENT_LIMIT_ENV)
    if raw:
        try:
            return max(1, min(int(raw), DEFAULT_VOICE_CONSENT_MAX_BYTES))
        except ValueError:
            pass
    return DEFAULT_VOICE_CONSENT_MAX_BYTES


def _decode_consent_document(body: VoiceConsentDocumentUpload, max_bytes: int) -> tuple[bytes, str | None]:
    raw = body.data_base64.strip()
    media_hint: str | None = None
    if raw.startswith("data:"):
        header, sep, payload = raw.partition(",")
        if not sep or ";base64" not in header.lower():
            raise Error("invalid_base64", 422, fields=["data_base64"])
        media_hint = header[5:].split(";", 1)[0].strip() or None
        raw = payload
    compact = "".join(raw.split())
    if not compact:
        raise Error("invalid_input", 422, fields=["data_base64"])
    if len(compact) > ((max_bytes + 2) // 3) * 4 + 16:
        raise Error(
            "payload_too_large",
            413,
            limit_bytes=max_bytes,
            approximate_bytes=len(compact) * 3 // 4,
        )
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Error("invalid_base64", 422, fields=["data_base64"]) from exc
    if not data:
        raise Error("invalid_input", 422, fields=["data_base64"])
    if len(data) > max_bytes:
        raise Error("payload_too_large", 413, limit_bytes=max_bytes, size_bytes=len(data))
    return data, media_hint


def _validate_consent_document_bytes(extension: str, data: bytes) -> None:
    if extension == ".pdf":
        ok = data.startswith(b"%PDF-")
    elif extension == ".png":
        ok = data.startswith(b"\x89PNG\r\n\x1a\n")
    elif extension in (".jpg", ".jpeg"):
        ok = data.startswith(b"\xff\xd8\xff")
    elif extension == ".webp":
        ok = len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    else:  # .txt
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Error(
                "invalid_document_type",
                422,
                fields=["data_base64"],
                detail="plain text consent documents must be valid UTF-8",
            ) from exc
        ok = "\x00" not in text
    if not ok:
        raise Error(
            "invalid_document_type",
            422,
            fields=["data_base64"],
            detail=f"file bytes do not match the .{extension.lstrip('.')} document type",
        )


def _consent_document_media_type(
    extension: str, provided: str | None, media_hint: str | None
) -> str:
    expected = CONSENT_DOCUMENT_TYPES[extension]
    for candidate in (provided, media_hint):
        if not candidate:
            continue
        media = candidate.split(";", 1)[0].strip().lower()
        if media == expected or (
            expected == "text/plain" and media.startswith("text/")
        ):
            return expected
        if media == "application/octet-stream":
            continue
        raise Error(
            "invalid_document_type",
            422,
            fields=["content_type"],
            detail=f"content_type {media!r} does not match {extension}",
            allowed=[expected],
        )
    return expected


def _latest_consent_row(db, voice_id: str, *, require_document: bool):
    query = "SELECT * FROM voice_consent WHERE voice_id=?"
    if require_document:
        query += " AND document_path IS NOT NULL AND document_path<>''"
    query += " ORDER BY created_at DESC, rowid DESC LIMIT 1"
    return db.execute(query, (voice_id,)).fetchone()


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
            if isinstance(exc, AdapterError):
                raise Error(
                    exc.code,
                    exc.status,
                    provider=provider,
                    detail=exc.detail[:300],
                ) from exc
            raise Error(
                "provider_failed",
                502,
                provider=provider,
                detail=f"{type(exc).__name__}: {exc}"[:300],
            ) from exc
        now = now_iso()
        voice_id = "voice_" + uuid4().hex
        design_payload = dict(result.metadata or {})
        design_audio_path = None
        result_audio = getattr(result, "audio", None)
        if isinstance(result_audio, (bytes, bytearray)) and result_audio:
            extension = extension_for_format(
                str(design_payload.get("audio_format") or "bin")
            )
            root = request.app.state.settings.data_root
            audio_path = (
                root
                / "library"
                / "voices"
                / f"{safe_component(voice_id, 'voice_id')}_design{extension}"
            )
            atomic_write_bytes(root, audio_path, bytes(result_audio))
            design_audio_path = str(audio_path)
            design_payload["audio_path"] = design_audio_path
            design_payload["audio_sha256"] = hashlib.sha256(bytes(result_audio)).hexdigest()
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
            "VALUES(?,?,?,NULL,'[]',NULL,NULL,'designed',?,?,?,?,?,?,?,NULL,?,?,NULL,?,?,?)",
            (
                voice_id,
                body.name,
                result.provider,
                body.role,
                body.language,
                body.description,
                result.metadata.get("style", body.style) if result.metadata else body.style,
                design_audio_path,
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


@router.patch("/voices/{voice_id}")
def patch_voice(
    request: Request,
    voice_id: str,
    user: Voicer,
    body: VoicePatch,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json", exclude_unset=True)
    content = ["PATCH", f"/api/v1/voices/{voice_id}", payload]

    def action(db):
        from ..core import events

        voice = fetch_voice(db, voice_id)
        current_version = int(voice.get("version") or 1)
        if body.expected_version is not None and body.expected_version != current_version:
            raise Error("stale_version", 409, current_version=current_version)
        fields = set(body.model_fields_set) - {"expected_version"}
        columns = {
            "name": "name",
            "role": "role",
            "language": "language",
            "description": "description",
            "style": "style",
            "tags": "tags_json",
        }
        assignments: list[str] = []
        params: list[Any] = []
        changed: list[str] = []
        for field in sorted(fields):
            value = getattr(body, field)
            if field == "tags":
                value = dumps(value or [])
            assignments.append(f"{columns[field]}=?")
            params.append(value)
            changed.append(field)
        now = now_iso()
        assignments.extend(["updated_at=?", "version=COALESCE(version,1)+1"])
        params.extend([now, voice_id])
        db.execute(
            f"UPDATE voice_profile SET {', '.join(assignments)} WHERE id=?", params
        )
        events.append(
            db,
            "voice.updated",
            voice_id,
            {
                "voice_id": voice_id,
                "changed": changed,
                "updated_by": user.agent,
                "agent": user.agent,
            },
        )
        return serialize_voice(fetch_voice(db, voice_id)), 200

    return run_write(request, user, key, content, action)


@router.post("/voices/{voice_id}/consent")
def update_voice_consent(
    request: Request,
    voice_id: str,
    user: Voicer,
    body: VoiceConsentUpdate,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/voices/{voice_id}/consent", payload]

    def action(db):
        from ..core import events

        voice = fetch_voice(db, voice_id)
        if voice.get("revoked_at") or (voice.get("status") or "").lower() == "revoked":
            raise Error("voice_consent_revoked", 409, voice_id=voice_id)
        current_version = int(voice.get("version") or 1)
        if body.expected_version is not None and body.expected_version != current_version:
            raise Error("stale_version", 409, current_version=current_version)
        attachment = None
        document_path = None
        if body.attachment is not None:
            attachment = body.attachment.model_dump(mode="json", exclude_none=True)
            if attachment.get("path"):
                from ..library.paths import safe_optional_relative

                document_path = safe_optional_relative(
                    request.app.state.settings.data_root,
                    attachment["path"],
                    field="attachment.path",
                )
                attachment["path"] = document_path
        now = now_iso()
        signed_at = body.consent_signed_at or now
        status_row = voice.get("status")
        db.execute(
            "UPDATE voice_profile SET consent_hash=?, consent_scope=?, expires_at=?, "
            "consent_signed_at=?, status=CASE WHEN status IN ('draft','designed') "
            "THEN 'active' ELSE status END, updated_at=?, "
            "version=COALESCE(version,1)+1 WHERE id=?",
            (
                body.consent_hash,
                dumps(body.consent_scope),
                body.expires_at,
                signed_at,
                now,
                voice_id,
            ),
        )
        consent_id = "vc_" + uuid4().hex
        granted_by = (attachment or {}).get("signed_by") or user.agent
        db.execute(
            "INSERT INTO voice_consent(id,voice_id,consent_hash,consent_scope,signed_at,"
            "expires_at,document_path,granted_by,created_by,created_at,revoked_at,"
            "purpose,attachment_json) VALUES(?,?,?,?,?,?,?,?,?,?,NULL,?,?)",
            (
                consent_id,
                voice_id,
                body.consent_hash,
                dumps(body.consent_scope),
                signed_at,
                body.expires_at,
                document_path,
                granted_by,
                user.agent,
                now,
                body.purpose,
                dumps(attachment) if attachment is not None else None,
            ),
        )
        events.append(
            db,
            "voice.consent_updated",
            voice_id,
            {
                "voice_id": voice_id,
                "consent_id": consent_id,
                "consent_hash": body.consent_hash,
                "consent_scope": body.consent_scope,
                "purpose": body.purpose,
                "expires_at": body.expires_at,
                "signed_at": signed_at,
                "document_path": document_path,
                "attachment_present": attachment is not None,
                "previous_status": status_row,
                "updated_by": user.agent,
                "agent": user.agent,
            },
        )
        row = db.execute(
            "SELECT * FROM voice_consent WHERE id=?", (consent_id,)
        ).fetchone()
        return (
            {
                "voice": serialize_voice(fetch_voice(db, voice_id)),
                "consent": serialize_voice_consent(row),
                "event": "voice.consent_updated",
            },
            200,
        )

    return run_write(request, user, key, content, action)


@router.post("/voices/{voice_id}/consent/document")
def upload_voice_consent_document(
    request: Request,
    voice_id: str,
    user: Voicer,
    body: VoiceConsentDocumentUpload,
    key: OptionalKey = None,
):
    """Upload the signed consent document and attach it to the latest consent."""

    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/voices/{voice_id}/consent/document", payload]

    def action(db):
        from ..core import events
        from ..library import paths as library_paths

        voice = fetch_voice(db, voice_id)
        if voice.get("revoked_at") or (voice.get("status") or "").lower() == "revoked":
            raise Error("voice_consent_revoked", 409, voice_id=voice_id)
        current_version = int(voice.get("version") or 1)
        if (
            body.expected_version is not None
            and body.expected_version != current_version
        ):
            raise Error("stale_version", 409, current_version=current_version)
        consent_row = _latest_consent_row(db, voice_id, require_document=False)
        if consent_row is None:
            raise Error(
                "voice_consent_missing",
                409,
                voice_id=voice_id,
                hint="record consent metadata via POST /voices/{id}/consent first",
            )
        if consent_row["revoked_at"]:
            raise Error(
                "voice_consent_revoked",
                409,
                voice_id=voice_id,
                consent_id=consent_row["id"],
            )
        filename = library_paths.sanitize_filename(body.filename, field="filename")
        extension = Path(filename).suffix.lower()
        if extension not in CONSENT_DOCUMENT_TYPES:
            raise Error(
                "invalid_document_type",
                422,
                fields=["filename"],
                allowed=sorted(CONSENT_DOCUMENT_TYPES),
            )
        data, media_hint = _decode_consent_document(
            body, _consent_document_max_bytes(request)
        )
        _validate_consent_document_bytes(extension, data)
        media_type = _consent_document_media_type(
            extension, body.content_type, media_hint
        )
        sha256 = hashlib.sha256(data).hexdigest()
        relative = (
            f"library/voices/consent/{safe_component(voice_id, 'voice_id')}/"
            f"{sha256}/{filename}"
        )
        target = library_paths.atomic_write_inside(
            request.app.state.settings.data_root,
            relative,
            data,
            field="data_base64",
        )
        now = now_iso()
        attachment = load_json(consent_row["attachment_json"], {})
        if not isinstance(attachment, dict):
            attachment = {}
        attachment.update(
            {
                "filename": filename,
                "path": relative,
                "sha256": sha256,
                "content_type": media_type,
                "size_bytes": len(data),
                "uploaded_at": now,
            }
        )
        if body.signed_by:
            attachment["signed_by"] = body.signed_by
        if body.notes:
            attachment["notes"] = body.notes
        granted_by = body.signed_by or consent_row["granted_by"] or user.agent
        db.execute(
            "UPDATE voice_consent SET document_path=?, attachment_json=?, granted_by=? WHERE id=?",
            (relative, dumps(attachment), granted_by, consent_row["id"]),
        )
        db.execute(
            "UPDATE voice_profile SET updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
            (now, voice_id),
        )
        events.append(
            db,
            "voice.consent_document_uploaded",
            voice_id,
            {
                "voice_id": voice_id,
                "consent_id": consent_row["id"],
                "filename": filename,
                "content_type": media_type,
                "size_bytes": len(data),
                "sha256": sha256,
                "document_path": relative,
                "signed_by": granted_by,
                "uploaded_by": user.agent,
                "agent": user.agent,
            },
        )
        updated_consent = db.execute(
            "SELECT * FROM voice_consent WHERE id=?", (consent_row["id"],)
        ).fetchone()
        return (
            {
                "voice": serialize_voice(fetch_voice(db, voice_id)),
                "consent": serialize_voice_consent(updated_consent),
                "document": {
                    "filename": filename,
                    "content_type": media_type,
                    "size_bytes": len(data),
                    "sha256": sha256,
                    "path": relative,
                    "uploaded_at": now,
                    "stored": target.is_file(),
                    "url": f"/api/v1/voices/{voice_id}/consent/content",
                },
                "event": "voice.consent_document_uploaded",
            },
            201,
        )

    return run_write(request, user, key, content, action)


@router.get("/voices/{voice_id}/consent/content")
def get_voice_consent_content(request: Request, voice_id: str, user: ConsentReader):
    """Download the stored signed consent document for the latest consent."""

    from ..library import paths as library_paths
    from ..library.models import MEDIA_TYPES

    with request.app.state.db.connect() as db:
        voice = fetch_voice(db, voice_id)
        row = _latest_consent_row(db, voice_id, require_document=True)
        if row is None:
            raise Error("not_found", 404, resource="consent_document", voice_id=voice_id)
        latest_row = _latest_consent_row(db, voice_id, require_document=False)
        attachment = load_json(row["attachment_json"], {})
        if not isinstance(attachment, dict):
            attachment = {}
        root = request.app.state.settings.data_root
        try:
            _, resolved = library_paths.resolve_inside(
                root, row["document_path"], field="document_path"
            )
        except Error:
            raise Error(
                "not_found", 404, resource="consent_document", voice_id=voice_id
            ) from None
        if not resolved.is_file():
            raise Error(
                "not_found", 404, resource="consent_document", voice_id=voice_id
            )
        extension = resolved.suffix.lower()
        media_type = (
            attachment.get("content_type")
            if isinstance(attachment.get("content_type"), str)
            else None
        ) or CONSENT_DOCUMENT_TYPES.get(extension) or MEDIA_TYPES.get(
            extension, "application/octet-stream"
        )
        filename = (
            attachment.get("filename")
            if isinstance(attachment.get("filename"), str) and attachment.get("filename")
            else resolved.name
        )
        revoked = bool(row["revoked_at"] or voice.get("revoked_at"))
        superseded = bool(latest_row is not None and latest_row["id"] != row["id"])
        consent_id = str(row["id"])
    return FileResponse(
        str(resolved),
        media_type=media_type,
        filename=str(filename),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "sandbox",
            "X-Tela-Consent-Id": consent_id,
            "X-Tela-Consent-Revoked": "true" if revoked else "false",
            "X-Tela-Consent-Superseded": "true" if superseded else "false",
        },
    )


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
            "ref_text": body.ref_text,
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
