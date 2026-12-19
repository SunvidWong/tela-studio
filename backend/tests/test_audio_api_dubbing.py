"""Dubbing jobs: sentence windows, duration fit, consent gate, cancel, idempotency."""

from __future__ import annotations

import json
from pathlib import Path

from app.audio_api import AudioAdapters, FakeTTSProvider
from app.audio_api.adapters import FakeLLMShortener
from app.providers.base import ProviderError
from test_audio_api_support import (
    BASE,
    FUTURE,
    PAST,
    add_token,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    events_of,
    headers,
    set_adapters,
)

FRAMES = [0, 73.5, 147, 220.5, 294]
TEXTS = [
    "Hello Ollie.",
    "Let us count together.",
    "This is a rather long sentence that needs shortening.",
    "This line is impossible to fit.",
]


def _body(voice_id: str, *, lines=None, voice_map=None, lip_sync=False, key=None):
    return {
        "episode_id": "ep1",
        "script_version": 3,
        "target_language": "en",
        "voice_map": voice_map if voice_map is not None else {"ollie": voice_id},
        "lines": lines
        if lines is not None
        else [
            {
                "start_frame": FRAMES[i],
                "end_frame": FRAMES[i + 1],
                "text": TEXTS[i],
                "speaker": "ollie",
            }
            for i in range(4)
        ],
        "lip_sync": lip_sync,
    }


def _fit_llm_shortener(calls):
    def hook(text, target_duration_sec):
        calls.append((text, target_duration_sec))
        if "impossible" in text.lower():
            return None
        return ("Short line.", max(0.1, target_duration_sec - 0.2))

    return hook


