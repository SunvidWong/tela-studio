"""Voice consent document upload/content endpoints (type, size, scope, audit)."""

from __future__ import annotations

import base64
import hashlib
import json

import pytest
from pydantic import ValidationError
from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    events_of,
    headers,
)

from app.audio_api.routes_voices import (
    MAX_CONSENT_BASE64_CHARS,
    VoiceConsentDocumentUpload,
)

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PDF_SHA = hashlib.sha256(PDF_BYTES).hexdigest()
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _upload(ctx, voice_id, data=PDF_BYTES, filename="consent.pdf", role="voicer", key=None, **overrides):
    payload = {
        "filename": filename,
        "content_type": "application/pdf" if filename.endswith(".pdf") else None,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "signed_by": "guardian",
        "notes": "signed in person",
    }
    payload.update(overrides)
    return ctx.client.post(
        BASE + f"/voices/{voice_id}/consent/document",
        json=payload,
        headers=headers(ctx, role, key),
    )


def test_voice_consent_document_upload_and_content(ctx):
    voice = create_voice(ctx)
    vid = voice["id"]
    assert voice["version"] == 1
    before = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "voicer")
    )
    assert before.status_code == 404

    uploaded = _upload(ctx, vid, key="consent-doc-1")
    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    assert body["event"] == "voice.consent_document_uploaded"
    doc = body["document"]
    assert doc["filename"] == "consent.pdf"
    assert doc["content_type"] == "application/pdf"
    assert doc["size_bytes"] == len(PDF_BYTES)
    assert doc["sha256"] == PDF_SHA
    assert doc["stored"] is True
    assert doc["path"] == f"library/voices/consent/{vid}/{PDF_SHA}/consent.pdf"
    assert doc["url"] == f"/api/v1/voices/{vid}/consent/content"
    assert body["voice"]["version"] == 2
    consent = body["consent"]
    assert consent["document_path"] == doc["path"]
    assert consent["attachment"]["filename"] == "consent.pdf"
    assert consent["attachment"]["sha256"] == PDF_SHA
    assert consent["attachment"]["content_type"] == "application/pdf"
    assert consent["attachment"]["size_bytes"] == len(PDF_BYTES)
    assert consent["attachment"]["signed_by"] == "guardian"
    assert consent["attachment"]["notes"] == "signed in person"
    assert consent["granted_by"] == "guardian"
    # Document bytes never leak into JSON responses, events or the DB row.
    assert "PDF-1.4" not in uploaded.text
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT * FROM voice_consent WHERE voice_id=?", (vid,)
        ).fetchone()
        assert "PDF-1.4" not in json.dumps(dict(row))
    event = events_of(ctx, "voice.consent_document_uploaded")[0]["payload"]
    assert event["sha256"] == PDF_SHA
    assert "PDF-1.4" not in json.dumps(event)
    assert "voice.consent_document_uploaded" in event_types(ctx)

    content = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "voicer")
    )
    assert content.status_code == 200, content.text
    assert content.content == PDF_BYTES
    assert content.headers["content-type"].startswith("application/pdf")
    assert content.headers["x-content-type-options"] == "nosniff"
    assert content.headers["cache-control"] == "private, no-store"
    assert content.headers["content-security-policy"] == "sandbox"
    assert content.headers["x-tela-consent-revoked"] == "false"
    assert content.headers["x-tela-consent-superseded"] == "false"
    assert content.headers["x-tela-consent-id"].startswith("vc_")
    assert "consent.pdf" in content.headers.get("content-disposition", "")
    # Any read-only token is not allowed to download signed consent documents.
    read_token = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "reader")
    )
    assert read_token.status_code == 403
    assert read_token.json()["code"] == "forbidden"
    voice_only = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "voice_only")
    )
    assert voice_only.status_code == 200
    assert voice_only.content == PDF_BYTES

    # Idempotent replay does not bump version or add another event.
    replay = _upload(ctx, vid, key="consent-doc-1")
    assert replay.status_code == 201
    assert replay.json()["voice"]["version"] == 2
    assert len(events_of(ctx, "voice.consent_document_uploaded")) == 1

    # Uploading a new document replaces the latest consent document (data URI input).
    data_uri = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")
    replaced = _upload(
        ctx,
        vid,
        data=PNG_BYTES,
        filename="scan.png",
        content_type=None,
        data_base64=data_uri,
        expected_version=2,
    )
    assert replaced.status_code == 201, replaced.text
    assert replaced.json()["document"]["content_type"] == "image/png"
    assert replaced.json()["voice"]["version"] == 3
    latest = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "voicer")
    )
    assert latest.content == PNG_BYTES
    assert latest.headers["content-type"].startswith("image/png")

    # Consent metadata update creates a new consent row; upload attaches to the latest.
    updated = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={
            "consent_hash": "b" * 64,
            "consent_scope": ["dubbing", "clone"],
            "expires_at": "2099-01-01T00:00:00+00:00",
            "expected_version": 3,
        },
        headers=auth(ctx, "voicer"),
    )
    assert updated.status_code == 200, updated.text
    txt = b"Signed consent text v2\n"
    attached = _upload(
        ctx,
        vid,
        data=txt,
        filename="consent.txt",
        content_type="text/plain; charset=utf-8",
        expected_version=4,
    )
    assert attached.status_code == 201, attached.text
    assert attached.json()["document"]["content_type"] == "text/plain"
    assert attached.json()["consent"]["consent_hash"] == "b" * 64
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT consent_hash, document_path FROM voice_consent WHERE voice_id=? ORDER BY rowid",
            (vid,),
        ).fetchall()
    assert rows[0]["document_path"].endswith("scan.png")
    assert rows[1]["document_path"].endswith("consent.txt")
    latest = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content", headers=auth(ctx, "voicer")
    )
    assert latest.content == txt


