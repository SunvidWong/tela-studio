"""Voice cards, consent validation, clone approvals and revoke cascade."""

from __future__ import annotations

import json

from test_audio_api_support import (
    BASE,
    CONSENT_HASH,
    PAST,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    events_of,
    headers,
    voice_body,
)


def test_voice_create_list_get_and_no_secrets(ctx):
    created = create_voice(ctx)
    assert created["id"].startswith("voice_")
    assert created["status"] == "active"
    assert created["consent"]["hash"] == CONSENT_HASH
    assert created["consent"]["scope"] == ["dubbing", "clone"]
    assert created["consent_valid"] == {
        "dubbing": {"valid": True, "reasons": []},
        "clone": {"valid": True, "reasons": []},
    }
    assert created["voice_design"] == {}
    assert "voice.created" in event_types(ctx)

    listed = ctx.client.get(BASE + "/voices", headers=auth(ctx, "reader"))
    assert listed.status_code == 200
    assert [v["id"] for v in listed.json()] == [created["id"]]
    fetched = ctx.client.get(
        BASE + "/voices/" + created["id"], headers=auth(ctx, "reader")
    )
    assert fetched.status_code == 200 and fetched.json()["name"] == created["name"]
    # No tokens, key hashes or env values are ever echoed back.
    text = json.dumps(fetched.json())
    for forbidden in ("api_key", "key_hash", "secret", "Bearer"):
        assert forbidden not in text
    assert ctx.client.get(BASE + "/voices/missing", headers=auth(ctx, "reader")).status_code == 404


def test_voice_create_draft_filters_and_validation(ctx):
    draft = create_voice(
        ctx,
        name="Draft Voice",
        role="pinch",
        language="zh-TW",
        consent_hash=None,
        consent_scope=[],
        expires_at=None,
    )
    assert draft["status"] == "draft"
    assert draft["consent"]["hash"] is None
    assert draft["consent_valid"]["dubbing"]["valid"] is False
    assert "voice_consent_missing" in draft["consent_valid"]["dubbing"]["reasons"]

    response = ctx.client.get(
        BASE + "/voices", params={"status": "draft", "language": "zh-TW"}, headers=auth(ctx, "reader")
    )
    assert [v["id"] for v in response.json()] == [draft["id"]]
    assert ctx.client.get(
        BASE + "/voices", params={"role": "ollie"}, headers=auth(ctx, "reader")
    ).json() == []

    # consent hash without scope or expiry -> 422 invalid_input
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(consent_scope=[]),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_input"
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(expires_at=None),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(consent_scope=["world_domination"]),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(expires_at="not-a-date"),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(unknown_field="x"),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422
    bad = ctx.client.post(
        BASE + "/voices",
        json=voice_body(ref_audio_path="bad\x00path.wav"),
        headers=auth(ctx, "voicer"),
    )
    assert bad.status_code == 422


def test_voice_scope_guards(ctx):
    body = voice_body()
    assert ctx.client.post(BASE + "/voices", json=body).status_code == 401
    assert ctx.client.post(
        BASE + "/voices", json=body, headers=auth(ctx, "reader")
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/voices", json=body, headers=auth(ctx, "producer")
    ).status_code == 403
    # voice_only may create but not read
    created = ctx.client.post(
        BASE + "/voices", json=body, headers=auth(ctx, "voice_only")
    )
    assert created.status_code == 201
    assert ctx.client.get(BASE + "/voices", headers=auth(ctx, "voice_only")).status_code == 403
    assert ctx.client.get(BASE + "/voices", headers=auth(ctx, "reader")).status_code == 200


def test_voice_design_fake_adapter(ctx):
    payload = {
        "name": "Designed Voice",
        "description": "warm friendly storyteller with a soft giggle",
        "language": "en",
        "role": "narrator",
        "style": "warm",
    }
    assert ctx.client.post(BASE + "/voices:design", json=payload).status_code == 401
    forbidden = ctx.client.post(
        BASE + "/voices:design", json=payload, headers=auth(ctx, "producer")
    )
    assert forbidden.status_code == 403
    response = ctx.client.post(
        BASE + "/voices:design", json=payload, headers=auth(ctx, "voicer")
    )
    assert response.status_code == 201, response.text
    data = response.json()
    voice = data["voice"]
    assert voice["status"] == "designed"
    assert voice["consent"]["hash"] is None
    assert data["design"]["fake"] is True
    assert data["design"]["style"] == "warm"
    assert data["design"]["provider"] == "fake-voice-design"
    assert voice["voice_design"]["request"]["description"] == payload["description"]
    assert "voice.designed" in event_types(ctx)
    with ctx.app.state.db.connect() as db:
        call = db.execute(
            "SELECT * FROM provider_call WHERE task='voice.design'"
        ).fetchone()
    assert call is not None and call["provider"] == "fake-voice-design"
    # train scope is accepted as well
    trainer = ctx.client.post(
        BASE + "/voices:design", json=payload, headers=auth(ctx, "trainer")
    )
    assert trainer.status_code == 201


