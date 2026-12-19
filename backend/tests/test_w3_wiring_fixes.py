"""W3 wiring fixes: prompt work-order payload/validation, dialogue cues, review
creation and the render-time Q0 gate.
"""

from __future__ import annotations

import json

import pytest
from test_agent_e2e_support import (
    GOOD_PROMPT,
    INVALID_PROMPT,
    create_prompt_task,
    create_series_episode,
    prepare_rendered_shot,
    rest_env,
    submit_prompt,
    write_valid_script,
)

from app.audio.timeline import sentence_windows
from app.pipeline.models import Beat


def _code(response):
    return response.json().get("code")


def test_core_prompt_task_payload_and_submission_validation_merge(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shot_id)

        listed = env.get("writer", "/prompt-tasks", params={"status": "open"})
        assert listed.status_code == 200
        listed_task = next(item for item in listed.json() if item["id"] == task["id"])
        assert listed_task["payload"]["rules"]["trigger"] == "3dsrx"
        assert listed_task["payload"]["shot_id"] == shot_id
        assert listed_task["payload"]["timeline"]["end_frame"] == 294
        assert listed_task["validation"]["requirements"]["timeline_end_frame"] == 294
        assert listed_task["series_id"] == "s1"
        assert listed_task["episode_id"] == episode_id

        detail = env.get("writer", f"/prompt-tasks/{task['id']}")
        assert detail.status_code == 200
        detail_doc = detail.json()
        assert detail_doc["payload"]["rules"]["required_source"] == "h3-prompt-writing"
        assert {"ollie", "pinch"} <= set(detail_doc["payload"]["characters"])
        assert detail_doc["validation"]["status"] == "pending"

        claim = env.post(
            "writer", f"/prompt-tasks/{task['id']}/claim", key="claim-merge-1"
        )
        assert claim.status_code == 200, claim.text
        grant = claim.json()
        body = {
            "lease_token": grant["lease_token"],
            "expected_version": grant["expected_version"],
            "source": "h3-prompt-writing",
            "skill_version": "2026-11",
            "nonce": grant["nonce"],
            "signature": grant["signature"],
            "prompt": GOOD_PROMPT,
        }

        bad_provenance = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "signature": "wrong"},
            key="bad-provenance",
        )
        assert bad_provenance.status_code == 422
        assert _code(bad_provenance) == "invalid_provenance"
        assert bad_provenance.json()["details"]["problems"]

        bad_skill = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json={**body, "skill_version": "1999-01"},
            key="bad-skill",
        )
        assert bad_skill.status_code == 422
        assert _code(bad_skill) == "invalid_input"
        assert "skill_version" in bad_skill.json()["details"]["fields"]
        assert bad_skill.json()["details"]["problems"] == [
            "skill_version must be 2026-11"
        ]

        submitted = env.put(
            "writer",
            f"/prompt-tasks/{task['id']}",
            json=body,
            key="submit-merge-1",
        )
        assert submitted.status_code == 200, submitted.text
        submitted_doc = submitted.json()
        validation = submitted_doc["validation"]
        assert validation["requirements"]["source"] == "h3-prompt-writing"
        assert validation["requirements"]["timeline_end_frame"] == 294
        assert validation["challenge"] is True
        assert validation["q0"]["structure_valid"] is True
        assert validation["q0"]["verdict"] == "pass"
        assert validation["structure"] == {"valid": True, "problems": []}
        with env.app.state.db.connect() as db:
            row = db.execute(
                "SELECT validation_json FROM prompt_task WHERE id=?",
                (task["id"],),
            ).fetchone()
        stored = json.loads(row["validation_json"])
        assert stored["requirements"]["timeline_end_seconds"] == 12.25
        assert stored["challenge"] is True

        # An incomplete prompt is still accepted at submit time (Q0 blocks the
        # render path instead) but its structure problems are recorded.
        second = create_prompt_task(env, episode_id, shot_id)
        _grant2, submitted2 = submit_prompt(
            env, second["id"], prompt=INVALID_PROMPT, key="submit-invalid-2"
        )
        assert submitted2["prompt"] == INVALID_PROMPT
        validation2 = submitted2["validation"]
        assert "requirements" in validation2
        assert validation2["challenge"] is True
        assert validation2["q0"]["structure_valid"] is False
        assert validation2["q0"]["verdict"] == "fail"
        assert validation2["structure"]["problems"]
        assert validation2["problems"] == validation2["structure"]["problems"]


