"""REST API tests for the Review Center (queue, verdict, VLM shadow, audit)."""

from __future__ import annotations

import pytest

from app.audio.qa import AudioMeasurements
from app.core.auth import provision
from app.core.errors import Error
from app.reviews import migrations, repository
from app.reviews.models import VlmCheckResult, VlmReviewResult
from app.reviews.q0 import run_q0_gate
from app.reviews.q1a import run_q1a_check

BASE = "/api/v1"

GOOD_PROMPT = (
    "integrated_multimodal_description:\n"
    "3dsrx, Ollie hops across the sunny beach and spots a shell.\n"
    "overall_soundscape: gentle ocean waves and seagulls.\n"
    "non_diegetic_music: playful ukulele melody.\n"
    "timeline: beats 0-4s, 4-8s, 8-12.25s."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def ensure(client):
    migrations.ensure_schema(client.app.state.db)


def login(client, agent="human-reviewer", scopes=("read", "review"), series=("a",)):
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


def seed_prompt(
    client,
    prompt_id="p",
    *,
    author_agent="writer-bot",
    author_model="qwen3-vl:8b",
    expected_version=1,
):
    ensure(client)
    values = {
        "shot_id": "s",
        "type": "video",
        "status": "submitted",
        "prompt": GOOD_PROMPT,
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": f"nonce-{prompt_id}",
        "signature": f"sig-{prompt_id}",
        "author_agent": author_agent,
        "model": author_model,
        "provider": "ollama",
        "request_id": f"req-{prompt_id}",
        "expected_version": expected_version,
    }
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


def seed_render(
    client,
    render_id="r1",
    *,
    prompt_id="p",
    shot_id="s",
    version=1,
    path="clip.mp4",
    author_agent=None,
    author_model=None,
):
    ensure(client)
    with client.app.state.db.write() as db:
        exists = db.execute(
            "SELECT 1 FROM render WHERE id=?", (render_id,)
        ).fetchone()
        if exists:
            db.execute(
                """UPDATE render SET shot_id=?, prompt_id=?, version=?, path=?, status=?,
                          author_agent=?, author_model=? WHERE id=?""",
                (shot_id, prompt_id, version, path, "done", author_agent, author_model, render_id),
            )
        else:
            db.execute(
                """INSERT INTO render(id,shot_id,prompt_id,version,path,status,author_agent,author_model)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (render_id, shot_id, prompt_id, version, path, "done", author_agent, author_model),
            )
    return render_id


def seed_cut(
    client,
    cut_id="cut1",
    *,
    episode_id="e",
    version=1,
    author_agent=None,
    author_model=None,
):
    ensure(client)
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT INTO episode_cut(id, episode_id, render_ids_json, tracks_json, version, status, author_agent, author_model)
               VALUES(?, ?, '[]', '[]', ?, 'draft', ?, ?)
               ON CONFLICT(id) DO UPDATE SET version=excluded.version,
                   author_agent=excluded.author_agent, author_model=excluded.author_model""",
            (cut_id, episode_id, version, author_agent, author_model),
        )
    return cut_id


def open_pending(client, subject_type, subject_id, gate, expected_version=None, **kwargs):
    with client.app.state.db.write() as db:
        return repository.open_review(
            db, subject_type, subject_id, gate, expected_version, **kwargs
        )


def fetch_record(client, review_id):
    with client.app.state.db.connect() as db:
        return repository.get_review(db, review_id)


def count_reviews(client, where="", params=()):
    with client.app.state.db.connect() as db:
        sql = "SELECT COUNT(*) FROM review"
        if where:
            sql += " WHERE " + where
        return db.execute(sql, params).fetchone()[0]


def verdict_body(**overrides):
    body = {
        "expected_version": 1,
        "verdict": "pass",
        "reason_code": "looks_good",
        "tags": ["ok"],
        "notes": "reviewed",
        "confidence": 0.9,
        "evidence": {"contact_sheet_frame": "f01"},
        "reviewer": "alice",
    }
    body.update(overrides)
    return body


@pytest.fixture
def api(client):
    ensure(client)
    seed_prompt(client)
    seed_render(client, "r1", prompt_id="p")
    login(client, "human-reviewer", ("read", "review"), ("a",))
    return client


class FakeAudioProbe:
    def __init__(self, measurements):
        self.measurements = measurements

    def probe(self, path):
        return self.measurements


def good_audio(path="audio.wav"):
    return AudioMeasurements(
        path=path,
        duration_sec=12.2,
        integrated_lufs=-16.0,
        true_peak_db=-1.5,
        max_volume_db=-2.0,
        mean_volume_db=-20.0,
        silence_segments=(),
        silence_available=True,
        clipping_samples=0,
        has_audio_stream=True,
        sample_rate=48000,
        channels=2,
    )


class FakeRunner:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def review(self, render_id, request):
        self.calls.append((render_id, request))
        if self.exc is not None:
            raise self.exc
        return self.result


def shadow_result(**overrides):
    values = {
        "provider": "ollama",
        "model": "llama3.2:11b",
        "request_id": "vlm-req-1",
        "checks": [
            VlmCheckResult(
                name="character_count",
                verdict="pass",
                evidence={"frames": [0, 2]},
                confidence=0.9,
            ),
            VlmCheckResult(
                name="action_happened",
                verdict="fail",
                reason="Ollie never jumps",
                reason_code="action_missing",
                timecode="00:03-00:05",
                evidence={"frames": [2, 3]},
                confidence=0.6,
            ),
            VlmCheckResult(
                name="text_artifacts",
                verdict="unsure",
                reason="blurry",
                timecode="00:07",
                confidence=0.4,
            ),
        ],
        "summary": "action missing",
        "confidence": 0.7,
    }
    values.update(overrides)
    return VlmReviewResult(**values)


# ---------------------------------------------------------------------------
# Queue / get / auth scopes
# ---------------------------------------------------------------------------


def test_queue_get_filters_and_serialization(api):
    client = api
    first = open_pending(
        client,
        "render",
        "r1",
        "Q2",
        1,
        contact_sheet_url="https://example.invalid/sheets/r1.jpg",
        evidence={"checklist": ["character_count"]},
    )
    seed_render(client, "r2", prompt_id="p")
    second = open_pending(client, "render", "r2", "Q2", 1)
    assert first.status.value == "pending" and second.id != first.id

    queue = client.get(BASE + "/reviews/queue")
    assert queue.status_code == 200
    items = {item["id"]: item for item in queue.json()}
    assert set(items) == {first.id, second.id}
    assert items[first.id]["contact_sheet_url"] == "https://example.invalid/sheets/r1.jpg"
    assert items[first.id]["evidence"] == {"checklist": ["character_count"]}
    assert items[first.id]["verdict"] is None
    assert items[first.id]["status"] == "pending"
    assert items[first.id]["mode"] == "manual"
    assert items[first.id]["authoritative"] is True
    assert items[second.id]["contact_sheet_url"] is None

    filtered = client.get(
        BASE + "/reviews/queue?subject_type=render&gate=Q2&status=pending"
    )
    assert filtered.status_code == 200 and len(filtered.json()) == 2
    assert client.get(BASE + "/reviews/queue?gate=Q3").json() == []
    assert client.get(BASE + "/reviews/queue?subject_type=cut").json() == []
    assert client.get(BASE + "/reviews/queue?status=decided").json() == []
    for bad in ("?gate=Q9", "?status=bogus", "?subject_type=audio"):
        invalid = client.get(BASE + "/reviews/queue" + bad)
        assert invalid.status_code == 422
        assert invalid.json()["code"] == "invalid_input"

    detail = client.get(f"{BASE}/reviews/{first.id}")
    assert detail.status_code == 200
    assert detail.json()["id"] == first.id
    assert detail.json()["contact_sheet_url"] == "https://example.invalid/sheets/r1.jpg"
    assert detail.json()["evidence"] == {"checklist": ["character_count"]}
    missing = client.get(BASE + "/reviews/rv_missing")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    assert missing.headers["X-Request-ID"] == missing.json()["request_id"]

    # Auth: 401 without token, 403 without from-scope, 403 outside series.
    client.headers.pop("authorization")
    assert client.get(BASE + "/reviews/queue").status_code == 401
    assert client.get(f"{BASE}/reviews/{first.id}").status_code == 401
    client.headers["Authorization"] = "Bearer invalid-token"
    assert client.get(BASE + "/reviews/queue").status_code == 401

    login(client, "observer", ("read",), ("a",))
    assert client.get(BASE + "/reviews/queue").status_code == 200
    assert client.get(f"{BASE}/reviews/{first.id}").status_code == 200
    forbidden = client.post(
        f"{BASE}/reviews/{first.id}/verdict",
        json=verdict_body(),
        headers={"Idempotency-Key": "no-review-scope"},
    )
    assert forbidden.status_code == 403 and forbidden.json()["code"] == "forbidden"

    # produce scope cannot submit verdicts either (review scope is separate).
    login(client, "producer", ("produce", "read"), ("a",))
    assert client.get(BASE + "/reviews/queue").status_code == 200
    produce_forbidden = client.post(
        f"{BASE}/reviews/{first.id}/verdict",
        json=verdict_body(),
        headers={"Idempotency-Key": "produce-scope"},
    )
    assert produce_forbidden.status_code == 403
    assert produce_forbidden.json()["code"] == "forbidden"

    login(client, "other-series-reviewer", ("read", "review"), ("b",))
    assert client.get(BASE + "/reviews/queue").json() == []
    assert client.get(f"{BASE}/reviews/{first.id}").status_code == 403
    other = client.post(
        f"{BASE}/reviews/{first.id}/verdict",
        json=verdict_body(),
        headers={"Idempotency-Key": "other-series"},
    )
    assert other.status_code == 403


# ---------------------------------------------------------------------------
# Verdicts: human pass/fail/unsure/pass-flagged, idempotency, conflicts
# ---------------------------------------------------------------------------


def test_human_verdicts_all_four_outcomes_and_idempotency(api):
    client = api
    outcomes = [
        ("pass", "looks_good"),
        ("fail", "character_extra"),
        ("unsure", "occluded_face"),
        ("pass-flagged", "minor_detail"),
    ]
    for index, (verdict, reason) in enumerate(outcomes):
        render_id = f"rv_render_{index}"
        seed_render(client, render_id, prompt_id="p")
        pending = open_pending(client, "render", render_id, "Q2", 1)
        body = verdict_body(verdict=verdict, reason_code=reason, tags=["why", "q2"])
        key = f"verdict-key-{index}"
        response = client.post(
            f"{BASE}/reviews/{pending.id}/verdict",
            json=body,
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["id"] == pending.id
        assert data["verdict"] == verdict
        assert data["status"] == "decided"
        assert data["authoritative"] is True
        assert data["reason_code"] == reason
        assert data["tags"] == ["why", "q2"]
        assert data["notes"] == "reviewed"
        assert data["confidence"] == 0.9
        assert data["evidence"]["contact_sheet_frame"] == "f01"
        assert data["reviewer"] == "alice"
        assert data["agent_name"] == "human-reviewer"
        assert data["expected_version"] == 1
        assert data["updated_at"]

        # Same key + same content returns the original result and status.
        replay = client.post(
            f"{BASE}/reviews/{pending.id}/verdict",
            json=body,
            headers={"Idempotency-Key": key},
        )
        assert replay.status_code == 200 and replay.json() == data

        # Same key + different content -> 409 idempotency_conflict.
        conflict = client.post(
            f"{BASE}/reviews/{pending.id}/verdict",
            json=body | {"notes": "changed"},
            headers={"Idempotency-Key": key},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "idempotency_conflict"

        # New key on an already decided review -> 409 already_decided (immutable).
        again = client.post(
            f"{BASE}/reviews/{pending.id}/verdict",
            json=body,
            headers={"Idempotency-Key": key + "-new"},
        )
        assert again.status_code == 409
        assert again.json()["code"] == "already_decided"


def test_verdict_validation_errors_and_missing_key(api):
    client = api
    seed_render(client, "r_val", prompt_id="p")
    pending = open_pending(client, "render", "r_val", "Q2", 1)
    url = f"{BASE}/reviews/{pending.id}/verdict"

    missing_key = client.post(url, json=verdict_body())
    assert missing_key.status_code == 422
    assert missing_key.json()["code"] == "invalid_input"

    for body in (
        {"expected_version": 1, "reviewer": "alice"},  # missing verdict
        verdict_body(verdict="maybe"),  # unknown verdict
        verdict_body(confidence=1.5),  # out of range
        verdict_body() | {"unexpected": True},  # extra field forbidden
    ):
        response = client.post(url, json=body, headers={"Idempotency-Key": "bad"})
        assert response.status_code == 422, body
        payload = response.json()
        assert payload["code"] == "invalid_input"
        assert payload["request_id"]

    missing = client.post(
        f"{BASE}/reviews/rv_missing/verdict",
        json=verdict_body(),
        headers={"Idempotency-Key": "missing-review"},
    )
    assert missing.status_code == 404

    mismatch = client.post(
        url,
        json=verdict_body(subject_type="cut", gate="Q3", subject_id="other"),
        headers={"Idempotency-Key": "mismatch"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "review_target_mismatch"

    # Target mismatch did not consume the review; a clean body still works.
    ok = client.post(
        url,
        json=verdict_body(subject_type="render", subject_id="r_val", gate="Q2"),
        headers={"Idempotency-Key": "match"},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "decided"


def test_stale_version_409_and_new_review_version(api):
    client = api
    seed_render(client, "r_stale", prompt_id="p", version=1)
    old_pending = open_pending(client, "render", "r_stale", "Q2", 1)
    with client.app.state.db.write() as db:
        db.execute("UPDATE render SET version=2 WHERE id='r_stale'")

    stale = client.post(
        f"{BASE}/reviews/{old_pending.id}/verdict",
        json=verdict_body(expected_version=1),
        headers={"Idempotency-Key": "stale-1"},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["expected_version"] == 2

    # Even claiming the new version cannot decide the old review row.
    stale_row = client.post(
        f"{BASE}/reviews/{old_pending.id}/verdict",
        json=verdict_body(expected_version=2),
        headers={"Idempotency-Key": "stale-2"},
    )
    assert stale_row.status_code == 409
    assert stale_row.json()["code"] == "stale_version"

    with pytest.raises(Error) as excinfo:
        with client.app.state.db.write() as db:
            repository.open_review(db, "render", "r_stale", "Q2", 1)
    assert excinfo.value.code == "stale_version"

    new_pending = open_pending(client, "render", "r_stale", "Q2", 2)
    assert new_pending.id != old_pending.id
    assert new_pending.supersedes_id == old_pending.id
    assert fetch_record(client, old_pending.id).status.value == "superseded"
    superseded = client.post(
        f"{BASE}/reviews/{old_pending.id}/verdict",
        json=verdict_body(expected_version=2),
        headers={"Idempotency-Key": "stale-old-row"},
    )
    assert superseded.status_code == 409
    assert superseded.json()["code"] == "superseded_review"

    accepted = client.post(
        f"{BASE}/reviews/{new_pending.id}/verdict",
        json=verdict_body(expected_version=2),
        headers={"Idempotency-Key": "fresh"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["verdict"] == "pass"
    assert accepted.json()["expected_version"] == 2


# ---------------------------------------------------------------------------
# Self-review, model verdicts, Q2 human-only, Q3 cut binding
# ---------------------------------------------------------------------------


def test_self_review_rejected_by_agent_and_model_family(api):
    client = api
    seed_prompt(
        client, "p_self", author_agent="author-bot", author_model="qwen3-vl:8b"
    )
    seed_render(client, "r_self", prompt_id="p_self")
    pending = open_pending(client, "render", "r_self", "Q2", 1)
    url = f"{BASE}/reviews/{pending.id}/verdict"

    same_agent = client.post(
        url,
        json=verdict_body(agent_name="author-bot"),
        headers={"Idempotency-Key": "self-agent"},
    )
    assert same_agent.status_code == 403
    assert same_agent.json()["code"] == "self_review_forbidden"

    same_family = client.post(
        url,
        json=verdict_body(agent_name="clean-reviewer", model_name="qwen3-vl:32b"),
        headers={"Idempotency-Key": "self-family"},
    )
    assert same_family.status_code == 403
    assert same_family.json()["code"] == "self_review_forbidden"
    assert same_family.json()["details"]["model_family"] == "qwen"

    # Authenticated token agent matching the author is also self-review.
    login(client, "author-bot", ("read", "review"), ("a",))
    principal_self = client.post(
        url,
        json=verdict_body(reviewer="bob"),
        headers={"Idempotency-Key": "self-principal"},
    )
    assert principal_self.status_code == 403
    assert principal_self.json()["code"] == "self_review_forbidden"

    # A different agent + different model family passes Q3 (authorized model),
    # while Q2 refuses model verdicts entirely (human_review_required).
    login(client, "human-reviewer", ("read", "review"), ("a",))
    q2_model = client.post(
        url,
        json=verdict_body(agent_name="clean-reviewer", model_name="gpt-6.3"),
        headers={"Idempotency-Key": "q2-model"},
    )
    assert q2_model.status_code == 403
    assert q2_model.json()["code"] == "human_review_required"

    seed_cut(
        client, "cut_model", episode_id="e", version=1,
        author_agent="cut-author", author_model="qwen3-vl:8b",
    )
    q3_pending = open_pending(client, "cut", "cut_model", "Q3", 1)
    q3_model = client.post(
        f"{BASE}/reviews/{q3_pending.id}/verdict",
        json=verdict_body(
            agent_name="clean-reviewer",
            model_name="gpt-6.3",
            reviewer="gpt-reviewer",
        ),
        headers={"Idempotency-Key": "q3-model"},
    )
    assert q3_model.status_code == 200, q3_model.text
    assert q3_model.json()["subject_type"] == "cut"
    assert q3_model.json()["gate"] == "Q3"

    seed_cut(
        client, "cut_model_self", episode_id="e", version=1,
        author_agent="cut-author", author_model="qwen3-vl:8b",
    )
    self_pending = open_pending(client, "cut", "cut_model_self", "Q3", 1)
    q3_self = client.post(
        f"{BASE}/reviews/{self_pending.id}/verdict",
        json=verdict_body(
            agent_name="model-reviewer",
            model_name="qwen4:35b-a3b",
            reviewer="qwen-reviewer",
        ),
        headers={"Idempotency-Key": "q3-self"},
    )
    assert q3_self.status_code == 403
    assert q3_self.json()["code"] == "self_review_forbidden"


def test_q2_unsure_and_fail_require_human(api):
    client = api
    seed_render(client, "r_q2m", prompt_id="p")
    pending = open_pending(client, "render", "r_q2m", "Q2", 1)
    url = f"{BASE}/reviews/{pending.id}/verdict"
    for index, verdict in enumerate(("pass", "fail", "unsure")):
        response = client.post(
            url,
            json=verdict_body(
                verdict=verdict, agent_name="clean-reviewer", model_name="gpt-6.3"
            ),
            headers={"Idempotency-Key": f"q2-model-{index}"},
        )
        assert response.status_code == 403, verdict
        assert response.json()["code"] == "human_review_required"
    human = client.post(
        url,
        json=verdict_body(verdict="unsure", reason_code="needs_eyes"),
        headers={"Idempotency-Key": "q2-human-unsure"},
    )
    assert human.status_code == 200
    assert human.json()["verdict"] == "unsure"


def test_q3_cut_verdict_does_not_auto_deliver(api):
    client = api
    seed_cut(client, "cut_q3", episode_id="e", version=1)
    pending = open_pending(client, "cut", "cut_q3", "Q3", 1)
    response = client.post(
        f"{BASE}/reviews/{pending.id}/verdict",
        json=verdict_body(verdict="pass-flagged", reason_code="minor_mix"),
        headers={"Idempotency-Key": "q3-pass-flagged"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["subject_type"] == "cut"
    assert data["subject_id"] == "cut_q3"
    assert data["gate"] == "Q3"
    assert data["verdict"] == "pass-flagged"
    assert data["expected_version"] == 1

    with client.app.state.db.connect() as db:
        episode = db.execute("SELECT status FROM episode WHERE id='e'").fetchone()
        assert episode["status"] == "planned"
        delivered = db.execute(
            "SELECT COUNT(*) FROM event WHERE type='episode.delivered'"
        ).fetchone()[0]
        assert delivered == 0


# ---------------------------------------------------------------------------
# VLM shadow pre-review
# ---------------------------------------------------------------------------


def test_vlm_shadow_only_records_and_never_changes_review_state(api):
    client = api
    seed_render(client, "r_vlm", prompt_id="p")
    pending = open_pending(client, "render", "r_vlm", "Q2", 1)
    runner = FakeRunner(result=shadow_result())
    client.app.state.vlm_runner = runner

    response = client.post(
        f"{BASE}/renders/r_vlm/vlm-review",
        json={
            "provider": "ollama",
            "model": "llama3.2:11b",
            "checklist": ["character_count", "action_happened", "text_artifacts"],
        },
        headers={"Idempotency-Key": "vlm-1"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["shadow"] is True
    assert data["authoritative"] is False
    assert data["provider"] == "ollama"
    assert data["model"] == "llama3.2:11b"
    assert data["request_id"] == "vlm-req-1"
    assert data["suggested_verdict"] == "fail"
    assert data["confidence"] == 0.7
    assert len(data["checks"]) == 3
    failed_check = next(c for c in data["checks"] if c["name"] == "action_happened")
    assert failed_check["verdict"] == "fail"
    assert failed_check["reason"] == "Ollie never jumps"
    assert failed_check["timecode"] == "00:03-00:05"
    assert failed_check["evidence"] == {"frames": [2, 3]}
    shadow_id = data["review_id"]
    assert shadow_id.startswith("rv_")
    assert len(runner.calls) == 1
    assert runner.calls[0][0] == "r_vlm"
    assert runner.calls[0][1].provider == "ollama"

    # Pending Q2 human review is untouched; queue still lists it as pending.
    pending_after = client.get(f"{BASE}/reviews/{pending.id}").json()
    assert pending_after["status"] == "pending"
    assert pending_after["verdict"] is None
    assert pending_after["mode"] == "manual"
    queue_ids = [item["id"] for item in client.get(BASE + "/reviews/queue").json()]
    assert queue_ids == [pending.id]

    shadow = client.get(f"{BASE}/reviews/{shadow_id}").json()
    assert shadow["status"] == "shadow"
    assert shadow["mode"] == "vlm_shadow"
    assert shadow["authoritative"] is False
    assert shadow["gate"] == "Q2"
    assert shadow["subject_type"] == "render"
    assert shadow["subject_id"] == "r_vlm"
    assert shadow["verdict"] == "fail"  # suggestion only, not authoritative
    assert shadow["reason_code"] == "action_missing"
    assert set(shadow["tags"]) == {"action_missing", "text_artifacts"}
    assert shadow["reviewer"] == "ollama/llama3.2:11b"
    assert shadow["model_name"] == "llama3.2:11b"
    assert shadow["agent_name"] == "human-reviewer"
    assert shadow["evidence"]["provider"] == "ollama"
    assert shadow["evidence"]["model"] == "llama3.2:11b"
    assert shadow["evidence"]["request_id"] == "vlm-req-1"
    assert shadow["confidence"] == 0.7

    shadow_queue = client.get(BASE + "/reviews/queue?status=shadow").json()
    assert [item["id"] for item in shadow_queue] == [shadow_id]

    # Idempotent replay: same key/content returns same result, no new row/call.
    replay = client.post(
        f"{BASE}/renders/r_vlm/vlm-review",
        json={
            "provider": "ollama",
            "model": "llama3.2:11b",
            "checklist": ["character_count", "action_happened", "text_artifacts"],
        },
        headers={"Idempotency-Key": "vlm-1"},
    )
    assert replay.status_code == 200 and replay.json() == data
    assert len(runner.calls) == 1
    assert count_reviews(client, "mode='vlm_shadow'") == 1

    conflict = client.post(
        f"{BASE}/renders/r_vlm/vlm-review",
        json={"provider": "ollama", "model": "other"},
        headers={"Idempotency-Key": "vlm-1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    # A new key appends another shadow record; still no state change on human.
    again = client.post(
        f"{BASE}/renders/r_vlm/vlm-review",
        json={},
        headers={"Idempotency-Key": "vlm-2"},
    )
    assert again.status_code == 200
    assert again.json()["review_id"] != shadow_id
    assert count_reviews(client, "mode='vlm_shadow'") == 2
    assert client.get(f"{BASE}/reviews/{pending.id}").json()["status"] == "pending"

    # Shadow records cannot receive authoritative verdicts.
    on_shadow = client.post(
        f"{BASE}/reviews/{shadow_id}/verdict",
        json=verdict_body(),
        headers={"Idempotency-Key": "shadow-verdict"},
    )
    assert on_shadow.status_code == 409
    assert on_shadow.json()["code"] == "shadow_not_verdictable"


def test_vlm_shadow_auth_errors_and_runner_failures(api):
    client = api
    seed_render(client, "r_err", prompt_id="p")

    # Missing runner -> 503, wrong token -> 401/403, unknown render -> 404.
    client.app.state.vlm_runner = None
    no_runner = client.post(
        f"{BASE}/renders/r_err/vlm-review",
        json={},
        headers={"Idempotency-Key": "no-runner"},
    )
    assert no_runner.status_code == 503
    assert no_runner.json()["code"] == "vlm_unavailable"

    client.app.state.vlm_runner = FakeRunner(result=shadow_result())
    login(client, "observer", ("read",), ("a",))
    no_scope = client.post(
        f"{BASE}/renders/r_err/vlm-review",
        json={},
        headers={"Idempotency-Key": "no-scope"},
    )
    assert no_scope.status_code == 403

    login(client, "human-reviewer", ("read", "review"), ("a",))
    missing = client.post(
        f"{BASE}/renders/missing/vlm-review",
        json={},
        headers={"Idempotency-Key": "missing-render"},
    )
    assert missing.status_code == 404

    client.headers.pop("authorization")
    assert (
        client.post(
            f"{BASE}/renders/r_err/vlm-review",
            json={},
            headers={"Idempotency-Key": "unauth"},
        ).status_code
        == 401
    )
    login(client, "human-reviewer", ("read", "review"), ("a",))

    login(client, "other-series", ("read", "review"), ("b",))
    other_series = client.post(
        f"{BASE}/renders/r_err/vlm-review",
        json={},
        headers={"Idempotency-Key": "other-series-vlm"},
    )
    assert other_series.status_code == 403
    login(client, "human-reviewer", ("read", "review"), ("a",))

    # Runner failure -> 502 and no shadow row inserted.
    client.app.state.vlm_runner = FakeRunner(exc=RuntimeError("provider down"))
    failed = client.post(
        f"{BASE}/renders/r_err/vlm-review",
        json={},
        headers={"Idempotency-Key": "runner-fail"},
    )
    assert failed.status_code == 502
    assert failed.json()["code"] == "vlm_failed"
    assert count_reviews(client, "mode='vlm_shadow'") == 0

    # Invalid VLM JSON (missing required provider) -> 502 and no row.
    client.app.state.vlm_runner = FakeRunner(
        result={"model": "x", "request_id": "r", "checks": []}
    )
    invalid = client.post(
        f"{BASE}/renders/r_err/vlm-review",
        json={},
        headers={"Idempotency-Key": "invalid-vlm"},
    )
    assert invalid.status_code == 502
    assert invalid.json()["code"] == "vlm_invalid_response"
    assert count_reviews(client, "mode='vlm_shadow'") == 0


def test_vlm_shadow_all_pass_still_shadow_only(api):
    client = api
    seed_render(client, "r_pass", prompt_id="p")
    runner = FakeRunner(
        result=shadow_result(
            checks=[
                VlmCheckResult(name="character_count", verdict="pass", confidence=0.8),
                VlmCheckResult(name="style", verdict="pass", confidence=1.0),
            ],
            confidence=None,
            summary="all clear",
        )
    )
    client.app.state.vlm_runner = runner
    response = client.post(
        f"{BASE}/renders/r_pass/vlm-review",
        json={},
        headers={"Idempotency-Key": "vlm-pass"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["suggested_verdict"] == "pass"
    assert data["shadow"] is True
    assert data["confidence"] == 0.9  # mean of item confidences
    shadow = client.get(f"{BASE}/reviews/{data['review_id']}").json()
    assert shadow["authoritative"] is False
    assert shadow["status"] == "shadow"
    # No pending Q2 review was auto-passed or created.
    assert client.get(BASE + "/reviews/queue?gate=Q2").json() == []


# ---------------------------------------------------------------------------
# Episode audit report
# ---------------------------------------------------------------------------


def test_episode_audit_report(api):
    client = api
    # Q0 auto pass on prompt p.
    q0_report = run_q0_gate(client.app.state.db, "p")
    assert q0_report.passed is True
    # Q1a auto pass on render r1.
    q1a_report = run_q1a_check(
        client.app.state.db,
        "render",
        "r1",
        "audio.wav",
        probe=FakeAudioProbe(good_audio()),
    )
    assert q1a_report.passed is True
    # Q2: human fail on r1, shadow suggestion on r1, pending on r2.
    pending_r1 = open_pending(client, "render", "r1", "Q2", 1)
    decided = client.post(
        f"{BASE}/reviews/{pending_r1.id}/verdict",
        json=verdict_body(verdict="fail", reason_code="character_extra", tags=["character"]),
        headers={"Idempotency-Key": "audit-q2"},
    )
    assert decided.status_code == 200
    with client.app.state.db.write() as db:
        repository.record_shadow_review(
            db,
            subject_type="render",
            subject_id="r1",
            expected_version=1,
            gate="Q2",
            series_id="a",
            verdict="unsure",
            reason_code="blurry",
            tags=["clarity"],
            confidence=0.5,
            evidence={
                "provider": "ollama",
                "model": "llama3.2:11b",
                "request_id": "shadow-audit",
            },
            reviewer="ollama/llama3.2:11b",
            agent_name="human-reviewer",
            model_name="llama3.2:11b",
        )
    seed_render(client, "r2", prompt_id="p")
    pending_r2 = open_pending(client, "render", "r2", "Q2", 1)
    # Q3: cut pass-flagged.
    seed_cut(client, "cut_audit", episode_id="e", version=1)
    pending_q3 = open_pending(client, "cut", "cut_audit", "Q3", 1)
    q3 = client.post(
        f"{BASE}/reviews/{pending_q3.id}/verdict",
        json=verdict_body(verdict="pass-flagged", reason_code="minor_mix"),
        headers={"Idempotency-Key": "audit-q3"},
    )
    assert q3.status_code == 200

    report = client.get(BASE + "/episodes/e/audit-report")
    assert report.status_code == 200, report.text
    data = report.json()
    assert data["episode_id"] == "e"
    assert data["series_id"] == "a"
    assert data["total_reviews"] == 6
    assert data["by_status"] == {
        "pending": 1,
        "decided": 4,
        "shadow": 1,
        "superseded": 0,
    }
    assert data["by_verdict"] == {
        "pass": 2,
        "fail": 1,
        "unsure": 0,
        "pass-flagged": 1,
    }
    assert data["shadow_by_verdict"] == {
        "pass": 0,
        "fail": 0,
        "unsure": 1,
        "pass-flagged": 0,
    }
    assert data["by_mode"] == {"auto": 2, "manual": 3, "vlm_shadow": 1}
    assert set(data["gates"]) == {"Q0", "Q1", "Q1a", "Q2", "Q3"}
    assert data["gates"]["Q0"]["total"] == 1
    assert data["gates"]["Q0"]["verdicts"]["pass"] == 1
    assert data["gates"]["Q1"]["total"] == 0
    assert data["gates"]["Q1a"]["total"] == 1
    assert data["gates"]["Q1a"]["verdicts"]["pass"] == 1
    assert data["gates"]["Q2"]["total"] == 3
    assert data["gates"]["Q2"]["by_status"] == {
        "pending": 1,
        "decided": 1,
        "shadow": 1,
        "superseded": 0,
    }
    assert data["gates"]["Q2"]["verdicts"]["fail"] == 1
    assert data["gates"]["Q2"]["shadow_suggestions"]["unsure"] == 1
    assert data["gates"]["Q3"]["verdicts"]["pass-flagged"] == 1
    assert data["pending_review_ids"] == [pending_r2.id]
    assert [cut["id"] for cut in data["cuts"]] == ["cut_audit"]
    assert data["q3"] == {
        "latest_cut_id": "cut_audit",
        "latest_cut_version": 1,
        "approved": True,
        "delivery_blocked": False,
    }
    assert len(data["reviews"]) == 6
    shadow_entry = next(
        r for r in data["reviews"] if r["status"] == "shadow" and r["gate"] == "Q2"
    )
    assert shadow_entry["authoritative"] is False
    assert shadow_entry["verdict"] == "unsure"

    # Auth / series scope / 404 / empty episode.
    client.headers.pop("authorization")
    assert client.get(BASE + "/episodes/e/audit-report").status_code == 401
    login(client, "other-series", ("read", "review"), ("b",))
    assert client.get(BASE + "/episodes/e/audit-report").status_code == 403
    login(client, "observer", ("read",), ("a",))
    assert client.get(BASE + "/episodes/e/audit-report").status_code == 200
    assert client.get(BASE + "/episodes/missing/audit-report").status_code == 404
    with client.app.state.db.write() as db:
        db.execute("INSERT INTO episode(id, series_id) VALUES('e2', 'a')")
    empty = client.get(BASE + "/episodes/e2/audit-report").json()
    assert empty["total_reviews"] == 0
    assert empty["pending_review_ids"] == []
    assert empty["q3"]["approved"] is False
    assert empty["q3"]["delivery_blocked"] is True
