"""Voice card PATCH + consent metadata update (W4 gap fill)."""

from __future__ import annotations

import hashlib
import json

from test_audio_api_support import (  # noqa: F401
    BASE,
    CONSENT_HASH,
    FUTURE,
    auth,
    create_voice,
    ctx,
    event_types,
    events_of,
    headers,
    voice_body,
)

NEW_HASH = "b" * 64
SECOND_HASH = "d" * 64


def test_voice_patch_fields_version_idempotency_and_scope(ctx):
    voice = create_voice(ctx)
    vid = voice["id"]
    assert voice["version"] == 1
    assert voice["tags"] == []

    patched = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json={
            "name": "Ollie Voice v2",
            "description": "updated description",
            "style": "calm and curious",
            "role": "ollie",
            "language": "zh-TW",
            "tags": ["lead", "bilingual", "lead"],
            "expected_version": 1,
        },
        headers=auth(ctx, "voicer"),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2
    assert body["name"] == "Ollie Voice v2"
    assert body["description"] == "updated description"
    assert body["style"] == "calm and curious"
    assert body["language"] == "zh-TW"
    assert body["tags"] == ["lead", "bilingual"]
    # Consent fields are untouched by PATCH.
    assert body["consent"]["hash"] == CONSENT_HASH
    assert body["consent"]["scope"] == ["dubbing", "clone"]
    assert body["consent_valid"]["dubbing"]["valid"] is True
    assert events_of(ctx, "voice.updated")[0]["payload"]["changed"] == [
        "description",
        "language",
        "name",
        "role",
        "style",
        "tags",
    ]

    stale = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json={"expected_version": 1, "notes": "stale"},
        headers=auth(ctx, "voicer"),
    )
    # notes is not a voice field -> 422 before the version check.
    assert stale.status_code == 422
    stale = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json={"expected_version": 1, "style": "stale"},
        headers=auth(ctx, "voicer"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 2

    # Consent-sensitive and state fields are rejected outright.
    for payload in (
        {"consent_hash": "e" * 64},
        {"consent_scope": ["all"]},
        {"expires_at": FUTURE},
        {"consent_signed_at": FUTURE},
        {"status": "revoked"},
        {"revoked_at": FUTURE},
        {"provider": "evil"},
        {},
        {"name": None},
        {"name": "   "},
        {"tags": None},
        {"language": "x"},
        {"tags": [f"tag{i}" for i in range(31)]},
        {"expected_version": 0},
        {"style": "x" * 301},
    ):
        response = ctx.client.patch(
            BASE + f"/voices/{vid}", json=payload, headers=auth(ctx, "voicer")
        )
        assert response.status_code == 422, (payload, response.text)
    # None of the rejected patches changed the version.
    current = ctx.client.get(BASE + f"/voices/{vid}", headers=auth(ctx, "reader")).json()
    assert current["version"] == 2

    # Explicit nulls clear optional fields; [] clears tags.
    cleared = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json={"description": None, "style": None, "role": None, "tags": []},
        headers=auth(ctx, "voicer"),
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["description"] is None
    assert cleared.json()["style"] is None
    assert cleared.json()["role"] is None
    assert cleared.json()["tags"] == []
    assert cleared.json()["version"] == 3

    # Idempotency-Key replays the original response and never bumps twice.
    idem_body = {"name": "Idem Voice", "expected_version": 3}
    first = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json=idem_body,
        headers=headers(ctx, "voicer", "voice-patch-1"),
    )
    second = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json=idem_body,
        headers=headers(ctx, "voicer", "voice-patch-1"),
    )
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["version"] == 4
    assert second.json()["version"] == 4
    conflict = ctx.client.patch(
        BASE + f"/voices/{vid}",
        json={"name": "Other Name", "expected_version": 4},
        headers=headers(ctx, "voicer", "voice-patch-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    assert (
        ctx.client.patch(BASE + f"/voices/{vid}", json={"name": "NoAuth"}).status_code
        == 401
    )
    for role in ("reader", "producer", "trainer"):
        denied = ctx.client.patch(
            BASE + f"/voices/{vid}",
            json={"name": "Denied"},
            headers=auth(ctx, role),
        )
        assert denied.status_code == 403, (role, denied.text)
    assert (
        ctx.client.patch(
            BASE + "/voices/missing",
            json={"name": "Ghost"},
            headers=auth(ctx, "voicer"),
        ).status_code
        == 404
    )

    # Response never leaks tokens or key hashes.
    text = json.dumps(patched.json())
    for forbidden in ("api_key", "key_hash", "secret", "Bearer"):
        assert forbidden not in text


def test_voice_consent_metadata_update_and_no_document_content(ctx):
    root = ctx.tmp_path
    draft = create_voice(
        ctx,
        name="Draft Ollie",
        consent_hash=None,
        consent_scope=[],
        expires_at=None,
    )
    vid = draft["id"]
    assert draft["status"] == "draft"
    assert draft["consent_valid"]["dubbing"]["valid"] is False

    document = root / "library" / "voices" / "consent_ollie.pdf"
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_bytes(b"SUPER-SECRET-CONSENT-CONTENT")
    document_hash = hashlib.sha256(b"SUPER-SECRET-CONSENT-CONTENT").hexdigest()

    response = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={
            "consent_hash": NEW_HASH,
            "consent_scope": ["dubbing"],
            "purpose": "Ollie series dubbing",
            "expires_at": FUTURE,
            "consent_signed_at": "2026-12-19",
            "attachment": {
                "filename": "consent_ollie.pdf",
                "path": str(document),
                "sha256": document_hash,
                "content_type": "application/pdf",
                "size_bytes": 29,
                "signed_by": "guardian",
                "notes": "signed in person",
            },
            "expected_version": 1,
        },
        headers=auth(ctx, "voicer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["event"] == "voice.consent_updated"
    voice = body["voice"]
    assert voice["status"] == "active"
    assert voice["version"] == 2
    assert voice["consent"]["hash"] == NEW_HASH
    assert voice["consent"]["scope"] == ["dubbing"]
    assert voice["consent"]["expires_at"] == FUTURE
    assert voice["consent"]["signed_at"] == "2026-12-19"
    assert voice["consent_valid"]["dubbing"]["valid"] is True
    assert voice["consent_valid"]["clone"]["valid"] is False
    assert "voice_consent_scope_denied" in voice["consent_valid"]["clone"]["reasons"]

    consent = body["consent"]
    assert consent["voice_id"] == vid
    assert consent["consent_hash"] == NEW_HASH
    assert consent["consent_scope"] == ["dubbing"]
    assert consent["purpose"] == "Ollie series dubbing"
    assert consent["expires_at"] == FUTURE
    assert consent["signed_at"] == "2026-12-19"
    assert consent["document_path"] == "library/voices/consent_ollie.pdf"
    assert consent["granted_by"] == "guardian"
    assert consent["revoked_at"] is None
    assert consent["attachment"]["filename"] == "consent_ollie.pdf"
    assert consent["attachment"]["sha256"] == document_hash
    assert consent["attachment"]["path"] == "library/voices/consent_ollie.pdf"
    # The consent document bytes are never echoed back or stored in the DB row.
    text = json.dumps(body)
    assert "SUPER-SECRET-CONSENT-CONTENT" not in text
    assert "application/pdf" in text
    with ctx.app.state.db.connect() as db:
        rows = db.execute("SELECT * FROM voice_consent WHERE voice_id=?", (vid,)).fetchall()
        assert len(rows) == 1
        row_text = json.dumps(dict(rows[0]))
        assert "SUPER-SECRET-CONSENT-CONTENT" not in row_text
    assert "voice.consent_updated" in event_types(ctx)
    audit_event = events_of(ctx, "voice.consent_updated")[0]["payload"]
    assert audit_event["consent_scope"] == ["dubbing"]
    assert audit_event["purpose"] == "Ollie series dubbing"
    assert audit_event["attachment_present"] is True
    assert "SUPER-SECRET-CONSENT-CONTENT" not in json.dumps(audit_event)

    # History is append-only: a second consent adds a record and bumps the version.
    second = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={
            "consent_hash": SECOND_HASH,
            "consent_scope": ["dubbing", "clone"],
            "purpose": "extended to cloning",
            "expires_at": "2099-06-30",
            "expected_version": 2,
        },
        headers=headers(ctx, "voicer", "consent-key-1"),
    )
    assert second.status_code == 200, second.text
    assert second.json()["voice"]["version"] == 3
    assert second.json()["voice"]["consent"]["hash"] == SECOND_HASH
    assert second.json()["voice"]["consent_valid"]["clone"]["valid"] is True
    assert second.json()["consent"]["document_path"] is None
    with ctx.app.state.db.connect() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM voice_consent WHERE voice_id=?", (vid,)
        ).fetchone()[0]
    assert count == 2

    # Replaying the same Idempotency-Key does not append another consent row.
    replay = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={
            "consent_hash": SECOND_HASH,
            "consent_scope": ["dubbing", "clone"],
            "purpose": "extended to cloning",
            "expires_at": "2099-06-30",
            "expected_version": 2,
        },
        headers=headers(ctx, "voicer", "consent-key-1"),
    )
    assert replay.status_code == 200
    assert replay.json()["voice"]["version"] == 3
    with ctx.app.state.db.connect() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM voice_consent WHERE voice_id=?", (vid,)
            ).fetchone()[0]
            == 2
        )

    stale = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={
            "consent_hash": "f" * 64,
            "consent_scope": ["dubbing"],
            "expires_at": FUTURE,
            "expected_version": 2,
        },
        headers=auth(ctx, "voicer"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 3


def test_voice_consent_validation_scope_and_revoke_guard(ctx):
    voice = create_voice(ctx)
    vid = voice["id"]
    outside = ctx.tmp_path.parent / "outside-consent.pdf"
    outside.write_bytes(b"OUTSIDE")
    valid = {
        "consent_hash": NEW_HASH,
        "consent_scope": ["dubbing"],
        "expires_at": FUTURE,
    }
    bad_payloads = (
        {k: v for k, v in valid.items() if k != "expires_at"},
        {**valid, "expires_at": "not-a-date"},
        {**valid, "consent_scope": []},
        {**valid, "consent_scope": ["world_domination"]},
        {**valid, "consent_hash": "short"},
        {**valid, "status": "active"},
        {**valid, "attachment": {"filename": "x.pdf", "content": "SECRET"}},
        {**valid, "attachment": {"path": "../outside-consent.pdf"}},
        {**valid, "attachment": {"path": str(outside)}},
        {**valid, "attachment": {"path": "secrets/consent.pdf"}},
        {**valid, "attachment": {"sha256": "xyz"}},
        {**valid, "expected_version": 0},
    )
    for payload in bad_payloads:
        response = ctx.client.post(
            BASE + f"/voices/{vid}/consent",
            json=payload,
            headers=auth(ctx, "voicer"),
        )
        assert response.status_code == 422, (payload, response.text)
    bad_path = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json={**valid, "attachment": {"path": str(outside)}},
        headers=auth(ctx, "voicer"),
    )
    assert bad_path.json()["code"] == "invalid_path"
    # Version untouched after all rejected requests.
    assert (
        ctx.client.get(BASE + f"/voices/{vid}", headers=auth(ctx, "reader")).json()["version"]
        == 1
    )

    assert (
        ctx.client.post(BASE + f"/voices/{vid}/consent", json=valid).status_code
        == 401
    )
    for role in ("reader", "producer", "trainer"):
        denied = ctx.client.post(
            BASE + f"/voices/{vid}/consent", json=valid, headers=auth(ctx, role)
        )
        assert denied.status_code == 403, (role, denied.text)
    assert (
        ctx.client.post(
            BASE + "/voices/missing/consent", json=valid, headers=auth(ctx, "voicer")
        ).status_code
        == 404
    )

    # A revoked voice cannot receive a new consent record; revoke cascade still works.
    revoked = ctx.client.post(
        BASE + f"/voices/{vid}/revoke",
        json={"reason": "withdrawn"},
        headers=auth(ctx, "voicer"),
    )
    assert revoked.status_code == 200
    after_revoke = ctx.client.post(
        BASE + f"/voices/{vid}/consent",
        json=valid,
        headers=auth(ctx, "voicer"),
    )
    assert after_revoke.status_code == 409
    assert after_revoke.json()["code"] == "voice_consent_revoked"
    fetched = ctx.client.get(BASE + f"/voices/{vid}", headers=auth(ctx, "reader")).json()
    assert fetched["status"] == "revoked"
    assert fetched["consent"]["hash"] == CONSENT_HASH
    with ctx.app.state.db.connect() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM voice_consent WHERE voice_id=?", (vid,)
        ).fetchone()[0]
    # Only the original consent record from voice creation remains.
    assert count == 1

    # A body that tries to bypass consent fields on create is still rejected.
    bypass = ctx.client.post(
        BASE + "/voices",
        json=voice_body(consent_hash=None, consent_scope=[], expires_at=None, metadata={"x": 1}),
        headers=auth(ctx, "voicer"),
    )
    assert bypass.status_code == 201
    assert bypass.json()["status"] == "draft"
