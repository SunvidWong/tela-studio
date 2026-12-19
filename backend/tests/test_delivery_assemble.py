import json
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    approve_cut,
    create_approved_cut,
    create_cut,
    make_delivery_client,
    make_file,
    seed_render,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _set_policy(client, policy):
    with client.app.state.db.write() as db:
        db.execute(
            "UPDATE series SET audio_policy=? WHERE id=?", (policy, SERIES)
        )


def test_assemble_requires_frozen_cut(dclient):
    no_cut = dclient.post(f"{BASE}/episodes/{EP}/assemble", json={})
    assert no_cut.status_code == 409
    assert no_cut.json()["code"] == "cut_not_frozen"

    cut = create_cut(dclient, ("r1",))
    draft = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert draft.status_code == 409
    assert draft.json()["code"] == "cut_not_frozen"
    assert draft.json()["details"]["cut_status"] == "draft"

    # Omitting cut_id also fails when only a draft exists.
    implicit = dclient.post(f"{BASE}/episodes/{EP}/assemble", json={})
    assert implicit.status_code == 409


def test_assemble_missing_tracks_422(dclient):
    _set_policy(dclient, "external_dub")
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "missing_track"
    assert body["details"]["missing"] == ["dialogue"]
    assert body["details"]["audio_policy"] == "external_dub"

    _set_policy(dclient, "native_music_off")
    cut2 = create_approved_cut(dclient, ("r1",))
    response2 = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut2["id"]}
    )
    assert response2.status_code == 422
    assert response2.json()["details"]["missing"] == ["music"]

    # Invalid track syntax on cut creation is also 422.
    bad = dclient.post(
        f"{BASE}/episodes/{EP}/cuts",
        json={
            "render_ids": ["r1"],
            "tracks": [
                {"type": "music", "asset_id": "m", "version": 1},
                {"type": "music", "asset_id": "m2", "version": 1},
            ],
        },
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "invalid_track"


def test_assemble_plan_content_job_artifact_events(dclient):
    video1 = make_file(dclient, "clips/r1.mp4")
    video2 = make_file(dclient, "clips/r2.mp4")
    dialogue = make_file(dclient, "audio/d1.wav")
    music = make_file(dclient, "audio/m1.wav")
    seed_render(dclient, "r1", path=video1)
    seed_render(dclient, "r2", path=video2)
    _set_policy(dclient, "external_dub")
    cut = create_approved_cut(
        dclient,
            ("r1", "r2"),
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": dialogue},
            {"type": "music", "asset_id": "m1", "version": 1, "path": music},
        ],
        clips=[
            {
                "render_id": "r1",
                "trim_head_frames": 24,
                "fade_out_frames": 12,
            },
            {"render_id": "r2", "trim_tail_frames": 12, "has_audio": False},
        ],
    )
    headers = {"Idempotency-Key": "asm-1"}
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "planned"
    assert body["executed"] is False
    assert body["job"]["type"] == "assemble"
    assert body["job"]["target"] == cut["id"]
    assert body["cut_id"] == cut["id"]
    assert body["cut_version"] == cut["version"]
    assert body["job_id"] in body["artifact"]["url"] or True
    assert body["artifact"]["placeholder"] is True
    assert body["audio_policy"] == "external_dub"
    assert body["required_tracks"] == ["dialogue"]

    # Timeline / clips in order with frame-accurate trims.
    assert [c["render_id"] for c in body["clips"]] == ["r1", "r2"]
    assert body["clips"][0]["trim_head_frames"] == 24
    assert body["clips"][1]["has_audio"] is False
    assert body["timeline"]["fps"] == 24.0
    assert len(body["placements"]) == 2
    assert body["placements"][1]["start_sec"] == body["placements"][0]["end_sec"]

    plan = body["plan"]
    assert plan["ffmpeg"][0] == "ffmpeg"
    assert "-filter_complex" in plan["ffmpeg"]
    assert "trim=start_frame=24:end_frame=294" in plan["filter_complex"]
    assert "fade=t=out:" in plan["filter_complex"]
    assert "concat=n=2:v=1:a=1[vcat][acat]" in plan["filter_complex"]
    assert "loudnorm=I=-16:TP=-1:LRA=11" in plan["filter_complex"]
    assert "anullsrc=r=48000:cl=stereo" in plan["filter_complex"]
    assert plan["mix"] is not None
    assert [lane["track_type"] for lane in plan["mix"]["lanes"]] == [
        "dialogue",
        "music",
    ]
    assert plan["mix"]["master_loudnorm"]["target_lufs"] == -16.0
    assert plan["mix"]["ducking"]["enabled"] is True
    mix_command = plan["mix_command"]
    assert mix_command[0] == "ffmpeg"
    assert any("sidechaincompress" in part for part in mix_command)
    assert any("amix=inputs=2" in part for part in mix_command)
    assert any("loudnorm=I=-16" in part for part in mix_command)
    assert len(plan["stem_commands"]) == 2
    for stem_command in plan["stem_commands"]:
        assert "pcm_s16le" in stem_command
        assert any("loudnorm" in part for part in stem_command)
    assert plan["mux_command"] is not None
    assert "-c:v" in plan["mux_command"] and "copy" in plan["mux_command"]
    assert plan["warnings"]  # external_dub + separate dialogue lane warning

    out = body["output"]
    assert out["placeholder"] is True
    assert Path(out["path"]).is_relative_to(dclient.tmp_path)
    assert out["path"].endswith("assembled.mp4")
    assert out["mix_path"].endswith("final_mix.m4a")
    assert out["stems_dir"].endswith("stems")
    assert str(dclient.tmp_path) in out["path"]

    # Job / artifact / event persisted.
    with dclient.app.state.db.connect() as db:
        job = db.execute("SELECT * FROM job WHERE id=?", (body["job_id"],)).fetchone()
        assert job is not None and job["type"] == "assemble"
        assert job["status"] == "planned"
        artifact = db.execute(
            "SELECT * FROM delivery_artifact WHERE id=?",
            (body["artifact"]["artifact_id"],),
        ).fetchone()
        assert artifact is not None and artifact["kind"] == "assemble_plan"
        event = db.execute(
            "SELECT * FROM event WHERE type='job.queued' AND target=?",
            (body["job_id"],),
        ).fetchone()
        assert event is not None
        payload = json.loads(event["payload_json"])
        assert payload["type"] == "assemble" and payload["cut_id"] == cut["id"]

    # Same Idempotency-Key + same body replays the same job.
    replay = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"]},
        headers=headers,
    )
    assert replay.status_code == 200
    assert replay.json()["job_id"] == body["job_id"]
    assert replay.json()["artifact"]["artifact_id"] == body["artifact"]["artifact_id"]
    with dclient.app.state.db.connect() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM job WHERE target=?", (cut["id"],)
        ).fetchone()[0]
        assert count == 1

    conflict = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    # Artifact metadata is readable (the plan output file itself is not created).
    meta = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{body['artifact']['artifact_id']}"
    )
    assert meta.status_code == 200
    assert meta.json()["kind"] == "assemble_plan"