def test_voice_consent_document_validation_and_guards(ctx):
    voice = create_voice(ctx)
    vid = voice["id"]

    # Auth / scope.
    assert (
        ctx.client.post(
            BASE + f"/voices/{vid}/consent/document",
            json={"filename": "x.pdf", "data_base64": base64.b64encode(PDF_BYTES).decode()},
        ).status_code
        == 401
    )
    for role in ("reader", "producer", "trainer"):
        denied = _upload(ctx, vid, role=role)
        assert denied.status_code == 403, (role, denied.text)
    assert (
        ctx.client.get(
            BASE + f"/voices/{vid}/consent/content"
        ).status_code
        == 401
    )
    add_token(ctx, "voice_only_reader", ["voice"])
    voice_scoped = ctx.client.get(
        BASE + f"/voices/{vid}/consent/content",
        headers=auth(ctx, "voice_only_reader"),
    )
    assert voice_scoped.status_code == 404
    assert (
        ctx.client.get(
            BASE + f"/voices/{vid}/consent/content",
            headers=auth(ctx, "reader"),
        ).status_code
        == 403
    )
    assert (
        ctx.client.get(
            BASE + "/voices/missing/consent/content", headers=auth(ctx, "voicer")
        ).status_code
        == 404
    )

    # Type / size / content validation.
    cases = [
        {"filename": "consent.exe", "data": PDF_BYTES, "content_type": "application/octet-stream"},
        {"filename": "consent.pdf", "data": PDF_BYTES, "content_type": "text/html"},
        {"filename": "consent.pdf", "data": PNG_BYTES},
        {"filename": "consent.png", "data": PDF_BYTES},
        {"filename": "consent.txt", "data": b"\xff\xfe\x00bad"},
        {"filename": "../escape.pdf", "data": PDF_BYTES},
    ]
    for overrides in cases:
        response = _upload(ctx, vid, **overrides)
        assert response.status_code == 422, (overrides, response.text)
        assert response.json()["code"] in (
            "invalid_document_type",
            "invalid_filename",
        )
    bad_b64 = ctx.client.post(
        BASE + f"/voices/{vid}/consent/document",
        json={"filename": "consent.pdf", "data_base64": "!!!not-base64!!!"},
        headers=auth(ctx, "voicer"),
    )
    assert bad_b64.status_code == 422
    assert bad_b64.json()["code"] == "invalid_base64"

    ctx.app.state.voice_consent_max_bytes = 32
    try:
        too_large = _upload(ctx, vid)
        assert too_large.status_code == 413
        assert too_large.json()["code"] == "payload_too_large"
    finally:
        ctx.app.state.voice_consent_max_bytes = None

    # Consent-record guards and optimistic locking.
    draft = create_voice(ctx, name="Draft", consent_hash=None, consent_scope=[], expires_at=None)
    missing_consent = _upload(ctx, draft["id"])
    assert missing_consent.status_code == 409
    assert missing_consent.json()["code"] == "voice_consent_missing"
    stale = _upload(ctx, vid, expected_version=99)
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert (
        _upload(ctx, "voice_missing").status_code == 404
    )
    # Version untouched after rejected uploads.
    current = ctx.client.get(
        BASE + f"/voices/{vid}", headers=auth(ctx, "reader")
    ).json()
    assert current["version"] == 1
    revoked = ctx.client.post(
        BASE + f"/voices/{vid}/revoke",
        json={"reason": "withdrawn"},
        headers=auth(ctx, "voicer"),
    )
    assert revoked.status_code == 200
    after_revoke = _upload(ctx, vid)
    assert after_revoke.status_code == 409
    assert after_revoke.json()["code"] == "voice_consent_revoked"


def test_consent_upload_payload_has_schema_hard_cap():
    with pytest.raises(ValidationError):
        VoiceConsentDocumentUpload(
            filename="consent.pdf",
            data_base64="A" * (MAX_CONSENT_BASE64_CHARS + 1),
        )