def test_sentence_windows_uses_beat_dialogue_en_with_backwards_compatibility():
    beats = [
        Beat(
            order=1,
            start_frame=0,
            end_frame=147,
            dialogue_en="Hello, Ollie!",
            speaker="Stella",
        ),
        Beat(
            order=2,
            start_frame=147,
            end_frame=294,
            dialogue_en="",
            speaker=None,
        ),
    ]
    windows = sentence_windows(beats, fps=24.0, max_frames=294)
    assert len(windows) == 2
    assert windows[0].text == "Hello, Ollie!"
    assert windows[0].speaker == "Stella"
    assert windows[0].start_sec == pytest.approx(0.0)
    assert windows[0].end_sec == pytest.approx(147 / 24)
    assert windows[1].text is None

    from_objects = sentence_windows(
        [
            {
                "start_frame": 0,
                "end_frame": 48,
                "dialogue_en": "  Derived from storyboard beat.  ",
                "speaker": "ollie",
            }
        ],
        fps=24.0,
    )
    assert [window.text for window in from_objects] == [
        "  Derived from storyboard beat.  "
    ]
    assert from_objects[0].speaker == "ollie"

    # Explicit lines/text keep precedence over dialogue_en.
    explicit = sentence_windows(
        [
            {
                "start_frame": 0,
                "end_frame": 48,
                "lines": [{"text": "Explicit line", "speaker": "Pinch"}],
                "dialogue_en": "Ignored dialogue",
            },
            {
                "start_frame": 48,
                "end_frame": 96,
                "text": "Explicit text",
                "dialogue_en": "Ignored dialogue",
            },
        ],
        fps=24.0,
    )
    assert [window.text for window in explicit] == [
        "Explicit line",
        "Explicit text",
    ]
    assert explicit[0].speaker == "Pinch"


def test_public_review_create_all_subjects_dedupe_and_series_scope(tmp_path):
    with rest_env(tmp_path) as env:
        prepared = prepare_rendered_shot(env)
        episode_id = prepared["episode_id"]
        render_id = prepared["render_id"]
        cut = env.post(
            "writer",
            f"/episodes/{episode_id}/cuts",
            json={"render_ids": [render_id]},
        )
        assert cut.status_code == 200, cut.text
        cut_doc = cut.json()

        body = {
            "subject_type": "render",
            "subject_id": render_id,
            "expected_version": 1,
            "gate": "Q2",
            "contact_sheet_url": "https://example.invalid/sheets/render1.jpg",
            "notes": "please review",
            "tags": ["q2", "ollie"],
            "evidence": {"checklist": ["character_count"]},
        }
        created = env.post("reviewer", "/reviews", json=body, key="review-q2-render")
        assert created.status_code == 201, created.text
        record = created.json()
        assert record["status"] == "pending"
        assert record["gate"] == "Q2"
        assert record["subject_type"] == "render"
        assert record["authoritative"] is True
        assert record["mode"] == "manual"
        assert record["verdict"] is None
        assert record["contact_sheet_url"] == body["contact_sheet_url"]
        assert record["notes"] == "please review"
        assert record["tags"] == ["q2", "ollie"]
        assert record["evidence"] == {"checklist": ["character_count"]}
        assert record["agent_name"] == "reviewer"

        replay = env.post("reviewer", "/reviews", json=body, key="review-q2-render")
        assert replay.status_code == 201
        assert replay.json() == record
        conflict = env.post(
            "reviewer", "/reviews", json={**body, "notes": "changed"}, key="review-q2-render"
        )
        assert conflict.status_code == 409
        assert _code(conflict) == "idempotency_conflict"

        # Same pending row is reused for the same subject/gate/version.
        deduped = env.post("reviewer", "/reviews", json=body)
        assert deduped.status_code == 201
        assert deduped.json()["id"] == record["id"]

        cut_review = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "cut",
                "subject_id": cut_doc["id"],
                "expected_version": cut_doc["version"],
                "gate": "Q3",
            },
        )
        assert cut_review.status_code == 201, cut_review.text
        assert cut_review.json()["status"] == "pending"
        assert cut_review.json()["gate"] == "Q3"
        assert cut_review.json()["expected_version"] == cut_doc["version"]

        prompt_review = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": prepared["task"]["id"],
                "expected_version": 2,
                "gate": "Q1",
            },
        )
        assert prompt_review.status_code == 201, prompt_review.text
        assert prompt_review.json()["gate"] == "Q1"

        # Q2/Q3 must stay human: creation cannot carry a verdict.
        for gate, subject_type, subject_id, version in (
            ("Q2", "render", render_id, 1),
            ("Q3", "cut", cut_doc["id"], cut_doc["version"]),
        ):
            auto = env.post(
                "reviewer",
                "/reviews",
                json={
                    "subject_type": subject_type,
                    "subject_id": subject_id,
                    "expected_version": version,
                    "gate": gate,
                    "verdict": "pass",
                    "reviewer": "alice",
                },
            )
            assert auto.status_code == 422
            assert _code(auto) == "invalid_input"
            assert "verdict" in auto.json()["details"]["fields"]

        missing_subject = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "render",
                "subject_id": "missing-render",
                "expected_version": 1,
                "gate": "Q2",
            },
        )
        assert missing_subject.status_code == 404

        # A reviewer scoped to s1 cannot open reviews for s2 subjects.
        series2 = env.post(
            "other",
            "/series",
            json={
                "id": "s2",
                "name": "Series s2",
                "characters": ["ollie"],
                "segment_count": 1,
            },
        )
        assert series2.status_code == 201, series2.text
        episode2 = env.post(
            "other",
            "/series/s2/episodes",
            json={"title": "Ep2", "target_sentences": ["Hello, Ollie!"]},
        )
        assert episode2.status_code == 201, episode2.text
        episode2_doc = episode2.json()
        shots2 = [shot["id"] for shot in episode2_doc["shots"]]
        _valid2, written2, _script2 = write_valid_script(
            env, episode2_doc["id"], shots2, role="other"
        )
        assert written2.status_code == 200
        task2 = create_prompt_task(
            env, episode2_doc["id"], shots2[0], role="other"
        )
        outside = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": task2["id"],
                "expected_version": 1,
                "gate": "Q2",
            },
        )
        assert outside.status_code == 403