def test_dubbing_fit_statuses_placeholder_output_and_events(ctx):
    voice = create_voice(ctx)
    calls = []
    set_adapters(
        ctx,
        AudioAdapters(
            tts=FakeTTSProvider(durations=[2.5, 3.3, 4.5, 9.0]),
            llm_shorten=_fit_llm_shortener(calls),
        ),
    )
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(voice["id"]),
        headers=headers(ctx, "producer", "dub-fit"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "needs_human"
    assert job["target_language"] == "en" and job["language"] == "en"
    assert job["script_version"] == 3
    assert job["lip_sync"] is False
    assert job["version"] == 1
    assert job["voice_map"] == {"ollie": voice["id"]}
    assert job["voice_consent"][voice["id"]] == {"valid": True, "reasons": []}
    results = job["results"]
    assert [r["status"] for r in results] == [
        "ok",
        "ok_stretch",
        "ok_llm_shortened",
        "needs_human",
    ]
    assert [r["text"] for r in results] == TEXTS
    assert results[0]["used_stretch"] is False and results[0]["used_llm"] is False
    assert results[0]["requires_human"] is False
    assert results[0]["final_duration_sec"] == 2.5
    assert results[0]["window_sec"] == 3.0625
    # ±8% stretch path
    assert results[1]["used_stretch"] is True
    assert results[1]["used_llm"] is False
    assert results[1]["used_stretch_ratio"] >= 0.92 - 1e-9
    assert results[1]["stretch_speed_factor"] <= 1 / 0.92 + 1e-9
    assert results[1]["final_duration_sec"] <= results[1]["window_sec"] + 1e-9
    # LLM shorten path (needs re-synthesis)
    assert results[2]["used_llm"] is True and results[2]["requires_resynthesis"] is True
    assert results[2]["final_text"] == "Short line."
    assert results[2]["final_duration_sec"] <= results[2]["window_sec"] + 1e-9
    assert results[2]["requires_human"] is False
    assert results[2]["never_exceeds_clip"] is True
    # human fallback path
    assert results[3]["requires_human"] is True
    assert results[3]["used_stretch"] is True
    assert results[3]["never_exceeds_clip"] is False
    assert results[3]["overflow_sec"] > 0
    assert "human" in results[3]["notes"].lower()
    assert len(calls) == 2
    assert calls[1][0] == TEXTS[3]

    # accepted lines never exceed the 12.25s hard limit
    for item in results:
        assert item["hard_limit_sec"] == 12.25
        if not item["requires_human"]:
            assert item["never_exceeds_clip"] is True
            assert item["final_duration_sec"] <= 12.25 + 1e-9
    assert job["metrics"]["line_count"] == 4
    assert job["metrics"]["status_counts"] == {
        "ok": 1,
        "ok_stretch": 1,
        "ok_llm_shortened": 1,
        "needs_human": 1,
    }
    assert job["metrics"]["needs_human_count"] == 1
    assert job["metrics"]["all_within_clip"] is False
    assert job["metrics"]["hard_limit_sec"] == 12.25
    assert job["metrics"]["fps"] == 24 and job["metrics"]["frame_count"] == 294

    # placeholder sidecar + stems metadata (no real audio)
    output = job["output"]
    assert output["type"] == "dubbing"
    assert output["license_status"] == "unverified"
    assert output["deliverable"] is False
    assert output["delivery_reasons"] == ["license_unverified"]
    assert output["voice_ids"] == [voice["id"]]
    sidecar = Path(output["path"])
    assert sidecar.is_file() and sidecar.is_relative_to(ctx.tmp_path / "projects")
    payload = json.loads(sidecar.read_text(encoding="utf8"))
    assert payload["placeholder"] is True
    assert payload["job_id"] == job["id"]
    assert [line["status"] for line in payload["lines"]] == [r["status"] for r in results]
    stems = job["stems"]
    assert len(stems) == 5
    assert [s["name"] for s in stems[:4]] == ["line_00", "line_01", "line_02", "line_03"]
    assert all(s["status"] == "planned" for s in stems)
    assert stems[-1]["name"] == "dialogue"
    assert all(not Path(s["path"]).exists() for s in stems)

    # events: queued -> started -> synthesized x4 -> done
    types = event_types(ctx)
    dubbing_types = [
        t for t in types if t.startswith("dubbing.") or t == "voice.synthesized"
    ]
    assert dubbing_types[0] == "dubbing.queued"
    assert dubbing_types[1] == "dubbing.started"
    assert dubbing_types.count("voice.synthesized") == 4
    assert dubbing_types[-1] == "dubbing.done"
    done = events_of(ctx, "dubbing.done")[0]
    assert done["target"] == job["id"]
    assert done["payload"]["status"] == "needs_human"
    assert done["payload"]["output_asset_id"] == job["output_asset_id"]
    assert done["payload"]["license_status"] == "unverified"
    with ctx.app.state.db.connect() as db:
        calls_rows = db.execute(
            "SELECT * FROM provider_call WHERE task='tts.synthesize' ORDER BY rowid"
        ).fetchall()
    assert len(calls_rows) == 4
    assert calls_rows[0]["provider"] == "fake-qwen3-tts"
    assert calls_rows[0]["episode_id"] == "ep1"

    fetched = ctx.client.get(
        BASE + f"/dubbing/jobs/{job['id']}", headers=auth(ctx, "reader")
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == job["id"]
    assert fetched.json()["results"] == job["results"]


def test_dubbing_never_exceeds_12_25_and_window_clamp(ctx):
    # a series whose frame_count is 588 (24.5s) still clamps each line to 12.25s
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO series(id,name,frame_count,fps) VALUES('s3','Long',588,24)"
        )
        db.execute("INSERT INTO episode(id,series_id) VALUES('ep3','s3')")
    voice = create_voice(ctx)
    set_adapters(ctx, AudioAdapters(tts=FakeTTSProvider(durations=[12.0])))
    body = {
        "episode_id": "ep3",
        "script_version": 1,
        "target_language": "en",
        "voice_map": {"ollie": voice["id"]},
        "lines": [
            {
                "start_frame": 0,
                "end_frame": 588,
                "text": "A very long beat.",
                "speaker": "ollie",
            }
        ],
    }
    response = ctx.client.post(BASE + "/dubbing/jobs", json=body, headers=auth(ctx, "producer"))
    assert response.status_code == 201, response.text
    job = response.json()
    item = job["results"][0]
    assert item["window_sec"] == 24.5
    assert item["hard_limit_sec"] == 12.25
    assert item["status"] == "ok"
    assert item["final_duration_sec"] == 12.0
    assert item["never_exceeds_clip"] is True
    assert job["status"] == "succeeded"
    assert job["metrics"]["all_within_clip"] is True

    # a line beyond frame_count is rejected as invalid_lines
    too_long = dict(body)
    too_long["lines"] = [
        {
            "start_frame": 0,
            "end_frame": 600,
            "text": "Over the edge.",
            "speaker": "ollie",
        }
    ]
    rejected = ctx.client.post(BASE + "/dubbing/jobs", json=too_long, headers=auth(ctx, "producer"))
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "invalid_lines"


def test_dubbing_consent_and_voice_map_gates(ctx):
    draft = create_voice(ctx, consent_hash=None, consent_scope=[], expires_at=None)
    expired = create_voice(ctx, expires_at=PAST)
    clone_only = create_voice(ctx, consent_scope=["clone"])
    good = create_voice(ctx)

    missing = ctx.client.post(
        BASE + "/dubbing/jobs", json=_body(draft["id"]), headers=auth(ctx, "producer")
    )
    assert missing.status_code == 422 and missing.json()["code"] == "voice_consent_missing"
    was_expired = ctx.client.post(
        BASE + "/dubbing/jobs", json=_body(expired["id"]), headers=auth(ctx, "producer")
    )
    assert was_expired.status_code == 409
    assert was_expired.json()["code"] == "voice_consent_expired"
    denied = ctx.client.post(
        BASE + "/dubbing/jobs", json=_body(clone_only["id"]), headers=auth(ctx, "producer")
    )
    assert denied.status_code == 422
    assert denied.json()["code"] == "voice_consent_scope_denied"

    unknown = ctx.client.post(
        BASE + "/dubbing/jobs", json=_body("voice_missing"), headers=auth(ctx, "producer")
    )
    assert unknown.status_code == 422 and unknown.json()["code"] == "unknown_voice"

    unmapped = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(
            good["id"],
            lines=[
                {
                    "start_frame": 0,
                    "end_frame": 147,
                    "text": "Hi",
                    "speaker": "pinch",
                }
            ],
        ),
        headers=auth(ctx, "producer"),
    )
    assert unmapped.status_code == 422 and unmapped.json()["code"] == "unmapped_speaker"

    # single voice mapping can act as default speaker
    defaulted = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(
            good["id"],
            lines=[{"start_frame": 0, "end_frame": 147, "text": "Hello there."}],
        ),
        headers=auth(ctx, "producer"),
    )
    assert defaulted.status_code == 201, defaulted.text
    assert defaulted.json()["results"][0]["speaker"] == "ollie"

    # consent failures do not create a dubbing job or events
    with ctx.app.state.db.connect() as db:
        job_count = db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0]
    assert job_count == 1
    assert "dubbing.failed" not in event_types(ctx)

    # invalid line windows / overlapping lines / empty episode
    bad_lines = [
        ({"start_frame": 100, "end_frame": 100, "text": "x"}, 422, "invalid_input"),
        (
            {"start_frame": 0, "end_frame": 147, "text": "a"},
            422,
            "input_validation",
        ),
    ]
    first = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(good["id"], lines=[bad_lines[0][0] | {"speaker": "ollie"}]),
        headers=auth(ctx, "producer"),
    )
    assert first.status_code == 422
    overlapping = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(
            good["id"],
            lines=[
                {"start_frame": 0, "end_frame": 147, "text": "One.", "speaker": "ollie"},
                {"start_frame": 100, "end_frame": 200, "text": "Two.", "speaker": "ollie"},
            ],
        ),
        headers=auth(ctx, "producer"),
    )
    assert overlapping.status_code == 422
    assert overlapping.json()["code"] == "invalid_lines"

    with ctx.app.state.db.write() as db:
        db.execute("INSERT INTO episode(id,series_id) VALUES('ep_empty','s1')")
    empty = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep_empty",
            "script_version": 1,
            "target_language": "en",
            "voice_map": {"ollie": good["id"]},
            "lines": [],
        },
        headers=auth(ctx, "producer"),
    )
    assert empty.status_code == 422 and empty.json()["code"] == "no_lines"

    # auth / episode scoping
    assert ctx.client.post(BASE + "/dubbing/jobs", json=_body(good["id"])).status_code == 401
    assert ctx.client.post(
        BASE + "/dubbing/jobs", json=_body(good["id"]), headers=auth(ctx, "reader")
    ).status_code == 403
    add_token(ctx, "s2_producer", ["produce", "read"], series=["s2"])
    assert ctx.client.post(
        BASE + "/dubbing/jobs", json=_body(good["id"]), headers=auth(ctx, "s2_producer")
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(good["id"]) | {"episode_id": "missing"},
        headers=auth(ctx, "producer"),
    ).status_code == 404
    assert ctx.client.get(
        BASE + "/dubbing/jobs/missing", headers=auth(ctx, "reader")
    ).status_code == 404
    assert ctx.client.get(BASE + "/dubbing/jobs/missing").status_code == 401


