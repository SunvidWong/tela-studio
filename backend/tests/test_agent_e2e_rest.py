"""W3 REST flow E2E: series -> script -> prompt tasks -> render -> delivery."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from app.providers.base import ProviderError, Usage
from app.providers.fake import FakeProvider
from app.reviews.models import VlmCheckResult, VlmReviewResult
from app.reviews.q0 import run_q0_gate
from app.reviews.q1a import run_q1a_check
from test_agent_e2e_support import (
    BASE,
    GOOD_PROMPT,
    INVALID_PROMPT,
    TARGET_SENTENCE,
    FakeAudioProbe,
    create_prompt_task,
    create_series_episode,
    parse_sse,
    prepare_rendered_shot,
    rest_env,
    storyboard_payload,
    submit_prompt,
    write_valid_script,
)


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _code(response):
    return response.json().get("code")


def test_prompt_task_lease_heartbeat_submit_idempotency_and_events(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        validated, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert validated.status_code == 200
        validation = validated.json()
        assert validation["valid"] is True
        assert validation["duration_seconds"] == pytest.approx(12.25)
        assert written.status_code == 200

        task = create_prompt_task(env, episode_id, shot_id)
        episode_tasks = env.get("reader", f"/episodes/{episode_id}/prompt-tasks")
        assert episode_tasks.status_code == 200
        assert episode_tasks.json()["count"] == 1
        work_order = episode_tasks.json()["tasks"][0]
        payload = work_order["payload"]
        assert payload["shot_id"] == shot_id
        assert payload["audio_policy"] == "native"
        assert payload["seconds"] == pytest.approx(12.25)
        assert payload["rules"]["trigger"] == "3dsrx"
        assert payload["rules"]["required_source"] == "h3-prompt-writing"
        assert payload["timeline"]["end_frame"] == 294
        assert payload["timeline"]["seconds"] == pytest.approx(12.25)
        assert {"ollie", "pinch"} <= set(payload["characters"])

        open_list = env.get("writer", "/prompt-tasks", params={"status": "open"})
        assert open_list.status_code == 200
        assert [item["id"] for item in open_list.json()] == [task["id"]]

        claim_key = "claim-pt-1"
        claim_resp = env.post(
            "writer", f"/prompt-tasks/{task['id']}/claim", key=claim_key
        )
        assert claim_resp.status_code == 200, claim_resp.text
        grant = claim_resp.json()
        assert grant["expected_version"] == 1
        assert grant["lease_token"] and grant["nonce"] and grant["signature"]
        assert grant["expires_at"] > time.time()
        assert (
            env.post("writer", f"/prompt-tasks/{task['id']}/claim", key=claim_key).json()
            == grant
        )
        again = env.post("writer", f"/prompt-tasks/{task['id']}/claim", key="claim-pt-2")
        assert again.status_code == 409 and _code(again) == "already_claimed"
        assert (
            env.post("other", f"/prompt-tasks/{task['id']}/claim").status_code == 403
        )

        bad_hb = env.post(
            "writer",
            f"/prompt-tasks/{task['id']}/heartbeat",
            json={"lease_token": "wrong-lease"},
        )
        assert bad_hb.status_code == 409 and _code(bad_hb) == "lease_expired"
        hb = env.post(
            "writer",
            f"/prompt-tasks/{task['id']}/heartbeat",
            json={"lease_token": grant["lease_token"]},
            key="hb-1",
        )
        assert hb.status_code == 200, hb.text
        hb_doc = hb.json()
        assert hb_doc["lease_token"] == grant["lease_token"]
        assert hb_doc["expires_at"] >= grant["expires_at"]
        assert (
            env.post(
                "writer",
                f"/prompt-tasks/{task['id']}/heartbeat",
                json={"lease_token": grant["lease_token"]},
                key="hb-1",
            ).json()
            == hb_doc
        )

        body = {
            "lease_token": grant["lease_token"],
            "expected_version": grant["expected_version"],
            "source": "h3-prompt-writing",
            "skill_version": "2026-11",
            "nonce": grant["nonce"],
            "signature": grant["signature"],
            "prompt": GOOD_PROMPT,
        }
        missing_key = env.put("writer", f"/prompt-tasks/{task['id']}", json=body)
        assert missing_key.status_code == 422
        assert _code(missing_key) == "invalid_input"
        bad_sig = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "signature": "bad-signature"},
            key="submit-bad-sig",
        )
        assert bad_sig.status_code == 422
        assert _code(bad_sig) == "invalid_provenance"
        stale = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "expected_version": 2},
            key="submit-stale",
        )
        assert stale.status_code == 409
        assert _code(stale) == "stale_version"
        assert stale.json()["details"]["current_version"] == 1
        wrong_lease = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "lease_token": "not-the-lease"},
            key="submit-wrong-lease",
        )
        assert wrong_lease.status_code == 409
        assert _code(wrong_lease) == "lease_expired"

        submitted = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json=body,
            key="submit-1",
        )
        assert submitted.status_code == 200, submitted.text
        submitted_doc = submitted.json()
        assert submitted_doc["status"] == "submitted"
        assert submitted_doc["expected_version"] == 2
        assert submitted_doc["prompt"] == GOOD_PROMPT
        after_submit = env.get(
            "reader", f"/episodes/{episode_id}/prompt-tasks"
        ).json()["tasks"]
        submitted_task = next(item for item in after_submit if item["id"] == task["id"])
        assert submitted_task["author_agent"] == "writer"
        assert submitted_task["source"] == "h3-prompt-writing"
        assert submitted_task["skill_version"] == "2026-11"
        replay = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json=body,
            key="submit-1",
        )
        assert replay.status_code == 200 and replay.json() == submitted_doc
        conflict = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "prompt": GOOD_PROMPT + " changed"},
            key="submit-1",
        )
        assert conflict.status_code == 409
        assert _code(conflict) == "idempotency_conflict"

        assert (
            env.get("writer", "/prompt-tasks", params={"status": "open"}).json() == []
        )
        detail = env.get("writer", f"/prompt-tasks/{task['id']}").json()
        assert detail["status"] == "submitted"
        assert detail["expected_version"] == 2

        sse = env.get("reader", "/events", params={"since": 0, "timeout": 0})
        assert sse.status_code == 200
        events, ids = parse_sse(sse)
        assert ids == [event["cursor"] for event in events]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)
        types = {event["type"] for event in events}
        assert {
            "series.created",
            "episode.created",
            "script.version_created",
            "prompt_task.opened",
            "prompt_task.claimed",
            "prompt_task.heartbeat",
            "prompt_task.submitted",
        } <= types
        last_cursor = ids[-1]
        tail = env.get(
            "reader", "/events", params={"since": last_cursor, "timeout": 0}
        )
        tail_events, _tail_ids = parse_sse(tail)
        assert tail_events == []
        last_event_id = env.client.get(
            BASE + "/events",
            params={"since": 0, "timeout": 0},
            headers={**env.h("reader"), "Last-Event-ID": str(last_cursor)},
        )
        assert parse_sse(last_event_id)[0] == []

        # Expired lease -> 409 on heartbeat and submit; reclaim issues a fresh challenge.
        task2 = create_prompt_task(env, episode_id, shot_id)
        claim2 = env.post("writer", f"/prompt-tasks/{task2['id']}/claim").json()
        with env.app.state.db.write() as db:
            db.execute(
                "UPDATE prompt_task SET lease_expires_at=0 WHERE id=?",
                (task2["id"],),
            )
        expired_hb = env.post(
            "writer",
            f"/prompt-tasks/{task2['id']}/heartbeat",
            json={"lease_token": claim2["lease_token"]},
        )
        assert expired_hb.status_code == 409
        assert _code(expired_hb) == "lease_expired"
        expired_submit = env.put(
            "writer",
            f"/prompt-tasks/{task2['id']}",
            json={
                **body,
                "lease_token": claim2["lease_token"],
                "nonce": claim2["nonce"],
                "signature": claim2["signature"],
            },
            key="submit-expired",
        )
        assert expired_submit.status_code == 409
        assert _code(expired_submit) == "lease_expired"
        reclaim = env.post("writer", f"/prompt-tasks/{task2['id']}/claim")
        assert reclaim.status_code == 200, reclaim.text
        assert reclaim.json()["lease_token"] != claim2["lease_token"]
        assert reclaim.json()["nonce"] != claim2["nonce"]


def test_script_validation_versions_retention_and_prompt_task_guards(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shots = base["shots"]
        script_v1 = storyboard_payload(shots)

        bad_script = json.loads(json.dumps(script_v1))
        bad_script["segments"][0]["beats"][0]["order"] = 99
        invalid_validation = env.post(
            "writer",
            f"/episodes/{episode_id}/script:validate",
            json={"script": bad_script},
        )
        assert invalid_validation.status_code == 200
        assert invalid_validation.json()["valid"] is False
        problem_codes = {p["code"] for p in invalid_validation.json()["problems"]}
        assert "beat_order" in problem_codes

        rejected = env.put(
            "writer",
            f"/episodes/{episode_id}/script",
            json={"expected_version": 0, "script": bad_script},
        )
        assert rejected.status_code == 422 and _code(rejected) == "invalid_script"

        written_v1 = env.put(
            "writer",
            f"/episodes/{episode_id}/script",
            json={"expected_version": 0, "script": script_v1},
        )
        assert written_v1.status_code == 200, written_v1.text
        assert written_v1.json()["version"] == 1
        stale = env.put(
            "writer",
            f"/episodes/{episode_id}/script",
            json={"expected_version": 0, "script": script_v1},
        )
        assert stale.status_code == 409 and _code(stale) == "stale_version"

        script_v2 = json.loads(json.dumps(script_v1))
        script_v2["segments"][0]["beats"][0]["action_camera_zh"] = (
            "第二版動作描述，鏡頭自然連貫。"
        )
        written_v2 = env.put(
            "writer",
            f"/episodes/{episode_id}/script",
            json={"expected_version": 1, "script": script_v2},
        )
        assert written_v2.status_code == 200, written_v2.text
        assert written_v2.json()["version"] == 2
        current = env.get("reader", f"/episodes/{episode_id}/script").json()
        assert current["version"] == 2
        assert (
            current["script"]["segments"][0]["beats"][0]["action_camera_zh"]
            == "第二版動作描述，鏡頭自然連貫。"
        )
        versions = env.get(
            "reader", f"/episodes/{episode_id}/script/versions"
        ).json()
        assert [item["version"] for item in versions] == [1, 2]
        retained_v1 = env.get(
            "reader", f"/episodes/{episode_id}/script/versions/1"
        ).json()
        assert (
            retained_v1["script"]["segments"][0]["beats"][0]["action_camera_zh"]
            != "第二版動作描述，鏡頭自然連貫。"
        )
        diff = env.get(
            "reader",
            f"/episodes/{episode_id}/script/diff",
            params={"from_version": 1, "to_version": 2},
        ).json()
        assert diff["identical"] is False
        assert diff["changes"]
        assert env.get("reader", f"/episodes/{episode_id}/script/versions/9").status_code == 404

        # prompt-task creation guards
        other_episode = env.post(
            "writer",
            f"/series/{base['series']['id']}/episodes",
            json={"title": "No script yet", "target_sentences": ["Good job!"]},
        )
        assert other_episode.status_code == 201
        other_episode_id = other_episode.json()["id"]
        other_shots = [shot["id"] for shot in other_episode.json()["shots"]]
        no_script = env.post(
            "writer",
            f"/episodes/{other_episode_id}/prompt-tasks",
            json={"type": "video", "shot_ids": [other_shots[0]]},
        )
        assert no_script.status_code == 409 and _code(no_script) == "script_missing"
        bad_shot = env.post(
            "writer",
            f"/episodes/{episode_id}/prompt-tasks",
            json={"type": "video", "shot_ids": ["missing-shot"]},
        )
        assert bad_shot.status_code == 404 and _code(bad_shot) == "not_found"
        stale_version = env.post(
            "writer",
            f"/episodes/{episode_id}/prompt-tasks",
            json={
                "type": "video",
                "shot_ids": [shots[0]],
                "expected_script_version": 1,
            },
        )
        assert stale_version.status_code == 409 and _code(stale_version) == "stale_version"
        created = env.post(
            "writer",
            f"/episodes/{episode_id}/prompt-tasks",
            json={"type": "video", "shot_ids": [shots[0]]},
        )
        assert created.status_code == 201
        duplicate = env.post(
            "writer",
            f"/episodes/{episode_id}/prompt-tasks",
            json={"type": "video", "shot_ids": [shots[0]]},
        )
        assert duplicate.status_code == 409 and _code(duplicate) == "task_exists"
        assert (
            env.get("other", f"/episodes/{episode_id}/prompt-tasks").status_code == 403
        )

        # series audio_policy update with optimistic lock
        series = env.get("writer", "/series/s1").json()
        policy = env.put(
            "writer",
            "/series/s1/audio-policy",
            json={
                "expected_version": series["version"],
                "audio_policy": "native_music_off",
            },
        )
        assert policy.status_code == 200, policy.text
        assert policy.json()["audio_policy"] == "native_music_off"
        assert policy.json()["version"] == series["version"] + 1
        stale_policy = env.put(
            "writer",
            "/series/s1/audio-policy",
            json={"expected_version": series["version"], "audio_policy": "native"},
        )
        assert stale_policy.status_code == 409 and _code(stale_policy) == "stale_version"
        assert (
            env.get("reader", "/series/s1").json()["audio_policy"]
            == "native_music_off"
        )


def test_render_retake_providers_usage_and_review_api(tmp_path):
    with rest_env(tmp_path) as env:
        prepared = prepare_rendered_shot(env)
        episode_id = prepared["episode_id"]
        shots = prepared["shots"]
        shot_id = shots[0]
        task = prepared["task"]
        render_doc = prepared["render"]
        render_id = prepared["render_id"]
        job_id = prepared["job_id"]

        # Q0 gate helper records a review row for the submitted prompt.
        q0 = run_q0_gate(env.app.state.db, task["id"], record=True)
        assert q0.verdict.value == "pass" and q0.review_id
        decided_queue = env.get(
            "reader", "/reviews/queue", params={"status": "decided"}
        )
        assert decided_queue.status_code == 200
        assert any(
            item["id"] == q0.review_id and item["gate"] == "Q0"
            for item in decided_queue.json()
        )
        q0_verdict = env.post(
            "reviewer",
            f"/reviews/{q0.review_id}/verdict",
            json={"expected_version": 2, "verdict": "pass", "reviewer": "alice"},
            key="q0-already-decided",
        )
        assert q0_verdict.status_code == 409
        assert _code(q0_verdict) == "already_decided"

        # Render idempotency replay / conflict.
        render_key = f"render-{task['id']}"
        replay = env.post(
            "writer",
            f"/shots/{shot_id}/render",
            json={"type": "video", "seed": 7},
            key=render_key,
        )
        assert replay.status_code == 202 and replay.json() == render_doc
        conflict = env.post(
            "writer",
            f"/shots/{shot_id}/render",
            json={"type": "video", "seed": 8},
            key=render_key,
        )
        assert conflict.status_code == 409 and _code(conflict) == "idempotency_conflict"

        job = env.get("reader", f"/jobs/{job_id}").json()
        assert job["status"] == "succeeded"
        assert job["render"]["status"] == "succeeded"
        event_types = [event["type"] for event in job["events"]]
        assert event_types == ["job.queued", "job.started", "job.done"]
        cursors = [event["cursor"] for event in job["events"]]
        assert cursors == sorted(cursors)
        render = env.get("reader", f"/renders/{render_id}").json()
        assert render["status"] == "succeeded"
        assert render["output_exists"] is True and render["sidecar_exists"] is True
        assert Path(render["output_path"]).is_file()
        assert Path(render["output_path"]).is_relative_to(tmp_path / "tela")

        # Retake creates a new version and supersedes the old render.
        retake = env.post(
            "writer",
            f"/shots/{shot_id}/retake",
            json={"base_render_id": render_id},
            key="retake-1",
        )
        assert retake.status_code == 202, retake.text
        retake_doc = retake.json()
        assert retake_doc["render_version"] == 2
        assert retake_doc["is_redo"] is True
        assert retake_doc["seed"] == 8
        queued_job = env.get("reader", f"/jobs/{retake_doc['job_id']}").json()
        assert queued_job["status"] == "queued"
        assert [event["type"] for event in queued_job["events"]] == ["job.queued"]
        outcome = env.app.state.generation.run_once()
        assert outcome is not None and outcome.state == "succeeded"
        renders = env.get("reader", f"/shots/{shot_id}/renders").json()
        assert [(item["version"], item["stale"]) for item in renders] == [
            (1, True),
            (2, False),
        ]
        old_render = env.get("reader", f"/renders/{render_id}").json()
        assert old_render["stale"] is True
        assert old_render["stale_reason"] == "superseded"
        assert old_render["superseded_by"] == retake_doc["render_id"]
        mismatch = env.post(
            "writer",
            f"/shots/{shots[1]}/retake",
            json={"base_render_id": render_id},
        )
        assert mismatch.status_code == 409 and _code(mismatch) == "render_shot_mismatch"
        no_base = env.post("writer", f"/shots/{shots[1]}/retake", json={})
        assert no_base.status_code == 409 and _code(no_base) == "retake_no_base"

        # Providers / models / usage with fake providers only (no network).
        providers = env.get("reader", "/providers")
        assert providers.status_code == 200
        provider_doc = providers.json()
        assert [item["id"] for item in provider_doc["providers"]] == ["fake"]
        fake_view = provider_doc["providers"][0]
        assert fake_view["local"] is True
        assert fake_view["models"] == ["fake-chat", "fake-vl"]
        assert fake_view["ok"] is True
        assert "api_key" not in providers.text.lower()
        models = env.get("reader", "/providers/fake/models").json()
        assert models["ok"] is True and models["count"] == 2
        tested = env.post("models", "/providers/fake/test")
        assert tested.status_code == 200 and tested.json()["ok"] is True

        secret = "sk-e2e-secret-12345"
        env.app.state.generation.providers.register(
            FakeProvider(
                "broken",
                ["m"],
                local=False,
                error=ProviderError(f"upstream 500 key={secret} Bearer {secret}"),
            )
        )
        listed = env.get("reader", "/providers")
        broken = next(
            item for item in listed.json()["providers"] if item["id"] == "broken"
        )
        assert broken["ok"] is False and broken["models"] == []
        assert secret not in listed.text
        broken_models = env.get("reader", "/providers/broken/models")
        assert broken_models.status_code == 200
        assert broken_models.json()["ok"] is False
        assert secret not in broken_models.text
        broken_test = env.post("models", "/providers/broken/test")
        assert broken_test.status_code == 200
        assert broken_test.json()["ok"] is False
        assert secret not in broken_test.text

        call_id = env.app.state.generation.providers.record_call(
            task="prompt.write",
            provider="fake",
            model="fake-chat",
            episode=episode_id,
            series_id="s1",
            usage=Usage(input_tokens=10, output_tokens=5, calls=1),
            cost_microcredits=25,
            data_types=("text", "agent_ticket"),
            content_hash="hash-e2e",
            request_id="req-e2e",
            latency_ms=12,
        )
        usage = env.get("reader", "/usage")
        assert usage.status_code == 200
        usage_doc = usage.json()
        assert usage_doc["source"] == "provider_call_ledger"
        assert usage_doc["mirrored_table"] == "provider_call"
        assert usage_doc["count"] == 1 and usage_doc["mirrored"] == 1
        item = usage_doc["items"][0]
        assert item["call_id"] == call_id
        assert item["task"] == "prompt.write" and item["episode"] == episode_id
        assert item["series_id"] == "s1"
        assert item["cost_microcredits"] == 25
        assert usage_doc["totals"]["records"] == 1
        with env.app.state.db.connect() as db:
            rows = db.execute("SELECT * FROM provider_call").fetchall()
        assert len(rows) == 1 and rows[0]["id"] == call_id

        # Q1a audio technical check (helper; no public REST trigger yet).
        q1a = run_q1a_check(
            env.app.state.db,
            "render",
            retake_doc["render_id"],
            record=True,
            probe=FakeAudioProbe(),
        )
        assert q1a.verdict.value == "pass" and q1a.review_id

        # VLM shadow review via REST with injected fake runner.
        class FakeRunner:
            def review(self, render_id_arg, request):
                return VlmReviewResult(
                    provider="ollama",
                    model="llama3.2:11b",
                    request_id="vlm-e2e-1",
                    checks=[
                        VlmCheckResult(
                            name="action_happened",
                            verdict="pass",
                            confidence=0.9,
                        )
                    ],
                    summary="shadow ok",
                    confidence=0.9,
                )

        env.app.state.vlm_runner = FakeRunner()
        vlm = env.post(
            "reviewer",
            f"/renders/{retake_doc['render_id']}/vlm-review",
            json={"checklist": ["action_happened"]},
            key="vlm-1",
        )
        assert vlm.status_code == 200, vlm.text
        vlm_doc = vlm.json()
        assert vlm_doc["shadow"] is True
        assert vlm_doc["suggested_verdict"] == "pass"
        shadow_row = env.get("reader", f"/reviews/{vlm_doc['review_id']}").json()
        assert shadow_row["status"] == "shadow"
        assert shadow_row["authoritative"] is False
        assert shadow_row["mode"] == "vlm_shadow"
        shadow_verdict = env.post(
            "reviewer",
            f"/reviews/{vlm_doc['review_id']}/verdict",
            json={
                "expected_version": 2,
                "verdict": "pass",
                "reviewer": "alice",
            },
            key="shadow-verdict",
        )
        assert shadow_verdict.status_code == 409
        assert _code(shadow_verdict) == "shadow_not_verdictable"

        # Q2 pending review opened through the public POST /reviews endpoint.
        opened = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "render",
                "subject_id": retake_doc["render_id"],
                "expected_version": 2,
                "gate": "Q2",
                "contact_sheet_url": "https://example.invalid/sheets/r2.jpg",
            },
            key="q2-open",
        )
        assert opened.status_code == 201, opened.text
        pending = opened.json()
        assert pending["status"] == "pending" and pending["verdict"] is None
        queue = env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json()
        assert [row["id"] for row in queue] == [pending["id"]]
        assert queue[0]["contact_sheet_url"] == "https://example.invalid/sheets/r2.jpg"

        mismatch = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json={
                "expected_version": 2,
                "verdict": "pass",
                "subject_type": "cut",
                "reviewer": "alice",
            },
            key="q2-mismatch",
        )
        assert mismatch.status_code == 409
        assert _code(mismatch) == "review_target_mismatch"
        stale = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json={"expected_version": 1, "verdict": "pass", "reviewer": "alice"},
            key="q2-stale",
        )
        assert stale.status_code == 409 and _code(stale) == "stale_version"

        verdict_body = {
            "expected_version": 2,
            "verdict": "pass",
            "subject_type": "render",
            "subject_id": retake_doc["render_id"],
            "gate": "Q2",
            "reviewer": "alice",
            "notes": "looks good",
            "confidence": 0.9,
        }
        verdict = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=verdict_body,
            key="q2-pass",
        )
        assert verdict.status_code == 200, verdict.text
        verdict_doc = verdict.json()
        assert verdict_doc["status"] == "decided"
        assert verdict_doc["verdict"] == "pass"
        assert verdict_doc["reviewer"] == "alice"
        assert verdict_doc["agent_name"] == "reviewer"
        replay_verdict = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=verdict_body,
            key="q2-pass",
        )
        assert replay_verdict.status_code == 200
        assert replay_verdict.json() == verdict_doc
        conflict_verdict = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json={**verdict_body, "verdict": "fail"},
            key="q2-pass",
        )
        assert conflict_verdict.status_code == 409
        assert _code(conflict_verdict) == "idempotency_conflict"
        decided_again = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=verdict_body,
            key="q2-pass-2",
        )
        assert decided_again.status_code == 409
        assert _code(decided_again) == "already_decided"

        audit = env.get("reader", f"/episodes/{episode_id}/audit-report")
        assert audit.status_code == 200
        audit_doc = audit.json()
        assert audit_doc["episode_id"] == episode_id
        assert audit_doc["total_reviews"] >= 4
        assert audit_doc["by_mode"]["vlm_shadow"] >= 1
        assert audit_doc["shadow_by_verdict"]["pass"] >= 1
        assert audit_doc["gates"]["Q0"]["total"] >= 1
        assert audit_doc["gates"]["Q1a"]["total"] >= 1
        assert audit_doc["gates"]["Q2"]["verdicts"]["pass"] >= 1
        token = env.tokens["reviewer"]
        assert token not in audit.text


def test_cut_tracks_assemble_subtitles_dialogue_deliver_audit(tmp_path):
    with rest_env(tmp_path) as env:
        prepared = prepare_rendered_shot(env)
        episode_id = prepared["episode_id"]
        render_id = prepared["render_id"]

        tracks = env.get("reader", f"/episodes/{episode_id}/tracks").json()
        assert tracks["version"] == 1
        assert tracks["tracks"] == []
        assert tracks["audio_policy"] == "native"

        cut = env.post(
            "writer", f"/episodes/{episode_id}/cuts", json={"render_ids": [render_id]}
        )
        assert cut.status_code == 200, cut.text
        cut_doc = cut.json()
        assert cut_doc["status"] == "draft" and cut_doc["version"] == 1

        patched_tracks = env.patch(
            "writer",
            f"/episodes/{episode_id}/tracks",
            json={
                "expected_version": 1,
                "tracks": [{"type": "music", "asset_id": "m1", "version": 1}],
            },
        )
        assert patched_tracks.status_code == 200, patched_tracks.text
        pt_doc = patched_tracks.json()
        assert pt_doc["version"] == 2
        assert pt_doc["updated_drafts"] == [{"cut_id": cut_doc["id"], "version": 2}]
        assert pt_doc["stale_cuts"] == []
        stale_tracks = env.patch(
            "writer",
            f"/episodes/{episode_id}/tracks",
            json={
                "expected_version": 1,
                "tracks": [{"type": "music", "asset_id": "m9", "version": 1}],
            },
        )
        assert stale_tracks.status_code == 409 and _code(stale_tracks) == "stale_version"

        stale_approve = env.post(
            "writer", f"/cuts/{cut_doc['id']}/approve", json={"expected_version": 1}
        )
        assert stale_approve.status_code == 409 and _code(stale_approve) == "stale_version"
        approved = env.post(
            "writer", f"/cuts/{cut_doc['id']}/approve", json={"expected_version": 2}
        )
        assert approved.status_code == 200, approved.text
        cut1 = approved.json()
        assert cut1["status"] == "frozen" and cut1["version"] == 3
        assert cut1["approved_by"] == "writer"
        frozen_patch = env.patch(
            "writer",
            f"/cuts/{cut_doc['id']}",
            json={"expected_version": cut1["version"], "note": "nope"},
        )
        assert frozen_patch.status_code == 409 and _code(frozen_patch) == "cut_frozen"

        changed_tracks = env.patch(
            "writer",
            f"/episodes/{episode_id}/tracks",
            json={
                "expected_version": 2,
                "tracks": [{"type": "music", "asset_id": "m2", "version": 1}],
            },
        )
        assert changed_tracks.status_code == 200
        assert changed_tracks.json()["version"] == 3
        assert any(
            item["cut_id"] == cut_doc["id"] and item["stale_reason"] == "tracks_changed"
            for item in changed_tracks.json()["stale_cuts"]
        )
        cuts_now = env.get("reader", f"/episodes/{episode_id}/cuts").json()
        stale_cut = next(item for item in cuts_now["cuts"] if item["id"] == cut_doc["id"])
        assert stale_cut["stale"] is True and stale_cut["stale_reason"] == "tracks_changed"
        assemble_stale = env.post(
            "writer",
            f"/episodes/{episode_id}/assemble",
            json={"cut_id": cut_doc["id"]},
        )
        assert assemble_stale.status_code == 409 and _code(assemble_stale) == "stale_tracks"

        cut2 = env.post(
            "writer", f"/episodes/{episode_id}/cuts", json={"render_ids": [render_id]}
        )
        assert cut2.status_code == 200
        cut2_doc = cut2.json()
        assert cut2_doc["tracks"] == [{"type": "music", "asset_id": "m2", "version": 1}]
        assert cut2_doc["status"] == "draft"
        approved2 = env.post(
            "writer",
            f"/cuts/{cut2_doc['id']}/approve",
            json={"expected_version": cut2_doc["version"]},
        )
        assert approved2.status_code == 200, approved2.text
        final_cut = approved2.json()
        assert final_cut["status"] == "frozen"

        assemble = env.post(
            "writer",
            f"/episodes/{episode_id}/assemble",
            json={"cut_id": final_cut["id"]},
        )
        assert assemble.status_code == 200, assemble.text
        assemble_doc = assemble.json()
        assert assemble_doc["status"] == "planned"
        assert assemble_doc["executed"] is False
        assert assemble_doc["output"]["placeholder"] is True
        assert assemble_doc["audio_policy"] == "native"
        assert assemble_doc["required_tracks"] == []
        assert assemble_doc["artifact"]["kind"] == "assemble_plan"
        assert assemble_doc["plan"]["ffmpeg"][0] == "ffmpeg"
        assemble_job = env.get("reader", f"/jobs/{assemble_doc['job_id']}")
        assert assemble_job.status_code == 200
        assert assemble_job.json()["status"] == "planned"
        artifacts = env.get(
            "reader", f"/episodes/{episode_id}/artifacts", params={"kind": "assemble_plan"}
        ).json()
        assert artifacts["count"] >= 1
        assert any(
            item["id"] == assemble_doc["artifact"]["artifact_id"]
            for item in artifacts["artifacts"]
        )

        lines = [
            {"start_frame": 0, "end_frame": 147, "text": TARGET_SENTENCE},
            {"start_frame": 147, "end_frame": 294, "text": TARGET_SENTENCE},
        ]
        subs = env.post(
            "writer",
            f"/episodes/{episode_id}/subtitles",
            json={"cut_id": final_cut["id"], "lines": lines},
            key="subs-1",
        )
        assert subs.status_code == 200, subs.text
        subs_doc = subs.json()
        assert subs_doc["count"] >= 1
        assert subs_doc["cues"] and all(
            cue["text"] == TARGET_SENTENCE for cue in subs_doc["cues"]
        )
        assert Path(subs_doc["srt"]["path"]).is_file()
        assert Path(subs_doc["ass"]["path"]).is_file()
        subs_replay = env.post(
            "writer",
            f"/episodes/{episode_id}/subtitles",
            json={"cut_id": final_cut["id"], "lines": lines},
            key="subs-1",
        )
        assert subs_replay.status_code == 200 and subs_replay.json() == subs_doc
        subs_conflict = env.post(
            "writer",
            f"/episodes/{episode_id}/subtitles",
            json={
                "cut_id": final_cut["id"],
                "lines": [{"start_frame": 0, "end_frame": 294, "text": "Changed line"}],
            },
            key="subs-1",
        )
        assert subs_conflict.status_code == 409
        assert _code(subs_conflict) == "idempotency_conflict"
        srt_content = env.get(
            "reader",
            f"/episodes/{episode_id}/artifacts/{subs_doc['srt']['artifact_id']}/content",
        )
        assert srt_content.status_code == 200
        assert TARGET_SENTENCE in srt_content.text
        ass_content = env.get(
            "reader",
            f"/episodes/{episode_id}/artifacts/{subs_doc['ass']['artifact_id']}/content",
        )
        assert ass_content.status_code == 200
        assert "[Events]" in ass_content.text and "Dialogue:" in ass_content.text

        no_transcript = env.post(
            "writer",
            f"/episodes/{episode_id}/dialogue-check",
            json={"cut_id": final_cut["id"], "lines": lines},
        )
        assert no_transcript.status_code == 422
        assert _code(no_transcript) == "transcriber_unavailable"
        matching = env.post(
            "writer",
            f"/episodes/{episode_id}/dialogue-check",
            json={
                "cut_id": final_cut["id"],
                "lines": lines,
                "transcript": [
                    {"start_sec": 0, "end_sec": 6, "text": TARGET_SENTENCE},
                    {"start_sec": 6, "end_sec": 12, "text": TARGET_SENTENCE},
                ],
            },
        )
        assert matching.status_code == 200, matching.text
        matching_doc = matching.json()
        assert matching_doc["passed"] is True
        assert matching_doc["flags"] == []
        assert matching_doc["auto_reject"] is False
        assert matching_doc["summary"]["matched"] == 2
        flagged = env.post(
            "writer",
            f"/episodes/{episode_id}/dialogue-check",
            json={
                "cut_id": final_cut["id"],
                "lines": lines,
                "transcript": [
                    {"start_sec": 0, "end_sec": 5, "text": "Completely wrong words"}
                ],
            },
        )
        assert flagged.status_code == 200, flagged.text
        flagged_doc = flagged.json()
        assert flagged_doc["passed"] is False
        assert flagged_doc["auto_reject"] is False
        assert flagged_doc["flags"]

        # Q3 final review: pending row opened through POST /reviews.
        opened_q3 = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "cut",
                "subject_id": final_cut["id"],
                "expected_version": final_cut["version"],
                "gate": "Q3",
            },
            key="q3-open",
        )
        assert opened_q3.status_code == 201, opened_q3.text
        pending = opened_q3.json()
        assert pending["status"] == "pending" and pending["gate"] == "Q3"
        self_review = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json={
                "expected_version": final_cut["version"],
                "verdict": "pass",
                "reviewer": "writer",
                "agent_name": "writer",
            },
            key="q3-self",
        )
        assert self_review.status_code == 403
        assert _code(self_review) == "self_review_forbidden"
        wrong_version = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json={
                "expected_version": final_cut["version"] - 1,
                "verdict": "pass",
                "reviewer": "alice",
            },
            key="q3-wrong-version",
        )
        assert wrong_version.status_code == 409
        assert _code(wrong_version) == "stale_version"
        q3_body = {
            "expected_version": final_cut["version"],
            "verdict": "pass",
            "subject_type": "cut",
            "subject_id": final_cut["id"],
            "gate": "Q3",
            "reviewer": "alice",
            "notes": "final ok",
        }
        q3 = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=q3_body,
            key="q3-pass",
        )
        assert q3.status_code == 200, q3.text
        q3_doc = q3.json()
        assert q3_doc["status"] == "decided" and q3_doc["verdict"] == "pass"
        assert q3_doc["agent_name"] == "reviewer"
        q3_replay = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=q3_body,
            key="q3-pass",
        )
        assert q3_replay.status_code == 200 and q3_replay.json() == q3_doc
        q3_again = env.post(
            "reviewer",
            f"/reviews/{pending['id']}/verdict",
            json=q3_body,
            key="q3-pass-2",
        )
        assert q3_again.status_code == 409 and _code(q3_again) == "already_decided"
        audit = env.get("reader", f"/episodes/{episode_id}/audit-report").json()
        assert audit["q3"]["approved"] is True
        assert audit["q3"]["delivery_blocked"] is False

        fcpxml = env.get(
            "writer",
            f"/episodes/{episode_id}/resolve-export",
            params={"format": "fcpxml", "cut_id": final_cut["id"]},
        )
        assert fcpxml.status_code == 200, fcpxml.text
        assert fcpxml.json()["format"] == "fcpxml"
        assert fcpxml.json()["validation"]["passed"] is True
        assert Path(fcpxml.json()["path"]).is_file()
        edl = env.get(
            "writer",
            f"/episodes/{episode_id}/resolve-export",
            params={"format": "edl", "cut_id": final_cut["id"]},
        )
        assert edl.status_code == 200, edl.text
        assert edl.json()["format"] == "edl"
        assert edl.json()["validation"]["passed"] is True

        deliver = env.post(
            "writer",
            f"/episodes/{episode_id}/deliver",
            json={"cut_id": final_cut["id"], "note": "ship it"},
            key="dlv-1",
        )
        assert deliver.status_code == 200, deliver.text
        delivery = deliver.json()
        assert delivery["idempotent_replay"] is False
        assert delivery["version"] == 1
        assert delivery["cut"]["id"] == final_cut["id"]
        gate_map = {gate["gate"]: gate for gate in delivery["gates"]}
        assert set(gate_map) == {
            "cut_frozen",
            "tracks_fresh",
            "q3_review",
            "audio_license",
        }
        assert all(gate["passed"] for gate in gate_map.values())
        assert delivery["license"]["passed"] is True
        deliverables = delivery["deliverables"]
        for key in (
            "full_subs",
            "full_nosubs",
            "srt",
            "ass",
            "audit_report",
            "manifest",
            "checksums",
        ):
            path = Path(deliverables[key]["path"])
            assert path.is_file(), key
            assert path.is_relative_to(tmp_path / "tela")
            assert deliverables[key]["sha256"] == _sha256(str(path))
        full_subs = json.loads(
            Path(deliverables["full_subs"]["path"]).read_text(encoding="utf8")
        )
        assert full_subs["placeholder"] is True and full_subs["kind"] == "full_subs"
        assert TARGET_SENTENCE in Path(deliverables["srt"]["path"]).read_text(
            encoding="utf8"
        )
        assert len(deliverables["stems"]) == 1
        assert deliverables["stems"][0]["placeholder"] is True
        delivery_audit = json.loads(
            Path(deliverables["audit_report"]["path"]).read_text(encoding="utf8")
        )
        assert delivery_audit["episode_id"] == episode_id
        assert delivery_audit["license"]["passed"] is True
        assert "delivery" in delivery_audit

        delivery_replay = env.post(
            "writer",
            f"/episodes/{episode_id}/deliver",
            json={"cut_id": final_cut["id"], "note": "ship it"},
            key="dlv-1",
        )
        assert delivery_replay.status_code == 200
        assert delivery_replay.json() == delivery
        delivery_conflict = env.post(
            "writer",
            f"/episodes/{episode_id}/deliver",
            json={"cut_id": final_cut["id"], "note": "different"},
            key="dlv-1",
        )
        assert delivery_conflict.status_code == 409
        assert _code(delivery_conflict) == "idempotency_conflict"
        receipt_replay = env.post(
            "writer",
            f"/episodes/{episode_id}/deliver",
            json={"cut_id": final_cut["id"], "note": "ship it"},
        )
        assert receipt_replay.status_code == 200
        assert receipt_replay.json()["idempotent_replay"] is True
        assert receipt_replay.json()["delivery_id"] == delivery["delivery_id"]


def test_subtitles_from_storyboard_emit_dialogue_cues_gap(tmp_path):
    with rest_env(tmp_path) as env:
        prepared = prepare_rendered_shot(env)
        episode_id = prepared["episode_id"]
        cut = env.post(
            "writer",
            f"/episodes/{episode_id}/cuts",
            json={"render_ids": [prepared["render_id"]]},
        ).json()
        approved = env.post(
            "writer",
            f"/cuts/{cut['id']}/approve",
            json={"expected_version": cut["version"]},
        ).json()
        subs = env.post(
            "writer",
            f"/episodes/{episode_id}/subtitles",
            json={"cut_id": approved["id"]},
        )
        assert subs.status_code == 200
        assert subs.json()["count"] >= 2


def test_q0_blocked_prompt_blocks_render_gap(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        _valid, written, _script = write_valid_script(env, episode_id, base["shots"])
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shot_id)
        _grant, submitted = submit_prompt(
            env, task["id"], prompt=INVALID_PROMPT
        )
        assert submitted["prompt"] == INVALID_PROMPT
        q0 = run_q0_gate(env.app.state.db, task["id"], record=True)
        assert q0.blocked is True and q0.passed is False
        render = env.post("writer", f"/shots/{shot_id}/render", json={"type": "video"})
        assert render.status_code == 409


def test_prompt_submit_keeps_validation_requirements_gap(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        _valid, written, _script = write_valid_script(env, episode_id, base["shots"])
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shot_id)
        submit_prompt(env, task["id"])
        listed = env.get("reader", f"/episodes/{episode_id}/prompt-tasks").json()
        validation = listed["tasks"][0]["validation"]
        assert "requirements" in validation
        assert validation["requirements"]["timeline_end_frame"] == 294
        assert validation["q0"]["structure_valid"] is True
        assert validation["structure"]["problems"] == []