def test_q0_render_gate_default_block_and_injectable_hook(tmp_path):
    with rest_env(tmp_path / "blocked") as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shot_id)
        submit_prompt(env, task["id"], prompt=INVALID_PROMPT)
        render = env.post("writer", f"/shots/{shot_id}/render", json={"type": "video"})
        assert render.status_code == 409
        assert _code(render) == "q0_blocked"
        details = render.json()["details"]
        assert details["prompt_id"] == task["id"]
        assert details["problems"]
        assert details["review_id"]
        assert env.get("reader", "/jobs").json() == []
        with env.app.state.db.connect() as db:
            q0_row = db.execute(
                "SELECT * FROM review WHERE subject_type='prompt' AND subject_id=? AND gate='Q0'",
                (task["id"],),
            ).fetchone()
        assert q0_row is not None and q0_row["verdict"] == "fail"

    with rest_env(tmp_path / "hook") as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        shot_id = base["shots"][0]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shot_id)
        submit_prompt(env, task["id"], prompt=GOOD_PROMPT)

        calls = []

        def block_hook(**kwargs):
            calls.append(kwargs)
            return {
                "passed": False,
                "blocked": True,
                "problems": ["forced by test hook"],
                "review_id": "rv_hook",
            }

        env.app.state.render_prompt_gate = block_hook
        blocked = env.post(
            "writer", f"/shots/{shot_id}/render", json={"type": "video"}
        )
        assert blocked.status_code == 409
        assert _code(blocked) == "q0_blocked"
        assert blocked.json()["details"]["problems"] == ["forced by test hook"]
        assert blocked.json()["details"]["review_id"] == "rv_hook"
        assert calls and calls[0]["shot_id"] == shot_id
        assert calls[0]["prompt_task"]["id"] == task["id"]
        assert calls[0]["user"].agent == "writer"

        env.app.state.render_prompt_gate = lambda **kwargs: {
            "passed": True,
            "blocked": False,
        }
        allowed = env.post(
            "writer", f"/shots/{shot_id}/render", json={"type": "video"}
        )
        assert allowed.status_code == 202, allowed.text
        outcome = env.app.state.generation.run_once()
        assert outcome is not None and outcome.state == "succeeded"