def test_clone_requires_valid_consent(ctx):
    draft = create_voice(
        ctx, consent_hash=None, consent_scope=[], expires_at=None
    )
    missing = ctx.client.post(
        BASE + f"/voices/{draft['id']}/clone", headers=auth(ctx, "voicer")
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "voice_consent_missing"

    expired = create_voice(ctx, expires_at=PAST)
    expired_response = ctx.client.post(
        BASE + f"/voices/{expired['id']}/clone", headers=auth(ctx, "voicer")
    )
    assert expired_response.status_code == 409
    assert expired_response.json()["code"] == "voice_consent_expired"

    dubbing_only = create_voice(ctx, consent_scope=["dubbing"])
    denied = ctx.client.post(
        BASE + f"/voices/{dubbing_only['id']}/clone", headers=auth(ctx, "voicer")
    )
    assert denied.status_code == 422
    assert denied.json()["code"] == "voice_consent_scope_denied"

    # clone requires voice or train scope
    good = create_voice(ctx)
    assert ctx.client.post(
        BASE + f"/voices/{good['id']}/clone", headers=auth(ctx, "producer")
    ).status_code == 403
    assert ctx.client.post(
        BASE + f"/voices/{good['id']}/clone", headers=auth(ctx, "reader")
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/voices/does-not-exist/clone", headers=auth(ctx, "voicer")
    ).status_code == 404


def test_clone_approval_flow_and_audit(ctx):
    voice = create_voice(ctx)
    body = {
        "ref_audio_path": "library/voices/clone_ref.wav",
        "description": "cloned reference",
        "style": "energetic",
        "ref_text": "reference transcript words",
    }
    clone = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json=body,
        headers=headers(ctx, "voicer", "clone-1"),
    )
    assert clone.status_code == 202, clone.text
    data = clone.json()
    assert data["status"] == "pending_approval"
    approval_id = data["approval_id"]
    assert data["approval"]["type"] == "voice_clone"
    assert data["approval"]["status"] == "pending"
    assert data["approval"]["payload"]["patch"]["ref_audio_path"] == body["ref_audio_path"]
    assert data["approval"]["payload"]["patch"]["ref_text"] == "reference transcript words"
    # fake clone is not applied until the approval is decided
    assert data["voice"]["clone_status"] is None
    assert "approval.requested" in event_types(ctx)
    # idempotent replay returns the same approval
    replay = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json=body,
        headers=headers(ctx, "voicer", "clone-1"),
    )
    assert replay.status_code == 202 and replay.json()["approval_id"] == approval_id
    conflicting = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json={"style": "different"},
        headers=headers(ctx, "voicer", "clone-1"),
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["code"] == "idempotency_conflict"

    # reading approvals needs read scope; deciding needs admin
    listed = ctx.client.get(BASE + "/approvals", headers=auth(ctx, "reader"))
    assert [a["id"] for a in listed.json()] == [approval_id]
    assert ctx.client.post(
        BASE + f"/approvals/{approval_id}/approve", headers=auth(ctx, "voicer")
    ).status_code == 403
    assert ctx.client.post(
        BASE + f"/approvals/{approval_id}/approve", headers=auth(ctx, "producer")
    ).status_code == 403

    approved = ctx.client.post(
        BASE + f"/approvals/{approval_id}/approve",
        json={"reason": "consent on file"},
        headers=auth(ctx, "admin"),
    )
    assert approved.status_code == 200, approved.text
    result = approved.json()
    assert result["approval"]["status"] == "approved"
    assert result["approval"]["decided_by"] == "admin"
    cloned = result["voice"]
    assert cloned["clone_status"] == "cloned"
    assert cloned["provider"] == "fake-voice-clone"
    assert cloned["model"] == "qwen3-tts-clone-fake"
    assert cloned["ref_audio_path"] == body["ref_audio_path"]
    assert cloned["style"] == "energetic"
    assert cloned["metadata"]["clone"]["cloned"] is True
    assert cloned["consent_valid"]["clone"]["valid"] is True
    types = event_types(ctx)
    assert "approval.decided" in types and "voice.cloned" in types
    with ctx.app.state.db.connect() as db:
        call = db.execute(
            "SELECT * FROM provider_call WHERE task='voice.clone'"
        ).fetchone()
    assert call is not None and call["provider"] == "fake-voice-clone"
    # decisions are final
    again = ctx.client.post(
        BASE + f"/approvals/{approval_id}/approve", headers=auth(ctx, "admin")
    )
    assert again.status_code == 409 and again.json()["code"] == "already_decided"