def test_dubbing_idempotency_and_failure_event(ctx):
    voice = create_voice(ctx)
    body = _body(voice["id"], lines=[{"start_frame": 0, "end_frame": 147, "text": "Hi.", "speaker": "ollie"}])
    first = ctx.client.post(
        BASE + "/dubbing/jobs", json=body, headers=headers(ctx, "producer", "dub-key")
    )
    assert first.status_code == 201
    replay = ctx.client.post(
        BASE + "/dubbing/jobs", json=body, headers=headers(ctx, "producer", "dub-key")
    )
    assert replay.status_code == 201 and replay.json() == first.json()
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0] == 1
    assert len(events_of(ctx, "dubbing.queued")) == 1
    conflict = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=body | {"script_version": 9},
        headers=headers(ctx, "producer", "dub-key"),
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"

    set_adapters(ctx, AudioAdapters(tts=FakeTTSProvider(error=ProviderError("tts down"))))
    failed_response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=body | {"script_version": 4},
        headers=auth(ctx, "producer"),
    )
    assert failed_response.status_code == 201
    failed = failed_response.json()
    assert failed["status"] == "failed"
    assert failed["output_asset_id"] is None and failed["output"] is None
    assert "tts down" in failed["error"]
    types = event_types(ctx)
    assert types.count("dubbing.failed") == 1
    assert "dubbing.done" in types
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT status, error FROM dubbing_job WHERE id=?", (failed["id"],)
        ).fetchone()
        assert row["status"] == "failed" and "tts down" in row["error"]
        assets = db.execute(
            "SELECT COUNT(*) FROM audio_asset WHERE type='dubbing'"
        ).fetchone()[0]
        assert assets == 1  # only the first successful job