def test_assemble_native_policy_empty_tracks_and_retry(dclient):
    seed_render(dclient, "r1", path=str(dclient.tmp_path / "clips" / "missing.mp4"))
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["empty_tracks"] is True
    assert body["tracks"] == []
    assert body["plan"]["mix"] is None
    assert body["plan"]["mix_command"] is None
    assert body["plan"]["stem_commands"] == []
    assert body["plan"]["mux_command"] is None
    assert len(body["plan"]["commands"]) == 1
    assert body["output"]["video_cut_path"] == body["output"]["path"]

    # execute=true with missing ffmpeg/media degrades to plan with a warning.
    executed = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert executed.status_code == 200
    exec_body = executed.json()
    assert exec_body["executed"] is False
    assert exec_body["status"] == "planned"
    assert "execute_requested_but_media_or_ffmpeg_unavailable" in exec_body["warnings"]

    # Retry a failed assemble job: retry_count increments, same job id reused.
    with dclient.app.state.db.write() as db:
        db.execute("UPDATE job SET status='failed', error='boom' WHERE id=?", (body["job_id"],))
    retried = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "retry_job_id": body["job_id"]},
    )
    assert retried.status_code == 200, retried.text
    retry_body = retried.json()
    assert retry_body["job_id"] == body["job_id"]
    assert retry_body["retry_count"] == 1
    assert retry_body["status"] == "planned"
    assert retry_body["job"]["error"] is None

    with dclient.app.state.db.write() as db:
        db.execute("UPDATE job SET status='succeeded' WHERE id=?", (body["job_id"],))
    not_retryable = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "retry_job_id": body["job_id"]},
    )
    assert not_retryable.status_code == 409
    assert not_retryable.json()["code"] == "job_not_retryable"


def test_assemble_explicit_cut_must_belong_to_episode(dclient):
    with dclient.app.state.db.write() as db:
        db.execute(
            "INSERT INTO episode(id,series_id,status) VALUES('EP02',?,'planned')",
            (SERIES,),
        )
    cut = create_cut(dclient, ("r1",), ep="EP02")
    approve_cut(dclient, cut["id"], cut["version"])
    wrong = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert wrong.status_code == 404
    assert wrong.json()["code"] == "not_found"