def test_clone_reject_and_generic_approval(ctx):
    voice = create_voice(ctx)
    clone = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone", headers=auth(ctx, "trainer")
    )
    assert clone.status_code == 202
    approval_id = clone.json()["approval_id"]
    rejected = ctx.client.post(
        BASE + f"/approvals/{approval_id}/reject",
        json={"reason": "not allowed"},
        headers=auth(ctx, "admin"),
    )
    assert rejected.status_code == 200
    assert rejected.json()["approval"]["status"] == "rejected"
    assert rejected.json()["approval"]["reason"] == "not allowed"
    current = ctx.client.get(
        BASE + f"/voices/{voice['id']}", headers=auth(ctx, "reader")
    ).json()
    assert current["clone_status"] is None

    # generic high-risk approval (e.g. external export)
    created = ctx.client.post(
        BASE + "/approvals",
        json={"type": "external_export", "target": "ep1", "payload": {"dataset": "d1"}},
        headers=auth(ctx, "producer"),
    )
    assert created.status_code == 201
    generic_id = created.json()["id"]
    approved = ctx.client.post(
        BASE + f"/approvals/{generic_id}/approve", headers=auth(ctx, "admin")
    )
    assert approved.status_code == 200
    assert approved.json()["approval"]["status"] == "approved"
    assert "voice" not in approved.json()
    assert ctx.client.get(
        BASE + "/approvals/missing", headers=auth(ctx, "reader")
    ).status_code == 404
    assert ctx.client.post(
        BASE + "/approvals", json={"type": "Bad Type", "target": "x"}, headers=auth(ctx, "producer")
    ).status_code == 422