def test_dubbing_cancel_and_optimistic_lock(ctx):
    voice = create_voice(ctx)
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO dubbing_job(id,episode_id,series_id,script_version,language,"
            "voice_map_json,status,output_id,lip_sync,version,created_at,updated_at) "
            "VALUES('dub_queued','ep1','s1',1,'en',?,'queued',NULL,0,1,'2026-01-01','2026-01-01')",
            (json.dumps({"ollie": voice["id"]}),),
        )
    assert ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel", headers=auth(ctx, "reader")
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/dubbing/jobs/missing/cancel", headers=auth(ctx, "producer")
    ).status_code == 404
    stale = ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel",
        json={"expected_version": 2},
        headers=auth(ctx, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 1
    cancelled = ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel",
        json={"expected_version": 1, "reason": "user cancelled"},
        headers=headers(ctx, "producer", "cancel-1"),
    )
    assert cancelled.status_code == 200, cancelled.text
    data = cancelled.json()
    assert data["status"] == "cancelled" and data["version"] == 2
    assert "dubbing.cancelled" in event_types(ctx)
    replay = ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel",
        json={"expected_version": 1, "reason": "user cancelled"},
        headers=headers(ctx, "producer", "cancel-1"),
    )
    assert replay.status_code == 200 and replay.json() == data
    again = ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel", headers=auth(ctx, "producer")
    )
    assert again.status_code == 200 and again.json()["status"] == "cancelled"

    # finished jobs cannot be cancelled
    job = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(
            voice["id"],
            lines=[{"start_frame": 0, "end_frame": 147, "text": "Hi.", "speaker": "ollie"}],
        ),
        headers=auth(ctx, "producer"),
    ).json()
    assert job["status"] == "succeeded"
    finished = ctx.client.post(
        BASE + f"/dubbing/jobs/{job['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert finished.status_code == 409 and finished.json()["code"] == "invalid_state"
    add_token(ctx, "s2_producer", ["produce", "read"], series=["s2"])
    assert ctx.client.post(
        BASE + "/dubbing/jobs/dub_queued/cancel", headers=auth(ctx, "s2_producer")
    ).status_code == 403


def test_episode_dub_wrapper_storyboard_derivation_and_lipsync_stub(ctx):
    voice = create_voice(ctx)
    body = {
        "script_version": 2,
        "target_language": "en",
        "voice_map": {"ollie": voice["id"]},
        "lip_sync": True,
    }
    response = ctx.client.post(
        BASE + "/episodes/ep1/dub",
        json=body,
        headers=headers(ctx, "producer", "ep-dub-1"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["episode_id"] == "ep1"
    assert job["script_version"] == 2
    assert job["lip_sync"] is True
    assert job["status"] == "succeeded"
    assert [line["text"] for line in job["lines"]] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert [line["speaker"] for line in job["lines"]] == ["ollie", "ollie"]
    assert all(item["status"] == "ok" for item in job["results"])
    # lip_sync was requested but not performed in this P0 job
    assert job["output"]["metadata"]["lip_sync"] is True
    assert "lipsync.done" not in event_types(ctx)
    replay = ctx.client.post(
        BASE + "/episodes/ep1/dub",
        json=body,
        headers=headers(ctx, "producer", "ep-dub-1"),
    )
    assert replay.status_code == 201 and replay.json()["id"] == job["id"]

    stub = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"job_id": job["id"], "episode_id": "ep1"},
        headers=auth(ctx, "producer"),
    )
    assert stub.status_code == 501
    payload = stub.json()
    assert payload["code"] == "lipsync_planned"
    assert payload["details"]["planned"] is True
    assert payload["details"]["milestone"] == "P1"
    assert ctx.client.post(
        BASE + "/audio/lipsync", json={}, headers=auth(ctx, "reader")
    ).status_code == 403
    assert ctx.client.post(BASE + "/audio/lipsync", json={}).status_code == 401
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dubbing_job").fetchone()[0] == 1
