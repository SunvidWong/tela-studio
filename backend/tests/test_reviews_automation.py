"""Tests for automatic Q0/Q1/Q1a/Q2 creation and audit completeness."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_generation_support import env  # noqa: F401 (fixture)

from app.audio.qa import AudioMeasurements
from app.core.auth import provision
from app.reviews import automation, migrations, repository
from app.reviews.models import (
    VlmCheckResult,
    VlmReviewResult,
)
from app.reviews.q1 import VideoMeasurements

BASE = "/api/v1"

GOOD_PROMPT = (
    "integrated_multimodal_description:\n"
    "3dsrx, Ollie hops across the sunny beach and spots a shell.\n"
    "overall_soundscape: gentle ocean waves and seagulls.\n"
    "non_diegetic_music: playful ukulele melody.\n"
    "timeline: beats 0-4s, 4-8s, 8-12.25s."
)


class FakeVideoProbe:
    def __init__(self, measurements):
        self.measurements = measurements
        self.paths = []

    def probe(self, path):
        self.paths.append(path)
        return self.measurements

    @property
    def calls(self):
        return len(self.paths)


class FakeAudioProbe:
    def __init__(self, measurements):
        self.measurements = measurements
        self.paths = []

    def probe(self, path):
        self.paths.append(path)
        return self.measurements


class FakeShadowRunner:
    def __init__(self, checks=None, **overrides):
        values = {
            "provider": "ollama",
            "model": "qwen3-vl:8b",
            "request_id": "vlm-auto-1",
            "model_snapshot": "qwen3-vl:8b@snap",
            "checks": checks
            or [
                VlmCheckResult(
                    name="character_count",
                    verdict="pass",
                    evidence={"frames": [0, 1]},
                    confidence=0.9,
                ),
                VlmCheckResult(
                    name="action_happened",
                    verdict="pass",
                    reason="Ollie hops",
                    evidence={"api_key": "sk-shadow-secret-abcdef"},
                    confidence=0.8,
                ),
            ],
            "summary": "shadow says ok",
            "confidence": 0.85,
        }
        values.update(overrides)
        self.result = VlmReviewResult(**values)
        self.calls = []

    def review(self, render_id, request):
        self.calls.append((render_id, request))
        return self.result


def good_video(path="clip.mp4", **overrides):
    values = {
        "path": path,
        "decodable": True,
        "width": 1376,
        "height": 768,
        "frame_count": 294,
        "duration_sec": 12.25,
        "fps": 24.0,
        "has_audio_stream": True,
        "black_frames": 0,
        "frozen_frames": 0,
        "errors": (),
    }
    values.update(overrides)
    return VideoMeasurements(**values)


def good_audio(path="clip.mp4", **overrides):
    values = {
        "path": path,
        "duration_sec": 12.2,
        "integrated_lufs": -16.0,
        "true_peak_db": -1.5,
        "max_volume_db": -2.0,
        "mean_volume_db": -20.0,
        "silence_segments": (),
        "silence_available": True,
        "clipping_samples": 0,
        "has_audio_stream": True,
        "sample_rate": 48000,
        "channels": 2,
    }
    values.update(overrides)
    return AudioMeasurements(**values)


def _submit_render(env, prompt="auto review fox", seed=31):
    response = env.post(
        "writer",
        "/shots/s/render",
        json={"type": "video", "prompt": prompt, "seed": seed},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _reviews_for(env, render_id):
    return env.db_rows(
        "SELECT * FROM review WHERE subject_type='render' AND subject_id=? ORDER BY rowid",
        (render_id,),
    )


def _ensure_client(client):
    migrations.ensure_schema(client.app.state.db)


def _login(client, agent="reviewer", scopes=("read", "review"), series=("a",)):
    holder = {}
    with client.app.state.db.write() as db:
        provision(
            db,
            agent,
            list(scopes),
            lambda token: holder.setdefault("token", token),
            None if series is None else list(series),
        )
    client.headers["Authorization"] = "Bearer " + holder["token"]
    return holder["token"]


def _seed_prompt_row(
    client,
    prompt_id="p",
    *,
    overrides=None,
    validation=None,
):
    _ensure_client(client)
    values = {
        "shot_id": "s",
        "type": "video",
        "status": "submitted",
        "prompt": GOOD_PROMPT,
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": f"nonce-{prompt_id}",
        "signature": f"sig-{prompt_id}",
        "author_agent": "writer-bot",
        "model": "qwen3-vl:8b",
        "provider": "ollama",
        "request_id": "req-1",
        "expected_version": 1,
        "validation_json": json.dumps(validation) if validation is not None else None,
    }
    values.update(overrides or {})
    with client.app.state.db.write() as db:
        exists = db.execute(
            "SELECT 1 FROM prompt_task WHERE id=?", (prompt_id,)
        ).fetchone()
        if exists:
            assignments = ", ".join(f"{key}=?" for key in values)
            db.execute(
                f"UPDATE prompt_task SET {assignments} WHERE id=?",
                (*values.values(), prompt_id),
            )
        else:
            columns = ", ".join(["id", *values.keys()])
            placeholders = ", ".join("?" for _ in range(len(values) + 1))
            db.execute(
                f"INSERT INTO prompt_task({columns}) VALUES({placeholders})",
                (prompt_id, *values.values()),
            )
    return prompt_id


def _seed_render(client, render_id="r1", *, path="clip.mp4", version=1):
    _ensure_client(client)
    with client.app.state.db.write() as db:
        exists = db.execute("SELECT 1 FROM render WHERE id=?", (render_id,)).fetchone()
        if exists:
            db.execute(
                "UPDATE render SET shot_id='s', prompt_id='p', version=?, path=?, status='done' WHERE id=?",
                (version, path, render_id),
            )
        else:
            db.execute(
                """INSERT INTO render(id,shot_id,prompt_id,version,path,status)
                   VALUES(?,?,?,?,?,?)""",
                (render_id, "s", "p", version, path, "done"),
            )
    return render_id


# ---------------------------------------------------------------------------
# Generation completion hook
# ---------------------------------------------------------------------------


def test_render_success_auto_creates_q1_q1a_q2_and_is_idempotent(env):
    env.app.state.reviews_video_probe = FakeVideoProbe(good_video())
    env.app.state.reviews_audio_probe = FakeAudioProbe(good_audio())
    env.fast_scheduler()
    submitted = _submit_render(env)
    render_id = submitted["render_id"]
    job_id = submitted["job_id"]
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert env.render_sidecar(render_id)["status"] == "succeeded"
    assert env.get("reader", f"/jobs/{job_id}").json()["status"] == "succeeded"

    rows = _reviews_for(env, render_id)
    by_gate = {row["gate"]: row for row in rows}
    assert set(by_gate) == {"Q1", "Q1a", "Q2"}
    assert len(rows) == 3
    assert by_gate["Q1"]["status"] == "decided"
    assert by_gate["Q1"]["mode"] == "auto"
    assert by_gate["Q1"]["verdict"] == "pass"
    assert by_gate["Q1"]["reviewer"] == "auto:q1"
    q1_evidence = json.loads(by_gate["Q1"]["evidence_json"])
    assert q1_evidence["automation"] == "render_succeeded"
    assert {c["name"] for c in q1_evidence["checks"]} >= {"resolution", "frame_count", "decodable"}
    assert by_gate["Q1a"]["status"] == "decided"
    assert by_gate["Q1a"]["mode"] == "auto"
    assert by_gate["Q1a"]["verdict"] == "pass"
    assert by_gate["Q1a"]["reviewer"] == "auto:q1a"
    q1a_evidence = json.loads(by_gate["Q1a"]["evidence_json"])
    assert q1a_evidence["technical_only"] is True
    assert q1a_evidence["listening_pronunciation_auto_reject"] is False
    assert by_gate["Q2"]["status"] == "pending"
    assert by_gate["Q2"]["mode"] == "manual"
    assert by_gate["Q2"]["verdict"] is None
    q2_evidence = json.loads(by_gate["Q2"]["evidence_json"])
    assert q2_evidence["source"] == "automation"
    assert q2_evidence["vlm_shadow"]["status"] == "not_run"

    # Q1/Q1a probes were injected and used the render output path.
    assert env.app.state.reviews_video_probe.calls == 1
    assert env.app.state.reviews_audio_probe.paths
    # Events: one review.needed for Q2, two auto review.recorded.
    kinds = [
        row["type"]
        for row in env.db_rows(
            "SELECT type FROM event WHERE type LIKE 'review.%' ORDER BY cursor"
        )
    ]
    assert kinds.count("review.needed") == 1
    assert kinds.count("review.recorded") == 2

    # Re-running automation for the same render version reuses every row.
    again = automation.create_render_reviews(
        env.app.state.db,
        render_id,
        video_probe=FakeVideoProbe(good_video()),
        audio_probe=FakeAudioProbe(good_audio()),
        data_root=env.tmp_path,
    )
    assert again["q1"]["status"] == "existing" and again["q1"]["created"] is False
    assert again["q1a"]["status"] == "existing" and again["q1a"]["created"] is False
    assert again["q2"]["status"] == "pending" and again["q2"]["created"] is False
    assert len(_reviews_for(env, render_id)) == 3


def test_render_auto_q1_q1a_failures_are_nonblocking(env):
    env.app.state.reviews_video_probe = FakeVideoProbe(
        good_video(width=640, height=480, black_frames=2, frozen_frames=1)
    )
    env.app.state.reviews_audio_probe = FakeAudioProbe(
        good_audio(integrated_lufs=-30.0, true_peak_db=1.5, clipping_samples=5)
    )
    env.fast_scheduler()
    submitted = _submit_render(env, prompt="nonblocking fox")
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    rows = {row["gate"]: row for row in _reviews_for(env, submitted["render_id"])}
    assert rows["Q1"]["verdict"] == "fail" and rows["Q1"]["status"] == "decided"
    assert rows["Q1a"]["verdict"] == "fail" and rows["Q1a"]["status"] == "decided"
    assert rows["Q2"]["status"] == "pending"
    evidence = json.loads(rows["Q1"]["evidence_json"])
    assert evidence["blocked"] is False


def test_render_automation_hook_failure_never_fails_job(env, monkeypatch):
    env.fast_scheduler()
    submitted = _submit_render(env, prompt="hook failure fox")
    render_id = submitted["render_id"]

    def explode(*args, **kwargs):
        raise RuntimeError("automation exploded")

    monkeypatch.setattr(automation, "create_render_reviews", explode)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    job = env.get("reader", f"/jobs/{submitted['job_id']}").json()
    assert job["status"] == "succeeded"
    assert env.render_sidecar(render_id)["status"] == "succeeded"
    assert _reviews_for(env, render_id) == []
    failed_events = env.db_rows(
        "SELECT * FROM event WHERE type='review.automation_failed'"
    )
    assert len(failed_events) == 1
    assert render_id in failed_events[0]["payload_json"]


def test_render_automation_switch_can_disable_and_lazy_shadow_not_run(env):
    env.fast_scheduler()
    env.app.state.reviews_automation_enabled = False
    submitted = _submit_render(env, prompt="disabled fox")
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert _reviews_for(env, submitted["render_id"]) == []

    # Re-enable; opt into auto VLM shadow while the default lazy runner has no
    # provider/model configured -> pending Q2 only, marked shadow not run.
    env.app.state.reviews_automation_enabled = True
    env.app.state.reviews_auto_vlm_shadow = True
    env.app.state.reviews_video_probe = FakeVideoProbe(good_video())
    env.app.state.reviews_audio_probe = FakeAudioProbe(good_audio())
    second = _submit_render(env, prompt="lazy shadow fox")
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    rows = {row["gate"]: row for row in _reviews_for(env, second["render_id"])}
    assert rows["Q2"]["status"] == "pending"
    evidence = json.loads(rows["Q2"]["evidence_json"])
    assert evidence["vlm_shadow"]["status"] == "not_run"
    with env.app.state.db.connect() as db:
        shadow_count = db.execute(
            "SELECT COUNT(*) FROM review WHERE subject_id=? AND mode='vlm_shadow'",
            (second["render_id"],),
        ).fetchone()[0]
    assert shadow_count == 0


def test_render_auto_vlm_shadow_attaches_evidence_without_changing_q2(env):
    env.app.state.reviews_video_probe = FakeVideoProbe(good_video())
    env.app.state.reviews_audio_probe = FakeAudioProbe(good_audio())
    runner = FakeShadowRunner()
    env.app.state.vlm_runner = runner
    env.fast_scheduler()
    submitted = _submit_render(env, prompt="shadow fox")
    render_id = submitted["render_id"]
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert len(runner.calls) == 1
    all_rows = _reviews_for(env, render_id)
    rows = {
        row["gate"]: row for row in all_rows if row["mode"] != "vlm_shadow"
    }
    q2 = rows["Q2"]
    assert q2["status"] == "pending" and q2["verdict"] is None
    q2_evidence = json.loads(q2["evidence_json"])
    shadow_info = q2_evidence["vlm_shadow"]
    assert shadow_info["status"] == "recorded"
    assert shadow_info["suggested_verdict"] == "pass"
    assert shadow_info["provider"] == "ollama"
    assert shadow_info["model_snapshot"] == "qwen3-vl:8b@snap"
    shadow_rows = [row for row in all_rows if row["mode"] == "vlm_shadow"]
    assert len(shadow_rows) == 1
    shadow = shadow_rows[0]
    assert shadow["id"] == shadow_info["review_id"]
    assert shadow["status"] == "shadow"
    assert shadow["authoritative"] == 0
    assert shadow["verdict"] == "pass"
    shadow_evidence = json.loads(shadow["evidence_json"])
    assert shadow_evidence["provider"] == "ollama"
    assert shadow_evidence["model"] == "qwen3-vl:8b"
    assert shadow_evidence["model_snapshot"] == "qwen3-vl:8b@snap"
    assert shadow_evidence["request_id"] == "vlm-auto-1"
    # The pending Q2 row stays in the manual queue (shadow is never authoritative).
    queue = env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json()
    assert [item["id"] for item in queue] == [q2["id"]]


def test_retake_new_version_creates_new_rows_and_supersedes_old_pending(env):
    env.app.state.reviews_video_probe = FakeVideoProbe(good_video())
    env.app.state.reviews_audio_probe = FakeAudioProbe(good_audio())
    env.fast_scheduler()
    first = _submit_render(env, prompt="retake fox", seed=1)
    assert env.run_job().state == "succeeded"
    old_rows = _reviews_for(env, first["render_id"])
    old_q2 = next(row for row in old_rows if row["gate"] == "Q2")
    old_q1 = next(row for row in old_rows if row["gate"] == "Q1")

    retake = env.post(
        "writer",
        "/shots/s/retake",
        json={"base_render_id": first["render_id"]},
    )
    assert retake.status_code == 202, retake.text
    retake_doc = retake.json()
    assert retake_doc["render_version"] == 2
    assert env.run_job().state == "succeeded"
    new_rows = _reviews_for(env, retake_doc["render_id"])
    new_by_gate = {row["gate"]: row for row in new_rows}
    assert set(new_by_gate) == {"Q1", "Q1a", "Q2"}
    assert all(row["expected_version"] == 2 for row in new_rows)
    assert new_by_gate["Q2"]["status"] == "pending"

    # Old rows preserved; old pending Q2 superseded.
    preserved = {row["id"]: row for row in _reviews_for(env, first["render_id"])}
    assert old_q1["id"] in preserved
    assert preserved[old_q1["id"]]["status"] == "decided"
    assert preserved[old_q2["id"]]["status"] == "superseded"
    queue = env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json()
    assert [item["id"] for item in queue] == [new_by_gate["Q2"]["id"]]


# ---------------------------------------------------------------------------
# Q0 alignment
# ---------------------------------------------------------------------------


def test_ensure_q0_review_sync_idempotent_pass_fail_skip_and_no_auto_pass(client):
    _ensure_client(client)
    _seed_prompt_row(
        client,
        "p",
        validation={"q0": {"verdict": "pass", "problems": []}, "problems": []},
    )
    first = automation.ensure_q0_review(client.app.state.db, "p")
    assert first["created"] is True and first["status"] == "decided"
    assert first["verdict"] == "pass" and first["blocked"] is False
    assert first["review_id"]
    again = automation.ensure_q0_review(client.app.state.db, "p")
    assert again["created"] is False and again["review_id"] == first["review_id"]
    with client.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM review WHERE subject_type='prompt' AND subject_id='p' AND gate='Q0'"
        ).fetchall()
        recorded_events = db.execute(
            "SELECT COUNT(*) FROM event WHERE type='review.recorded' AND target=?",
            (first["review_id"],),
        ).fetchone()[0]
    assert len(rows) == 1
    assert rows[0]["verdict"] == "pass" and rows[0]["reviewer"] == "auto:q0"
    assert recorded_events == 1

    # Structure problems in validation_json -> Q0 fail + blocked, never pass.
    _seed_prompt_row(
        client,
        "p_bad",
        validation={"structure": {"valid": False, "problems": ["timeline must end at 12.25s"]}},
    )
    bad = automation.ensure_q0_review(client.app.state.db, "p_bad")
    assert bad["created"] is True and bad["verdict"] == "fail"
    assert bad["blocked"] is True
    assert any("timeline" in problem for problem in bad["problems"])

    # Validation claims pass but provenance is invalid -> gate still fails.
    _seed_prompt_row(
        client,
        "p_badprov",
        overrides={"source": "manual"},
        validation={"q0": {"verdict": "pass", "problems": []}},
    )
    badprov = automation.ensure_q0_review(client.app.state.db, "p_badprov")
    assert badprov["verdict"] == "fail" and badprov["blocked"] is True

    # Legacy prompt without validation metadata is skipped (no row).
    _seed_prompt_row(client, "p_legacy", validation=None, overrides={"prompt": "legacy"})
    legacy = automation.ensure_q0_review(client.app.state.db, "p_legacy")
    assert legacy["skipped"] is True and legacy["created"] is False
    assert legacy["review_id"] is None
    with client.app.state.db.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM review WHERE subject_id='p_legacy'"
        ).fetchone()[0] == 0


def test_create_render_reviews_aligns_q0_and_uses_fake_probes(client, tmp_path):
    _ensure_client(client)
    _seed_prompt_row(
        client,
        "p",
        validation={"q0": {"verdict": "pass", "problems": []}, "problems": []},
    )
    _seed_render(client, "r1", path="clip.mp4")
    summary = automation.create_render_reviews(
        client.app.state.db,
        "r1",
        video_probe=FakeVideoProbe(good_video()),
        audio_probe=FakeAudioProbe(good_audio()),
        data_root=tmp_path,
    )
    assert summary["q0"]["created"] is True and summary["q0"]["verdict"] == "pass"
    assert summary["q1"]["status"] == "recorded"
    assert summary["q1a"]["status"] == "recorded"
    assert summary["q2"]["status"] == "pending"
    again = automation.create_render_reviews(
        client.app.state.db,
        "r1",
        video_probe=FakeVideoProbe(good_video()),
        audio_probe=FakeAudioProbe(good_audio()),
        data_root=tmp_path,
    )
    assert again["q0"]["created"] is False
    assert again["q1"]["created"] is False
    assert again["q2"]["created"] is False


# ---------------------------------------------------------------------------
# Real ffprobe/ffmpeg small file (skips gracefully when tools are missing)
# ---------------------------------------------------------------------------


def _make_small_video(path: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=320x240:d=1:r=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
        "-shortest",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        str(path),
    ]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=60)
    return proc.returncode == 0 and path.is_file()


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe not installed",
)
def test_real_ffmpeg_small_file_probe_extract_and_automation(client, tmp_path):
    video = tmp_path / "small.mp4"
    if not _make_small_video(video):
        pytest.skip("ffmpeg could not generate a small test clip")
    _ensure_client(client)
    _seed_render(client, "r_small", path=str(video))
    summary = automation.create_render_reviews(
        client.app.state.db,
        "r_small",
        data_root=tmp_path,
        ensure_q0=False,
    )
    assert summary["q1"]["status"] == "recorded"
    assert summary["q1a"]["status"] == "recorded"
    assert summary["q2"]["status"] == "pending"
    with client.app.state.db.connect() as db:
        q1_row = db.execute(
            "SELECT * FROM review WHERE subject_id='r_small' AND gate='Q1'"
        ).fetchone()
        q1_evidence = json.loads(q1_row["evidence_json"])
        measurements = q1_evidence["measurements"]
        assert measurements["decodable"] is True
        assert measurements["width"] == 320 and measurements["height"] == 240
        assert measurements["has_audio_stream"] is True
        assert measurements["duration_sec"] == pytest.approx(1.0, abs=0.15)
        assert q1_row["verdict"] == "fail"  # resolution/frame-count mismatch, non-blocking
        q1a_row = db.execute(
            "SELECT * FROM review WHERE subject_id='r_small' AND gate='Q1a'"
        ).fetchone()
        assert q1a_row["status"] == "decided"
        assert json.loads(q1a_row["evidence_json"])["technical_only"] is True

    from app.reviews.vlm_runner import FfmpegFrameExtractor

    extraction = FfmpegFrameExtractor(tmp_path).extract(str(video), count=3)
    if not extraction.ok:
        pytest.skip(f"ffmpeg frame extraction unavailable: {extraction.reason}")
    assert 1 <= len(extraction.frames) <= 3
    for frame in extraction.frames:
        assert Path(frame).is_file()
        assert Path(frame).is_relative_to(tmp_path)


# ---------------------------------------------------------------------------
# Audit report completeness
# ---------------------------------------------------------------------------


def _create_delivery_tables(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS delivery_artifact (
            id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, series_id TEXT,
            cut_id TEXT, cut_version INTEGER, kind TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1, path TEXT, sha256 TEXT,
            size_bytes INTEGER, metadata_json TEXT NOT NULL DEFAULT '{}',
            created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS delivery_receipt (
            id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, cut_id TEXT NOT NULL,
            cut_version INTEGER NOT NULL, version INTEGER NOT NULL,
            manifest_path TEXT, audit_report_path TEXT,
            response_json TEXT NOT NULL DEFAULT '{}', created_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )"""
    )


