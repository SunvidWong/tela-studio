"""Delivery gate helpers, schema idempotency and cross-cutting API errors."""

from __future__ import annotations

import json

from test_audio_api_support import (
    BASE,
    CONSENT_HASH,
    FUTURE,
    PAST,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    headers,
    set_adapters,
)

from app.audio_api import (
    AudioAdapters,
    FakeTTSProvider,
    apply_audio_migrations,
    can_deliver,
    referenced_voice_ids,
    verify_assets_for_delivery,
)
from app.audio_api.consent import evaluate_consent, parse_expiry
from app.providers.ledger import Budget, InMemoryLedger, Price


def _voice(**overrides):
    voice = {
        "id": "v1",
        "status": "active",
        "consent_hash": CONSENT_HASH,
        "consent_scope": ["dubbing", "clone"],
        "expires_at": FUTURE,
        "revoked_at": None,
    }
    voice.update(overrides)
    return voice


def _asset(**overrides):
    asset = {
        "id": "a1",
        "type": "music",
        "status": "ready",
        "license_status": "verified",
        "stale_at": None,
        "metadata": {},
    }
    asset.update(overrides)
    return asset


def test_can_deliver_pure_rules():
    decision = can_deliver(_asset(license_status="unverified"))
    assert decision.allowed is False
    assert decision.reasons == ("license_unverified",)
    assert decision.asset_id == "a1"

    assert can_deliver(_asset()).allowed is True
    assert can_deliver(_asset(license_status=None)).reasons == ("license_unverified",)
    assert can_deliver(_asset(license_status="rejected")).reasons == ("license_rejected",)

    assert can_deliver(_asset(status="stale")).reasons[0] == "asset_stale"
    assert "asset_stale" in can_deliver(_asset(stale_at="2026-01-01")).reasons
    assert "asset_failed" in can_deliver(_asset(status="failed")).reasons

    # metadata_json string is parsed
    row = _asset(metadata=None, metadata_json=json.dumps({"voice_ids": ["v2"]}))
    assert referenced_voice_ids(row) == ["v2"]

    # voice consent checks when a voice lookup is supplied
    good = _asset(type="dubbing", voice_id="v1")
    assert can_deliver(good, voices={"v1": _voice()}).allowed is True
    assert can_deliver(good, voices={"v1": _voice(revoked_at="2026-01-01")}).reasons == (
        "voice_consent_revoked",
    )
    assert can_deliver(good, voices={"v1": _voice(status="revoked")}).reasons == (
        "voice_consent_revoked",
    )
    assert can_deliver(good, voices={"v1": _voice(expires_at=PAST)}).reasons == (
        "voice_consent_expired",
    )
    assert can_deliver(
        good, voices={"v1": _voice(consent_hash=None, consent_scope=[])}
    ).reasons == ("voice_consent_missing",)
    assert can_deliver(
        good, voices={"v1": _voice(consent_scope=["clone"])}
    ).reasons == ("voice_consent_scope_denied",)
    assert can_deliver(good, voices={}).reasons == ("voice_missing",)
    # metadata voice_map is checked as well
    mapped = _asset(
        type="dubbing",
        voice_id=None,
        metadata={"voice_map": {"ollie": "v1"}},
    )
    assert can_deliver(mapped, voices={"v1": _voice(expires_at=PAST)}).reasons == (
        "voice_consent_expired",
    )
    # callable lookup
    assert can_deliver(mapped, voices=lambda vid: _voice(id=vid)).allowed is True

    # same asset without a voice lookup skips voice checks (pure asset check)
    assert can_deliver(good, voices=None).allowed is True


def test_consent_evaluation_and_expiry_parsing():
    assert parse_expiry("2030-01-01").hour == 23
    assert parse_expiry("2030-01-01T00:00:00Z").tzinfo is not None
    assert evaluate_consent(_voice(), "dubbing") == []
    assert evaluate_consent(_voice(), "clone") == []
    assert evaluate_consent(_voice(consent_scope=["dubbing"]), "clone") == [
        "voice_consent_scope_denied"
    ]
    assert evaluate_consent(_voice(consent_scope=["all"]), "clone") == []
    assert evaluate_consent(_voice(expires_at=None), "dubbing") == [
        "voice_consent_expiry_required"
    ]
    assert evaluate_consent(_voice(expires_at="not-a-date"), "dubbing") == [
        "voice_consent_expiry_invalid"
    ]
    assert evaluate_consent(_voice(revoked_at="x"), "dubbing") == [
        "voice_consent_revoked"
    ]
    assert evaluate_consent(_voice(status="revoked"), "clone") == [
        "voice_consent_revoked"
    ]


