"""Approval queue routes (high-risk operations: voice clone, exports, ...)."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..core import events
from ..core.auth import Principal, require
from ..core.errors import Error
from ..providers.base import Usage
from .adapters import VoiceCloneRequest as AdapterCloneRequest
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
)
from .consent import require_consent
from .errors import AdapterError
from .serializers import serialize_approval, serialize_voice
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require("read"))]
Requester = Annotated[Principal, Depends(require_any("produce", "voice", "train"))]
Approver = Annotated[Principal, Depends(require("admin"))]


class ApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=2,
            max_length=40,
            pattern=r"^[a-z][a-z0-9_.-]{1,39}$",
        ),
    ]
    target: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("payload")
    @classmethod
    def _payload(cls, value):
        try:
            encoded = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"payload must be JSON-serializable: {exc}") from exc
        if len(encoded) > 16384:
            raise ValueError("payload is too large")
        return value


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


def _fetch(db, approval_id: str):
    row = db.execute(
        "SELECT * FROM approval_request WHERE id=?", (approval_id,)
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="approval", id=approval_id)
    return row


@router.get("/approvals")
def list_approvals(
    request: Request,
    user: Reader,
    status: str | None = None,
    type: str | None = None,
):
    status = status.strip() if status else None
    kind = type.strip() if type else None
    for field, value in (("status", status), ("type", kind)):
        if value is not None and (
            not value or len(value) > 60 or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)
        ):
            raise Error("invalid_input", 422, fields=[field])
    with request.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM approval_request WHERE (? IS NULL OR status=?) "
            "AND (? IS NULL OR type=?) ORDER BY created_at DESC, id",
            (status, status, kind, kind),
        ).fetchall()
        return [serialize_approval(row) for row in rows]


@router.get("/approvals/{approval_id}")
def get_approval(request: Request, approval_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return serialize_approval(_fetch(db, approval_id))


@router.post("/approvals")
def create_approval(
    request: Request,
    user: Requester,
    body: ApprovalCreate,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json")
    content = ["POST", "/api/v1/approvals", payload]

    def action(db):
        approval_id = "apr_" + uuid4().hex
        now = now_iso()
        db.execute(
            "INSERT INTO approval_request(id,type,target,requested_by,status,decided_by,reason,"
            "created_at,payload_json,decided_at,updated_at) "
            "VALUES(?,?,?,?,'pending',NULL,NULL,?,?,NULL,?)",
            (
                approval_id,
                body.type,
                body.target,
                user.agent,
                now,
                dumps(body.payload),
                now,
            ),
        )
        events.append(
            db,
            "approval.requested",
            approval_id,
            {
                "approval_id": approval_id,
                "type": body.type,
                "target": body.target,
                "requested_by": user.agent,
            },
        )
        return serialize_approval(_fetch(db, approval_id)), 201

    return run_write(request, user, key, content, action)


@router.post("/approvals/{approval_id}/approve")
def approve(
    request: Request,
    approval_id: str,
    user: Approver,
    body: ApprovalDecision | None = None,
    key: OptionalKey = None,
):
    body = body or ApprovalDecision()
    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/approvals/{approval_id}/approve", payload]

    def action(db):
        row = _fetch(db, approval_id)
        if row["status"] != "pending":
            raise Error("already_decided", 409, current_status=row["status"], id=approval_id)
        now = now_iso()
        reason = body.reason
        voice_view = None
        if row["type"] == "voice_clone":
            data = load_json(row["payload_json"], {})
            patch = data.get("patch") or {}
            voice_id = row["target"] or data.get("voice_id")
            voice = fetch_voice(db, voice_id)
            require_consent(voice, "clone")
            adapters = request.app.state.audio_adapters
            cloner = adapters.voice_cloner
            provider = patch.get("provider") or getattr(
                cloner, "provider_id", "fake-voice-clone"
            )
            model = getattr(cloner, "model", "voice-clone-fake")
            adapter_request = AdapterCloneRequest(
                voice_id=voice_id,
                ref_audio_path=patch.get("ref_audio_path") or voice.get("ref_audio_path"),
                description=patch.get("description"),
                style=patch.get("style"),
                ref_text=patch.get("ref_text") or None,
                provider_hint=patch.get("provider"),
            )
            h = content_hash(
                {"voice_id": voice_id, "approval_id": approval_id, "patch": patch}
            )
            try:
                result = run_provider_call(
                    adapters,
                    task="voice.clone",
                    episode_id=None,
                    series_id=None,
                    provider=provider,
                    model=model,
                    estimate_usage=Usage(calls=1),
                    data_types=("audio",),
                    content_hash_value=h,
                    call=lambda: cloner.clone(adapter_request),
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
            clone_metadata = dict(result.metadata or {})
            result_audio = getattr(result, "audio", None)
            clone_audio_path = None
            if isinstance(result_audio, (bytes, bytearray)) and result_audio:
                extension = extension_for_format(
                    str(clone_metadata.get("audio_format") or "bin")
                )
                root = request.app.state.settings.data_root
                audio_path = (
                    root
                    / "library"
                    / "voices"
                    / f"{safe_component(voice_id, 'voice_id')}_clone{extension}"
                )
                atomic_write_bytes(root, audio_path, bytes(result_audio))
                clone_audio_path = str(audio_path)
                clone_metadata["audio_path"] = clone_audio_path
                clone_metadata["audio_sha256"] = hashlib.sha256(
                    bytes(result_audio)
                ).hexdigest()
            metadata = load_json(voice.get("metadata_json"), {})
            if not isinstance(metadata, dict):
                metadata = {}
            patch_metadata = patch.get("metadata")
            if isinstance(patch_metadata, dict):
                metadata.update(patch_metadata)
            metadata["clone"] = clone_metadata
            design = load_json(voice.get("voice_design_json"), {})
            if not isinstance(design, dict):
                design = {}
            design["clone"] = clone_metadata
            ref_path = (
                patch.get("ref_audio_path")
                or voice.get("ref_audio_path")
                or clone_audio_path
            )
            description = (
                patch.get("description")
                if patch.get("description") is not None
                else voice.get("description")
            )
            style = patch.get("style") if patch.get("style") is not None else voice.get("style")
            db.execute(
                "UPDATE voice_profile SET provider=?, model=?, model_snapshot=?, "
                "ref_audio_path=?, description=?, style=?, clone_status='cloned', "
                "metadata_json=?, voice_design_json=?, updated_at=? WHERE id=?",
                (
                    result.provider,
                    result.model,
                    result.model_snapshot,
                    ref_path,
                    description,
                    style,
                    dumps(metadata),
                    dumps(design),
                    now,
                    voice_id,
                ),
            )
            record_provider_call(
                db,
                task="voice.clone",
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
            events.append(
                db,
                "voice.cloned",
                voice_id,
                {
                    "voice_id": voice_id,
                    "approval_id": approval_id,
                    "provider": result.provider,
                    "model": result.model,
                    "request_id": result.request_id,
                    "requested_by": row["requested_by"],
                    "decided_by": user.agent,
                },
            )
            voice_view = serialize_voice(fetch_voice(db, voice_id))
        db.execute(
            "UPDATE approval_request SET status='approved', decided_by=?, reason=?, "
            "decided_at=?, updated_at=? WHERE id=?",
            (user.agent, reason, now, now, approval_id),
        )
        events.append(
            db,
            "approval.decided",
            approval_id,
            {
                "approval_id": approval_id,
                "type": row["type"],
                "target": row["target"],
                "decision": "approved",
                "decided_by": user.agent,
                "reason": reason,
            },
        )
        result_payload = {"approval": serialize_approval(_fetch(db, approval_id))}
        if voice_view is not None:
            result_payload["voice"] = voice_view
        return result_payload, 200

    return run_write(request, user, key, content, action)


@router.post("/approvals/{approval_id}/reject")
def reject(
    request: Request,
    approval_id: str,
    user: Approver,
    body: ApprovalDecision | None = None,
    key: OptionalKey = None,
):
    body = body or ApprovalDecision()
    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/approvals/{approval_id}/reject", payload]

    def action(db):
        row = _fetch(db, approval_id)
        if row["status"] != "pending":
            raise Error("already_decided", 409, current_status=row["status"], id=approval_id)
        now = now_iso()
        db.execute(
            "UPDATE approval_request SET status='rejected', decided_by=?, reason=?, "
            "decided_at=?, updated_at=? WHERE id=?",
            (user.agent, body.reason, now, now, approval_id),
        )
        events.append(
            db,
            "approval.decided",
            approval_id,
            {
                "approval_id": approval_id,
                "type": row["type"],
                "target": row["target"],
                "decision": "rejected",
                "decided_by": user.agent,
                "reason": body.reason,
            },
        )
        return {"approval": serialize_approval(_fetch(db, approval_id))}, 200

    return run_write(request, user, key, content, action)