def test_audit_report_includes_auto_q1_q1a_q0_vlm_shadow_and_delivery(client, tmp_path):
    _ensure_client(client)
    _seed_prompt_row(
        client,
        "p",
        validation={"q0": {"verdict": "pass", "problems": []}, "problems": []},
    )
    _seed_render(client, "r1", path="clip.mp4")
    shadow_runner = FakeShadowRunner()
    summary = automation.create_render_reviews(
        client.app.state.db,
        "r1",
        video_probe=FakeVideoProbe(good_video()),
        audio_probe=FakeAudioProbe(good_audio()),
        vlm_runner=shadow_runner,
        run_vlm_shadow=True,
        data_root=tmp_path,
    )
    q2_id = summary["q2"]["review_id"]
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO episode_cut
               (id, episode_id, render_ids_json, tracks_json, version, status, approved_by)
               VALUES('cut1','e','["r1"]','[{"lane":"music","asset_id":"m1","version":1}]',1,'frozen','alice')"""
        )
        q3_pending = repository.open_review(db, "cut", "cut1", "Q3", 1)
    token = _login(client, "reviewer", ("read", "review"), ("a",))
    # Human Q2 verdict differs from the shadow suggestion -> recorded override.
    q2_verdict = client.post(
        f"{BASE}/reviews/{q2_id}/verdict",
        json={
            "expected_version": 1,
            "verdict": "fail",
            "reason_code": "action_missing",
            "tags": ["character"],
            "reviewer": "alice",
        },
        headers={"Idempotency-Key": "audit-auto-q2"},
    )
    assert q2_verdict.status_code == 200, q2_verdict.text
    q3_verdict = client.post(
        f"{BASE}/reviews/{q3_pending.id}/verdict",
        json={
            "expected_version": 1,
            "verdict": "pass-flagged",
            "reason_code": "minor_mix",
            "reviewer": "alice",
        },
        headers={"Idempotency-Key": "audit-auto-q3"},
    )
    assert q3_verdict.status_code == 200, q3_verdict.text

    report = client.get(f"{BASE}/episodes/e/audit-report")
    assert report.status_code == 200, report.text
    data = report.json()
    assert data["schema_version"].startswith("tela.episode_audit_report/")
    assert data["total_reviews"] == 6  # Q0, Q1, Q1a, Q2, Q3, VLM shadow
    assert data["q0"]["latest_verdict"] == "pass"
    assert data["q0"]["latest_checks"]
    assert data["q1"]["total"] == 1 and data["q1"]["latest_verdict"] == "pass"
    assert data["q1"]["latest_checks"]
    assert data["q1a"]["total"] == 1 and data["q1a"]["latest_checks"]
    assert data["q2"]["by_verdict"]["fail"] == 1
    assert data["q3_summary"]["latest_verdict"] == "pass-flagged"
    assert data["q3"]["approved"] is True and data["q3"]["delivery_blocked"] is False

    assert len(data["vlm_shadow"]) == 1
    shadow = data["vlm_shadow"][0]
    assert shadow["shadow_only"] is True and shadow["authoritative"] is False
    assert shadow["provider"] == "ollama" and shadow["model"] == "qwen3-vl:8b"
    assert shadow["model_snapshot"] == "qwen3-vl:8b@snap"
    assert shadow["request_id"] == "vlm-auto-1"
    assert shadow["suggested_verdict"] == "pass"
    assert [check["name"] for check in shadow["checks"]] == [
        "character_count",
        "action_happened",
    ]
    assert len(data["overrides"]) == 1
    override = data["overrides"][0]
    assert override["gate"] == "Q2"
    assert override["shadow_suggested_verdict"] == "pass"
    assert override["human_verdict"] == "fail"
    assert data["rejected"]["count"] == 1
    assert data["rejected"]["reviews"][0]["review_id"] == q2_id
    assert data["pending"]["count"] == 0

    assert data["cuts"][0]["id"] == "cut1"
    assert data["cuts"][0]["render_ids"] == ["r1"]
    assert data["cuts"][0]["tracks"][0]["lane"] == "music"
    delivery = data["delivery_summary"]
    assert delivery["cut_frozen"] is True
    assert delivery["q3_approved"] is True
    assert delivery["delivery_blocked"] is False
    assert delivery["tracks"][0]["asset_id"] == "m1"
    assert "artifacts" in delivery and "latest_receipt" in delivery

    # Tolerant delivery lookup when the delivery tables exist.
    with client.app.state.db.write() as db:
        _create_delivery_tables(db)
        db.execute(
            """INSERT INTO delivery_artifact(id, episode_id, series_id, cut_id, cut_version, kind, version, sha256, size_bytes)
               VALUES('art1','e','a','cut1',1,'final_mp4',1,'abc123',123)"""
        )
        db.execute(
            """INSERT INTO delivery_receipt(id, episode_id, cut_id, cut_version, version)
               VALUES('rec1','e','cut1',1,1)"""
        )
    data2 = client.get(f"{BASE}/episodes/e/audit-report").json()
    assert data2["delivery_summary"]["delivery_tables_present"] is True
    assert data2["delivery_summary"]["artifact_count"] == 1
    assert data2["delivery_summary"]["artifacts"][0]["kind"] == "final_mp4"
    assert data2["delivery_summary"]["delivered"] is True
    assert data2["delivery_summary"]["latest_receipt"]["id"] == "rec1"

    # No secrets / tokens leak into the audit report.
    raw = report.text + json.dumps(data2)
    assert "sk-shadow-secret-abcdef" not in raw
    assert token not in raw