def test_verify_assets_for_delivery_direct_db(ctx):
    voice = create_voice(ctx)
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
            "series_id,episode_id,metadata_json,created_at,updated_at) "
            "VALUES('a_ok','music',1,NULL,NULL,'verified','ready','s1','ep1','{}','t','t')"
        )
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
            "series_id,episode_id,metadata_json,created_at,updated_at) "
            "VALUES('a_unverified','music',1,NULL,NULL,'unverified','ready','s1','ep1','{}','t','t')"
        )
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
            "series_id,episode_id,metadata_json,created_at,updated_at) "
            "VALUES('a_dub','dubbing',1,NULL,?, 'verified','ready','s1','ep1',?,'t','t')",
            (voice["id"], json.dumps({"voice_map": {"ollie": voice["id"]}})),
        )
        report = verify_assets_for_delivery(
            db, episode_id="ep1", asset_ids=["missing_asset"]
        )
    assert report["ok"] is False
    blocked = {item["asset_id"]: item["reasons"] for item in report["blocked"]}
    assert blocked["a_unverified"] == ["license_unverified"]
    assert blocked["missing_asset"] == ["asset_missing"]
    assert "a_ok" in report["allowed"] and "a_dub" in report["allowed"]
    assert report["checked"] == 4

    # revoking the voice blocks the dubbing asset in the report
    ctx.client.post(
        BASE + f"/voices/{voice['id']}/revoke", headers=auth(ctx, "voicer")
    )
    with ctx.app.state.db.connect() as db:
        report = verify_assets_for_delivery(db, asset_ids=["a_dub"])
    assert report["ok"] is False
    assert report["blocked"] == [
        {"asset_id": "a_dub", "reasons": ["asset_stale", "voice_consent_revoked"]}
    ]


def test_schema_migration_is_idempotent(ctx):
    with ctx.app.state.db.write() as db:
        apply_audio_migrations(db)
        apply_audio_migrations(db)
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"audio_generation", "music_selection", "voice_consent"} <= tables
        voice_cols = {
            row[1] for row in db.execute("PRAGMA table_info(voice_profile)")
        }
        assert {"role", "language", "clone_status", "created_by"} <= voice_cols
        asset_cols = {
            row[1] for row in db.execute("PRAGMA table_info(audio_asset)")
        }
        assert {"license_status", "sha256", "metadata_json", "stale_at"} <= asset_cols
        job_cols = {row[1] for row in db.execute("PRAGMA table_info(dubbing_job)")}
        assert {"results_json", "stems_json", "version", "stale_reason"} <= job_cols
        call_cols = {row[1] for row in db.execute("PRAGMA table_info(provider_call)")}
        assert {"model_snapshot", "usage_json", "episode_id"} <= call_cols
    # the core routes still answer on the same app
    assert ctx.client.get(BASE + "/health").json() == {"status": "ok"}


def test_idempotency_key_validation_and_missing_resources(ctx):
    body = {"prompt": "jingle", "duration": 1.0}
    blank = ctx.client.post(
        BASE + "/audio/music:generate",
        json=body,
        headers=headers(ctx, "producer", "   "),
    )
    assert blank.status_code == 422 and blank.json()["code"] == "invalid_key"
    assert ctx.client.post(
        BASE + "/audio/music:generate", json=body, headers=auth(ctx, "producer")
    ).status_code == 201
    # request validation errors use the core error envelope
    invalid = ctx.client.post(
        BASE + "/audio/music:generate",
        json={"prompt": ""},
        headers=auth(ctx, "producer"),
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_input"
    assert invalid.json()["message"] == "invalid input"
    assert invalid.json()["request_id"] == invalid.headers["X-Request-ID"]


def test_dubbing_provider_ledger_records_tts_usage(ctx):
    voice = create_voice(ctx)
    ledger = InMemoryLedger()
    set_adapters(
        ctx,
        AudioAdapters(
            tts=FakeTTSProvider(
                durations=[1.0, 1.0], price=Price(second=500, call=1000)
            ),
            ledger=ledger,
            budget=Budget(per_day=1_000_000),
        ),
    )
    body = {
        "episode_id": "ep1",
        "script_version": 1,
        "target_language": "en",
        "voice_map": {"ollie": voice["id"]},
        "lines": [
            {"start_frame": 0, "end_frame": 147, "text": "One.", "speaker": "ollie"},
            {"start_frame": 147, "end_frame": 294, "text": "Two.", "speaker": "ollie"},
        ],
    }
    response = ctx.client.post(
        BASE + "/dubbing/jobs", json=body, headers=auth(ctx, "producer")
    )
    assert response.status_code == 201 and response.json()["status"] == "succeeded"
    records = ledger.records()
    assert len(records) == 2
    assert all(r["status"] == "ok" for r in records)
    assert [r["actual_cost"] for r in records] == [1500, 1500]
    assert ledger.usage(episode="ep1") == 3000
    with ctx.app.state.db.connect() as db:
        rows = db.execute("SELECT * FROM provider_call").fetchall()
        assert len(rows) == 2
        assert rows[0]["cost"] == 0.0015
