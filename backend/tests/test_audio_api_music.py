"""Music / SFX generation, library filters, music selection and delivery gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    events_of,
    headers,
    set_adapters,
)

from app.audio_api import AudioAdapters, FakeMusicProvider
from app.providers.base import ProviderError
from app.providers.ledger import Budget, InMemoryLedger, Price

MUSIC_BODY = {
    "prompt": "cheerful ukulele children's theme",
    "style": "upbeat",
    "lyrics": None,
    "bpm": 110,
    "duration": 12.25,
    "instrumental": True,
    "provider": "fake-ace-step",
    "route": "music.generate",
    "episode_id": "ep1",
    "title": "Ollie theme",
}


def _generate(ctx, kind="music", body=None, key=None, token="producer"):
    path = f"{BASE}/audio/{kind}:generate"
    h = headers(ctx, token, key) if token else ({"Idempotency-Key": key} if key else {})
    return ctx.client.post(
        path,
        json=body if body is not None else MUSIC_BODY,
        headers=h,
    )


def test_music_generate_asset_events_and_provider_call(ctx):
    response = _generate(ctx, key="music-1")
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["kind"] == "music" and data["status"] == "succeeded"
    assert data["id"].startswith("musicgen_")
    assert data["asset_id"].startswith("music_")
    assert data["provider"] == "fake-ace-step"
    assert data["model"] == "ace-step-1.5-fake"
    assert data["license_status"] == "unverified"
    assert data["deliverable"] is False
    assert data["delivery_reasons"] == ["license_unverified"]
    asset = data["asset"]
    assert asset["type"] == "music" and asset["version"] == 1
    assert asset["license_status"] == "unverified"
    assert asset["status"] == "ready"
    assert asset["duration_sec"] == 12.25
    assert asset["lufs"] == -16.0 and asset["true_peak_db"] == -1.0
    assert asset["series_id"] == "s1" and asset["episode_id"] == "ep1"
    assert asset["metadata"]["bpm"] == 110
    assert asset["metadata"]["style"] == "upbeat"
    assert asset["metadata"]["placeholder"] is True
    placeholder = Path(asset["path"])
    assert placeholder.is_file() and placeholder.is_relative_to(ctx.tmp_path)
    assert hashlib.sha256(placeholder.read_bytes()).hexdigest() == asset["sha256"]

    types = event_types(ctx)
    assert types == ["music.queued", "music.started", "music.done"]
    done = events_of(ctx, "music.done")[0]
    assert done["target"] == data["id"]
    assert done["payload"]["asset_id"] == data["asset_id"]
    assert done["payload"]["license_status"] == "unverified"
    with ctx.app.state.db.connect() as db:
        call = db.execute(
            "SELECT * FROM provider_call WHERE task='music.generate'"
        ).fetchone()
    assert call is not None
    assert call["provider"] == "fake-ace-step"
    assert call["model"] == "ace-step-1.5-fake"
    assert call["episode_id"] == "ep1" and call["series_id"] == "s1"
    usage = json.loads(call["usage_json"])
    assert usage["seconds"] == 13 and usage["calls"] == 1


def test_generate_idempotency_and_conflict(ctx):
    first = _generate(ctx, key="same-key")
    assert first.status_code == 201
    replay = _generate(ctx, key="same-key")
    assert replay.status_code == 201 and replay.json() == first.json()
    with ctx.app.state.db.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM audio_generation").fetchone()[0]
        assert count == 1
        assert len(events_of(ctx, "music.done")) == 1
    conflict = _generate(ctx, body=MUSIC_BODY | {"prompt": "something else"}, key="same-key")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"
    other = _generate(ctx, key="other-key")
    assert other.status_code == 201
    assert other.json()["id"] != first.json()["id"]


def test_sfx_generate_and_scope_checks(ctx):
    body = {
        "prompt": "soft whoosh transition",
        "style": "gentle",
        "duration": 1.5,
        "episode_id": "ep1",
    }
    assert _generate(ctx, kind="sfx", body=body, token=None).status_code == 401
    assert _generate(ctx, kind="sfx", body=body, token="reader").status_code == 403
    response = _generate(ctx, kind="sfx", body=body)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["kind"] == "sfx" and data["asset"]["type"] == "sfx"
    assert data["asset"]["duration_sec"] == 1.5
    assert set(event_types(ctx)) == {"sfx.queued", "sfx.started", "sfx.done"}
    assert events_of(ctx, "sfx.done")[0]["payload"]["asset_id"] == data["asset_id"]

    unknown_episode = _generate(
        ctx, body=MUSIC_BODY | {"episode_id": "missing"}
    )
    assert unknown_episode.status_code == 404
    add_token(ctx, "s2_producer", ["produce", "read"], series=["s2"])
    cross = _generate(ctx, token="s2_producer")
    assert cross.status_code == 403
    bad = _generate(ctx, body=MUSIC_BODY | {"duration": -1})
    assert bad.status_code == 422
    extra = _generate(ctx, body=MUSIC_BODY | {"unexpected": True})
    assert extra.status_code == 422


def test_generate_cost_ledger_and_failure_event(ctx):
    price = Price(second=1000, call=5000)
    ledger = InMemoryLedger()
    set_adapters(
        ctx,
        AudioAdapters(
            music=FakeMusicProvider(
                price=price, model_snapshot="ace-step-1.5@sha256:abcd"
            ),
            ledger=ledger,
            budget=Budget(per_day=10_000_000),
        ),
    )
    response = _generate(ctx, body=MUSIC_BODY | {"duration": 10.0})
    assert response.status_code == 201
    data = response.json()
    assert data["model_snapshot"] == "ace-step-1.5@sha256:abcd"
    with ctx.app.state.db.connect() as db:
        call = db.execute("SELECT * FROM provider_call").fetchone()
    # 10s * 1000 + 1 call * 5000 = 15000 microcredits = 0.015
    assert call["cost"] == 0.015
    assert json.loads(call["usage_json"])["cost_microcredits"] == 15000
    assert call["model_snapshot"] == "ace-step-1.5@sha256:abcd"
    records = ledger.records()
    assert len(records) == 1
    assert records[0]["status"] == "ok"
    assert records[0]["actual_cost"] == 15000
    assert ledger.usage(episode="ep1") == 15000

    # failing provider -> failed generation + music.failed event, no asset
    set_adapters(ctx, AudioAdapters(music=FakeMusicProvider(error=ProviderError("boom"))))
    failed = _generate(ctx, body=MUSIC_BODY | {"prompt": "fail please"})
    assert failed.status_code == 201
    payload = failed.json()
    assert payload["status"] == "failed" and payload["asset_id"] is None
    assert "boom" in payload["error"]
    assert "music.failed" in event_types(ctx)
    with ctx.app.state.db.connect() as db:
        assets = db.execute("SELECT COUNT(*) FROM audio_asset").fetchone()[0]
        assert assets == 1  # only the successful one
        calls = db.execute("SELECT COUNT(*) FROM provider_call").fetchone()[0]
        assert calls == 1


def test_get_generation_and_tracks_filters(ctx):
    music_ep = _generate(ctx, body=MUSIC_BODY, key="m1").json()
    sfx_ep = _generate(
        ctx,
        kind="sfx",
        body={"prompt": "pop", "duration": 1.0, "episode_id": "ep1"},
        key="s1",
    ).json()
    music_lib = _generate(
        ctx, body=MUSIC_BODY | {"episode_id": None, "prompt": "library jingle"}, key="m2"
    ).json()

    fetched = ctx.client.get(
        BASE + f"/audio/generations/{music_ep['id']}", headers=auth(ctx, "reader")
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == music_ep["id"]
    assert fetched.json()["deliverable"] is False
    assert ctx.client.get(
        BASE + "/audio/generations/missing", headers=auth(ctx, "reader")
    ).status_code == 404
    assert ctx.client.get(
        BASE + f"/audio/generations/{music_ep['id']}"
    ).status_code == 401
    assert ctx.client.get(
        BASE + f"/audio/generations/{music_ep['id']}", headers=auth(ctx, "reader")
    ).json()["asset"]["license_status"] == "unverified"

    all_tracks = ctx.client.get(BASE + "/audio/tracks", headers=auth(ctx, "reader"))
    assert all_tracks.status_code == 200
    assert len(all_tracks.json()) == 3
    assert all(t["license_status"] == "unverified" for t in all_tracks.json())
    music_only = ctx.client.get(
        BASE + "/audio/tracks", params={"type": "music"}, headers=auth(ctx, "reader")
    ).json()
    assert {t["id"] for t in music_only} == {
        music_ep["asset_id"],
        music_lib["asset_id"],
    }
    ep_only = ctx.client.get(
        BASE + "/audio/tracks", params={"episode": "ep1"}, headers=auth(ctx, "reader")
    ).json()
    assert {t["id"] for t in ep_only} == {
        music_ep["asset_id"],
        sfx_ep["asset_id"],
    }
    library = ctx.client.get(BASE + "/library/music", headers=auth(ctx, "reader")).json()
    assert {t["id"] for t in library} == {music_ep["asset_id"], music_lib["asset_id"]}

    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE audio_asset SET license_status='verified' WHERE id=?",
            (music_ep["asset_id"],),
        )
    verified = ctx.client.get(
        BASE + "/audio/tracks",
        params={"license_status": "verified"},
        headers=auth(ctx, "reader"),
    ).json()
    assert [t["id"] for t in verified] == [music_ep["asset_id"]]
    assert verified[0]["deliverable"] is True
    assert verified[0]["delivery_reasons"] == []
    assert ctx.client.get(
        BASE + "/audio/tracks", params={"type": "weird"}, headers=auth(ctx, "reader")
    ).status_code == 422
    assert ctx.client.get(
        BASE + "/audio/tracks",
        params={"license_status": "unknown"},
        headers=auth(ctx, "reader"),
    ).status_code == 422
    assert ctx.client.get(BASE + "/audio/tracks").status_code == 401

    add_token(ctx, "s2_reader", ["read"], series=["s2"])
    scoped = ctx.client.get(
        BASE + "/audio/tracks", headers=auth(ctx, "s2_reader")
    ).json()
    # series-scoped token sees only the global (series_id NULL) library asset
    assert [t["id"] for t in scoped] == [music_lib["asset_id"]]
    forbidden = ctx.client.get(
        BASE + f"/audio/generations/{music_ep['id']}", headers=auth(ctx, "s2_reader")
    )
    assert forbidden.status_code == 403


def test_music_select_updates_cut_tracks_and_version(ctx):
    first = _generate(ctx, body=MUSIC_BODY, key="sel-1").json()
    second = _generate(
        ctx, body=MUSIC_BODY | {"prompt": "second candidate"}, key="sel-2"
    ).json()
    body = {"asset_id": first["asset_id"], "track_type": "music", "meta": {"loop": True}}
    assert ctx.client.post(
        BASE + "/episodes/ep1/music:select", json=body, headers=auth(ctx, "reader")
    ).status_code == 403
    selected = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json=body,
        headers=headers(ctx, "producer", "select-1"),
    )
    assert selected.status_code == 201, selected.text
    data = selected.json()
    assert data["id"].startswith("sel_")
    assert data["cut_version"] == 1 and data["cut_status"] == "draft"
    assert data["license_status"] == "unverified"
    assert data["deliverable"] is False
    assert "license_unverified" in data["warnings"]
    assert len(data["tracks"]) == 1
    track = data["tracks"][0]
    assert track["type"] == "music"
    assert track["asset_id"] == first["asset_id"]
    assert track["version"] == 1
    assert track["meta"]["loop"] is True
    assert track["meta"]["license_status"] == "unverified"
    with ctx.app.state.db.connect() as db:
        cut = db.execute(
            "SELECT * FROM episode_cut WHERE id=?", (data["cut_id"],)
        ).fetchone()
        assert cut["episode_id"] == "ep1" and cut["status"] == "draft"
        assert json.loads(cut["tracks_json"])["tracks"][0]["asset_id"] == first["asset_id"]
        selection = db.execute(
            "SELECT * FROM music_selection WHERE id=?", (data["id"],)
        ).fetchone()
        assert json.loads(selection["previous_tracks_json"])["tracks"] == []
    assert "music.selected" in event_types(ctx)

    # selecting another candidate replaces the draft cut music lane and bumps version
    replaced = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": second["asset_id"], "track_type": "music"},
        headers=auth(ctx, "producer"),
    ).json()
    assert replaced["cut_id"] == data["cut_id"]
    assert replaced["cut_version"] == 2
    assert replaced["tracks"][0]["asset_id"] == second["asset_id"]
    assert replaced["previous_tracks"][0]["asset_id"] == first["asset_id"]

    # frozen cut -> a new draft cut version is created, frozen cut untouched
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE episode_cut SET status='frozen', approved_by='owner' WHERE id=?",
            (data["cut_id"],),
        )
    third = _generate(ctx, body=MUSIC_BODY | {"prompt": "third candidate"}, key="sel-3").json()
    new_cut = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": third["asset_id"], "track_type": "music"},
        headers=auth(ctx, "producer"),
    ).json()
    assert new_cut["cut_id"] != data["cut_id"]
    assert new_cut["cut_version"] == 3
    with ctx.app.state.db.connect() as db:
        frozen = db.execute(
            "SELECT status, tracks_json FROM episode_cut WHERE id=?", (data["cut_id"],)
        ).fetchone()
        assert frozen["status"] == "frozen"
        assert json.loads(frozen["tracks_json"])["tracks"][0]["asset_id"] == second["asset_id"]

    # validation and error paths
    sfx = _generate(
        ctx, kind="sfx", body={"prompt": "ding", "duration": 0.8, "episode_id": "ep1"}
    ).json()
    mismatch = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": sfx["asset_id"], "track_type": "music"},
        headers=auth(ctx, "producer"),
    )
    assert mismatch.status_code == 422 and mismatch.json()["code"] == "invalid_asset_type"
    assert ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": "missing", "track_type": "music"},
        headers=auth(ctx, "producer"),
    ).status_code == 404
    assert ctx.client.post(
        BASE + "/episodes/missing/music:select",
        json={"asset_id": third["asset_id"], "track_type": "music"},
        headers=auth(ctx, "producer"),
    ).status_code == 404
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE audio_asset SET status='stale' WHERE id=?", (sfx["asset_id"],)
        )
    stale = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": sfx["asset_id"], "track_type": "sfx"},
        headers=auth(ctx, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "asset_stale"


def test_delivery_gate_endpoint_blocks_unverified_and_stale_tracks(ctx):
    generated = _generate(ctx, body=MUSIC_BODY, key="gate-1").json()
    asset_id = generated["asset_id"]
    assert ctx.client.get(BASE + "/audio/delivery-gate", headers=auth(ctx, "reader")).status_code == 422
    assert ctx.client.get(BASE + "/audio/delivery-gate").status_code == 401
    assert ctx.client.get(
        BASE + "/audio/delivery-gate", params={"episode_id": "missing"}, headers=auth(ctx, "reader")
    ).status_code == 404
    blocked = ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"episode_id": "ep1"},
        headers=auth(ctx, "reader"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "delivery_blocked"
    details = blocked.json()["details"]
    assert details["ok"] is False
    assert details["blocked"] == [
        {"asset_id": asset_id, "reasons": ["license_unverified"]}
    ]
    informative = ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"episode_id": "ep1", "informative": 1},
        headers=auth(ctx, "reader"),
    )
    assert informative.status_code == 200 and informative.json()["ok"] is False

    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE audio_asset SET license_status='verified' WHERE id=?", (asset_id,)
        )
    ok = ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"episode_id": "ep1"},
        headers=auth(ctx, "reader"),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True and ok.json()["allowed"] == [asset_id]

    selected = ctx.client.post(
        BASE + "/episodes/ep1/music:select",
        json={"asset_id": asset_id, "track_type": "music"},
        headers=auth(ctx, "producer"),
    )
    assert selected.status_code == 201
    assert selected.json()["deliverable"] is True
    assert selected.json()["warnings"] == []
    # gate passes with an intact cut track
    assert ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"episode_id": "ep1"},
        headers=auth(ctx, "reader"),
    ).status_code == 200

    # asset version bump makes the cut track reference stale/mismatched
    with ctx.app.state.db.write() as db:
        db.execute("UPDATE audio_asset SET version=2 WHERE id=?", (asset_id,))
    mismatch = ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"episode_id": "ep1"},
        headers=auth(ctx, "reader"),
    )
    assert mismatch.status_code == 409
    assert {"asset_id": asset_id, "reasons": ["track_version_mismatch"]} in mismatch.json()["details"]["blocked"]

    missing = ctx.client.get(
        BASE + "/audio/delivery-gate",
        params={"asset_id": ["does-not-exist"]},
        headers=auth(ctx, "reader"),
    )
    assert missing.status_code == 409
    assert missing.json()["details"]["blocked"] == [
        {"asset_id": "does-not-exist", "reasons": ["asset_missing"]}
    ]


def test_dialogue_strategy_helper(ctx):
    tables = ("event", "audio_generation", "audio_asset", "episode_cut", "music_selection")
    # Warm the audio router once so its idempotent migrations have created the
    # audio tables; this GET does not write any rows.
    warm = ctx.client.get(BASE + "/audio/tracks", headers=auth(ctx, "reader"))
    assert warm.status_code == 200, warm.text
    with ctx.app.state.db.connect() as db:
        before = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
    native = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={"episode_id": "ep1", "whisper_issues": ["missing line"], "retries": 1},
        headers=auth(ctx, "reader"),
    )
    assert native.status_code == 200, native.text
    data = native.json()
    assert data["audio_policy"] == "native"
    assert data["default_policy"] == "native"
    assert data["should_replace"] is False
    assert data["recommended_action"] == "keep_native_audio"
    assert data["tela_audio_args"] == ["--audio", "generate"]
    assert data["min_retries_before_replace"] == 2

    replace = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={"episode_id": "ep1", "whisper_issues": ["missing line"], "retries": 2},
        headers=auth(ctx, "reader"),
    ).json()
    assert replace["should_replace"] is True
    assert replace["recommended_action"] == "replace_with_tts_or_external_dub"

    clean = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={"episode_id": "ep1", "whisper_issues": [], "retries": 5},
        headers=auth(ctx, "reader"),
    ).json()
    assert clean["should_replace"] is False

    external = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={
            "audio_policy": "external_dub",
            "external_audio_path": "projects/s1/episodes/ep1/audio/dub.wav",
        },
        headers=auth(ctx, "reader"),
    ).json()
    assert external["tela_audio_args"] == [
        "--audio",
        "projects/s1/episodes/ep1/audio/dub.wav",
    ]
    missing_path = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={"audio_policy": "external_dub"},
        headers=auth(ctx, "reader"),
    )
    assert missing_path.status_code == 422
    bad_policy = ctx.client.post(
        BASE + "/audio/dialogue-strategy",
        json={"audio_policy": "noisy"},
        headers=auth(ctx, "reader"),
    )
    assert bad_policy.status_code == 422
    assert ctx.client.post(BASE + "/audio/dialogue-strategy", json={}).status_code == 401
    assert ctx.client.post(
        BASE + "/audio/dialogue-strategy", json={}, headers=auth(ctx, "voice_only")
    ).status_code == 403
    # Scope stays `read` because the route is a pure planning helper: no DB
    # writes, events, provider calls or generated artifacts.
    with ctx.app.state.db.connect() as db:
        after = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
    assert after == before