def _dub_job(ctx, voice_id: str, key: str):
    body = {
        "episode_id": "ep1",
        "script_version": 1,
        "target_language": "en",
        "voice_map": {"ollie": voice_id},
        "lines": [
            {"start_frame": 0, "end_frame": 147, "text": "Hello Ollie.", "speaker": "ollie"},
            {"start_frame": 147, "end_frame": 294, "text": "Great work!", "speaker": "ollie"},
        ],
        "lip_sync": False,
    }
    response = ctx.client.post(
        BASE + "/dubbing/jobs", json=body, headers=headers(ctx, "producer", key)
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_revoke_cascade_marks_jobs_and_assets_stale_and_blocks(ctx):
    voice = create_voice(ctx)
    other = create_voice(ctx, name="Other Voice")
    job = _dub_job(ctx, voice["id"], "dub-1")
    assert job["status"] == "succeeded"
    assert job["output_asset_id"]
    other_job = _dub_job(ctx, other["id"], "dub-2")
    # a pending clone approval for the revoked voice must be auto-rejected
    pending = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone", headers=auth(ctx, "voicer")
    ).json()
    # extra lipsync asset referencing the voice directly
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
            "series_id,episode_id,metadata_json,created_at,updated_at) "
            "VALUES('lipsync_1','lipsync',1,NULL,?, 'verified','ready','s1','ep1',?, '2026-01-01','2026-01-01')",
            (voice["id"], json.dumps({"voice_id": voice["id"]})),
        )

    # revoke needs the voice scope specifically
    assert ctx.client.post(
        BASE + f"/voices/{voice['id']}/revoke", headers=auth(ctx, "producer")
    ).status_code == 403
    assert ctx.client.post(
        BASE + f"/voices/{voice['id']}/revoke", headers=auth(ctx, "trainer")
    ).status_code == 403

    revoked = ctx.client.post(
        BASE + f"/voices/{voice['id']}/revoke",
        json={"reason": "withdrawn by owner"},
        headers=auth(ctx, "voice_only"),
    )
    assert revoked.status_code == 200, revoked.text
    data = revoked.json()
    assert data["voice"]["status"] == "revoked"
    assert data["voice"]["consent"]["revoked_at"]
    assert data["voice"]["consent_valid"]["dubbing"]["valid"] is False
    assert data["event"] == "voice.consent_revoked"
    assert job["id"] in data["cascade"]["dubbing_jobs"]
    assert job["output_asset_id"] in data["cascade"]["audio_assets"]
    assert "lipsync_1" in data["cascade"]["audio_assets"]
    assert pending["approval_id"] in data["cascade"]["rejected_approvals"]

    with ctx.app.state.db.connect() as db:
        stale_job = db.execute(
            "SELECT status, stale_at, stale_reason FROM dubbing_job WHERE id=?",
            (job["id"],),
        ).fetchone()
        assert stale_job["status"] == "stale"
        assert stale_job["stale_reason"] == "voice_consent_revoked"
        assert stale_job["stale_at"]
        other_row = db.execute(
            "SELECT status FROM dubbing_job WHERE id=?", (other_job["id"],)
        ).fetchone()
        assert other_row["status"] == "succeeded"
        asset = db.execute(
            "SELECT status, stale_at FROM audio_asset WHERE id=?",
            (job["output_asset_id"],),
        ).fetchone()
        assert asset["status"] == "stale" and asset["stale_at"]
        lipsync = db.execute(
            "SELECT status FROM audio_asset WHERE id='lipsync_1'"
        ).fetchone()
        assert lipsync["status"] == "stale"
        consent_rows = db.execute(
            "SELECT revoked_at FROM voice_consent WHERE voice_id=?",
            (voice["id"],),
        ).fetchall()
        assert consent_rows and all(r["revoked_at"] for r in consent_rows)
        approval_row = db.execute(
            "SELECT status, decided_by FROM approval_request WHERE id=?",
            (pending["approval_id"],),
        ).fetchone()
        assert approval_row["status"] == "rejected"
        assert approval_row["decided_by"] == "system:consent_revoked"

    revoked_events = events_of(ctx, "voice.consent_revoked")
    assert len(revoked_events) == 1
    payload = revoked_events[0]["payload"]
    assert payload["voice_id"] == voice["id"]
    assert job["id"] in payload["stale_dubbing_jobs"]
    assert payload["reason"] == "withdrawn by owner"

    # delivery-side queries refuse the stale output and the revoked voice
    fetched = ctx.client.get(
        BASE + f"/dubbing/jobs/{job['id']}", headers=auth(ctx, "reader")
    ).json()
    assert fetched["stale"] is True
    assert fetched["output"]["status"] == "stale"
    assert fetched["output"]["deliverable"] is False
    assert "asset_stale" in fetched["output"]["delivery_reasons"]
    assert fetched["voice_consent"][voice["id"]]["valid"] is False
    tracks = ctx.client.get(
        BASE + "/audio/tracks", params={"type": "lipsync"}, headers=auth(ctx, "reader")
    ).json()
    assert tracks[0]["deliverable"] is False and tracks[0]["status"] == "stale"

    # further clone / dubbing using the revoked voice is refused
    clone_blocked = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone", headers=auth(ctx, "voicer")
    )
    assert clone_blocked.status_code == 409
    assert clone_blocked.json()["code"] == "voice_consent_revoked"
    dub_blocked = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "en",
            "voice_map": {"ollie": voice["id"]},
            "lines": [{"start_frame": 0, "end_frame": 147, "text": "Hi", "speaker": "ollie"}],
        },
        headers=auth(ctx, "producer"),
    )
    assert dub_blocked.status_code == 409
    assert dub_blocked.json()["code"] == "voice_consent_revoked"

    # revoking again is idempotent and still reports the cascade
    again = ctx.client.post(
        BASE + f"/voices/{voice['id']}/revoke", headers=auth(ctx, "voicer")
    )
    assert again.status_code == 200
    assert again.json()["revoked_at"] == data["revoked_at"]


def test_clone_ref_text_validation_and_blank_normalization(ctx):
    voice = create_voice(ctx)
    too_long = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json={
            "ref_audio_path": "library/voices/clone_ref.wav",
            "ref_text": "x" * 2001,
        },
        headers=headers(ctx, "voicer", "clone-long-ref-text"),
    )
    assert too_long.status_code == 422
    assert too_long.json()["code"] == "invalid_input"

    blank = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json={"ref_audio_path": "library/voices/clone_ref.wav", "ref_text": "   "},
        headers=headers(ctx, "voicer", "clone-blank-ref-text"),
    )
    assert blank.status_code == 202, blank.text
    assert blank.json()["approval"]["payload"]["patch"]["ref_text"] is None
