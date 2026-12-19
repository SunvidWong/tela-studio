"""Cross-module W2 integration smoke test (W1 core stack + pipeline + reviews).

The W1 smoke test already covers core/providers/audio/engine/jobs. This file
adds the W2 integration surface:

1. the single FastAPI app mounts generation, core, pipeline, reviews, delivery,
   audio and training routers together
   (no duplicate operation ids, no shadowed routes) and imports every module;
2. the core ``0001_initial.sql`` migration, the pipeline ``ALTER``/new-table
   helper, the reviews ``ALTER``/index helper, the generation ``gen_*``
   schema helper, the audio API schema helper, the delivery schema helper and
   the training schema helper compose in any order and stay idempotent when
   re-run;
3. a deterministic cross-module flow without any real LLM/VLM:
   series -> episode -> script -> validate -> prompt tasks -> core
   claim/submit -> generation mock render -> reviews Q0 gate -> reviews Q2
   queue -> verdict (optimistic lock + idempotency) -> audit report -> shared
   event log.

Only mocks/fakes are used; no ffmpeg, Ollama or tela binary is required.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.audio_api import apply_audio_migrations, include_audio_router
from app.core.auth import provision
from app.core.db import Database
from app.delivery import ensure_schema as delivery_ensure_schema
from app.delivery import include_delivery_router
from app.generation.store import init_schema as generation_init_schema
from app.pipeline import migrations as pipeline_migrations
from app.production import (
    apply_production_migrations,
    include_production_router,
)
from app.reviews import migrations as review_migrations
from app.reviews import repository
from app.reviews.q0 import run_q0_gate
from app.training import apply_training_migrations, include_training_router
from test_pipeline_support import make_valid_storyboard

BASE = "/api/v1"

GOOD_PROMPT = (
    "integrated_multimodal_description:\n"
    "3dsrx, Ollie hops across the sunny beach and spots a shell.\n"
    "overall_soundscape: gentle ocean waves and seagulls.\n"
    "non_diegetic_music: playful ukulele melody.\n"
    "timeline: beats 0-4s, 4-8s, 8-12.25s."
)


def _token(client, agent, scopes, series):
    holder = {}

    with client.app.state.db.write() as db:
        provision(
            db,
            agent,
            list(scopes),
            lambda token: holder.setdefault("token", token),
            None if series is None else list(series),
        )
    return holder["token"]


def _auth(token, **extra):
    return {"Authorization": "Bearer " + token, **extra}


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn):
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _indexes(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA index_list({table})")}


def _sse_events(response):
    items = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            items.append(json.loads(line[len("data: ") :]))
    return items


def _assert_composed_schema(db):
    with db.connect() as conn:
        tables = _tables(conn)
        assert {"series", "episode", "shot", "prompt_task", "review"} <= tables
        assert {"script_version", "reviews_schema"} <= tables

        assert {"aspect", "style_lora", "rule_set_version", "sampling_preset",
                "segment_count", "characters_json", "version"} <= _columns(conn, "series")
        assert {"number", "title", "target_sentences_json", "priority",
                "current_script_version"} <= _columns(conn, "episode")
        assert {"position", "mode", "characters_json"} <= _columns(conn, "shot")
        assert "payload_json" in _columns(conn, "prompt_task")

        assert {"series_id", "status", "mode", "authoritative", "notes",
                "agent_name", "model_name", "contact_sheet_url", "supersedes_id",
                "updated_at"} <= _columns(conn, "review")
        assert {"author_agent", "author_model"} <= _columns(conn, "render")
        assert {"author_agent", "author_model"} <= _columns(conn, "episode_cut")

        assert {"episode_series_number"} <= _indexes(conn, "episode")
        assert {"review_queue_idx", "review_subject_idx", "review_series_idx"} <= _indexes(conn, "review")
        assert "script_version_episode" in _indexes(conn, "script_version")

        assert [row["name"] for row in conn.execute("SELECT name FROM migrations")] == [
            "0001_initial.sql"
        ]
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM reviews_schema WHERE name=?",
                (review_migrations.SCHEMA_VERSION,),
            ).fetchone()[0]
            == 1
        )


def test_w2_app_mounts_core_pipeline_and_reviews(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]

    # Generation, core, pipeline, reviews, delivery, audio and training routes coexist.
    for path in (
        BASE + "/health",
        BASE + "/prompt-tasks/{id}/claim",
        BASE + "/prompt-tasks/{id}",
        BASE + "/events",
        BASE + "/jobs",
        BASE + "/jobs/{job_id}",
        BASE + "/jobs/{job_id}/cancel",
        BASE + "/engines",
        BASE + "/engines/{engine_id}/probe",
        BASE + "/engines/{engine_id}/free",
        BASE + "/shots/{shot_id}/render",
        BASE + "/shots/{shot_id}/retake",
        BASE + "/shots/{shot_id}/renders",
        BASE + "/renders",
        BASE + "/renders/{render_id}",
        BASE + "/providers",
        BASE + "/providers/{provider_id}/models",
        BASE + "/providers/{provider_id}/test",
        BASE + "/model-routes",
        BASE + "/model-routes/{task}",
        BASE + "/usage",
        BASE + "/series",
        BASE + "/series/{series_id}/episodes",
        BASE + "/episodes/{episode_id}/script",
        BASE + "/episodes/{episode_id}/script:validate",
        BASE + "/episodes/{episode_id}/prompt-tasks",
        BASE + "/reviews/queue",
        BASE + "/reviews/{id}",
        BASE + "/reviews/{id}/verdict",
        BASE + "/renders/{id}/vlm-review",
        BASE + "/episodes/{ep}/audit-report",
        BASE + "/episodes/{episode_id}/produce",
        BASE + "/productions/{production_id}",
        BASE + "/api-keys",
        BASE + "/api-keys/{key_id}/revoke",
        BASE + "/api-keys/{key_id}",
        BASE + "/agents/connections",
        BASE + "/assets",
        BASE + "/assets/{asset_id}",
        BASE + "/assets/{asset_id}/thumb",
        BASE + "/assets/{asset_id}/content",
        BASE + "/audit/events",
        BASE + "/episodes/{ep}/cuts",
        BASE + "/cuts/{id}",
        BASE + "/cuts/{id}/approve",
        BASE + "/cuts/{id}/impact",
        BASE + "/episodes/{ep}/tracks",
        BASE + "/episodes/{ep}/assemble",
        BASE + "/episodes/{ep}/subtitles",
        BASE + "/episodes/{ep}/dialogue-check",
        BASE + "/episodes/{ep}/deliver",
        BASE + "/episodes/{ep}/resolve-export",
        BASE + "/episodes/{ep}/artifacts",
        BASE + "/episodes/{ep}/artifacts/{artifact_id}",
        BASE + "/episodes/{ep}/artifacts/{artifact_id}/content",
        BASE + "/voices",
        BASE + "/voices:design",
        BASE + "/voices/{voice_id}",
        BASE + "/voices/{voice_id}/clone",
        BASE + "/voices/{voice_id}/revoke",
        BASE + "/approvals",
        BASE + "/approvals/{approval_id}",
        BASE + "/approvals/{approval_id}/approve",
        BASE + "/approvals/{approval_id}/reject",
        BASE + "/audio/music:generate",
        BASE + "/audio/sfx:generate",
        BASE + "/audio/generations/{generation_id}",
        BASE + "/audio/tracks",
        BASE + "/audio/lipsync",
        BASE + "/audio/delivery-gate",
        BASE + "/library/music",
        BASE + "/episodes/{episode_id}/music:select",
        BASE + "/episodes/{episode_id}/dub",
        BASE + "/dubbing/jobs",
        BASE + "/dubbing/jobs/{job_id}",
        BASE + "/dubbing/jobs/{job_id}/cancel",
        BASE + "/training/datasets",
        BASE + "/training/datasets/{dataset_id}",
        BASE + "/training/datasets/{dataset_id}/items",
        BASE + "/training/datasets/{dataset_id}/snapshot",
        BASE + "/training/datasets/{dataset_id}/manifest",
        BASE + "/training/datasets/{dataset_id}/export-manifest",
        BASE + "/training/jobs",
        BASE + "/training/jobs/{job_id}",
        BASE + "/training/jobs/{job_id}/checkpoints",
        BASE + "/training/jobs/{job_id}/cancel",
        BASE + "/training/jobs/{job_id}/retry",
        BASE + "/training/jobs/{job_id}/eval",
        BASE + "/training/skills",
        BASE + "/training/skills/{skill_id}",
        BASE + "/training/skills/{skill_id}/promote",
        BASE + "/training/skills/{skill_id}/bake",
        BASE + "/training/skills/{skill_id}/retire",
        BASE + "/training/skills/{skill_id}/export",
    ):
        assert path in paths, path

    operation_ids = [
        operation["operationId"]
        for methods in paths.values()
        for operation in methods.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    assert len(operation_ids) == len(set(operation_ids))

    # Health still answers with every router mounted.
    assert client.get(BASE + "/health").json() == {"status": "ok"}

    # Re-calling include_audio_router (as the audio API fixtures do) is a no-op.
    route_count = len(client.app.routes)
    include_audio_router(client.app)
    include_delivery_router(client.app)
    include_training_router(client.app)
    include_production_router(client.app)
    assert len(client.app.routes) == route_count

    # First use of each router applies its lazy schema extension; the
    # generation lifespan hook has already created its own tables.
    assert client.get(BASE + "/rule-sets").status_code == 200
    assert client.get(BASE + "/reviews/queue").status_code == 200
    assert client.get(BASE + "/voices").status_code == 200
    assert client.get(BASE + "/training/datasets").status_code == 200
    assert client.get(BASE + "/agents/connections").status_code == 200
    delivery_ensure_schema(client.app.state.db)
    with client.app.state.db.write() as conn:
        apply_production_migrations(conn)
    with client.app.state.db.connect() as db:
        tables = _tables(db)
    assert {
        "gen_job",
        "gen_render",
        "gen_model_route",
        "gen_usage_meta",
        "provider_call_ledger",
        "audio_generation",
        "music_selection",
        "voice_consent",
        "delivery_schema",
        "episode_tracks",
        "delivery_artifact",
        "delivery_receipt",
        "training_schema",
        "training_checkpoint",
        "training_eval",
        "skill_bake",
        "production_schema",
        "production_job",
        "production_stage",
        "script_version",
        "reviews_schema",
    } <= tables

    # Every W1/W2 backend module imports cleanly alongside the others.
    import app.audio.contracts  # noqa: F401
    import app.audio_api.routes_dubbing  # noqa: F401
    import app.delivery.routes  # noqa: F401
    import app.engine.mock  # noqa: F401
    import app.generation.service  # noqa: F401
    import app.mcp_server.tools  # noqa: F401
    import app.pipeline.service  # noqa: F401
    import app.providers.fake  # noqa: F401
    import app.production.service  # noqa: F401
    import app.reviews.audit  # noqa: F401
    import app.training.router  # noqa: F401

    # M0 Windows scripts were merged as plain assets and do not affect app setup.
    repo_root = Path(__file__).resolve().parents[2]
    for script in (
        "setup-p-dirs.ps1",
        "env.ps1",
        "acl-probe.ps1",
        "zero-c-scan.ps1",
    ):
        assert (repo_root / "scripts" / "windows" / script).is_file()


def test_w2_schema_extensions_compose_and_are_idempotent(tmp_path):
    # Order A: core init -> pipeline -> reviews -> both again.
    first = Database(tmp_path / "first.db")
    first.init()
    with first.write() as conn:
        pipeline_migrations.ensure_schema(conn)
    review_migrations.ensure_schema(first)
    with first.write() as conn:
        pipeline_migrations.ensure_schema(conn)
    review_migrations.ensure_schema(first)
    _assert_composed_schema(first)

    # Simulate a lost reviews schema marker: the helper must re-apply safely.
    with first.write() as conn:
        conn.execute("DELETE FROM reviews_schema")
    review_migrations.ensure_schema(first)
    with first.write() as conn:
        pipeline_migrations.ensure_schema(conn)
    _assert_composed_schema(first)

    # Order B: reviews bootstraps core first, then pipeline runs.
    second = Database(tmp_path / "second.db")
    review_migrations.ensure_schema(second)
    with second.write() as conn:
        pipeline_migrations.ensure_schema(conn)
        pipeline_migrations.ensure_schema(conn)
    review_migrations.ensure_schema(second)
    _assert_composed_schema(second)

    # Generation's gen_* helper is independent and re-runnable in both orders.
    generation_init_schema(first)
    generation_init_schema(first)
    generation_init_schema(second)
    with first.connect() as conn:
        assert {
            "gen_job",
            "gen_render",
            "gen_model_route",
            "gen_usage_meta",
        } <= _tables(conn)
    with second.connect() as conn:
        assert {
            "gen_job",
            "gen_render",
            "gen_model_route",
            "gen_usage_meta",
        } <= _tables(conn)

    # Audio API schema helper is idempotent and adds its columns/tables on top.
    with first.write() as conn:
        apply_audio_migrations(conn)
        apply_audio_migrations(conn)
    with second.write() as conn:
        apply_audio_migrations(conn)
        apply_audio_migrations(conn)
    for db in (first, second):
        with db.connect() as conn:
            assert {
                "audio_generation",
                "music_selection",
                "voice_consent",
            } <= _tables(conn)
            assert {
                "role",
                "language",
                "description",
                "ref_audio_path",
                "consent_signed_at",
            } <= _columns(conn, "voice_profile")
            assert {
                "series_id",
                "episode_id",
                "duration_sec",
                "lufs",
                "sha256",
                "stale_at",
            } <= _columns(conn, "audio_asset")
            assert {
                "series_id",
                "lines_json",
                "results_json",
                "stale_reason",
            } <= _columns(conn, "dubbing_job")
            assert {"payload_json", "decided_at"} <= _columns(conn, "approval_request")
            assert "model_snapshot" in _columns(conn, "provider_call")

    # Delivery schema helper is idempotent and adds its columns/tables on top.
    for db in (first, second):
        assert delivery_ensure_schema(db) is True
        assert delivery_ensure_schema(db) is False
        with db.connect() as conn:
            assert {
                "delivery_schema",
                "episode_tracks",
                "delivery_artifact",
                "delivery_receipt",
            } <= _tables(conn)
            assert {
                "approved_at",
                "stale",
                "stale_reason",
                "timeline_json",
                "note",
                "author_agent",
                "author_model",
            } <= _columns(conn, "episode_cut")

    # Training schema helper is idempotent and composes with the audio API
    # extensions on the shared core tables (approval_request etc.).
    for db in (first, second):
        with db.write() as conn:
            apply_training_migrations(conn)
            apply_training_migrations(conn)
        with db.connect() as conn:
            assert {
                "training_schema",
                "training_checkpoint",
                "training_eval",
                "skill_bake",
            } <= _tables(conn)
            assert {
                "name",
                "series_id",
                "manifest_hash",
                "frozen_at",
                "created_by",
            } <= _columns(conn, "dataset")
            assert {
                "source_type",
                "source_id",
                "sha256",
                "split",
                "negative",
                "source_meta_json",
            } <= _columns(conn, "dataset_item")
            assert {
                "series_id",
                "trainer_adapter",
                "manifest_hash",
                "progress",
                "latest_checkpoint",
                "cancel_requested",
            } <= _columns(conn, "training_job")
            assert {
                "dataset_id",
                "kind",
                "trigger_word",
                "last_eval_id",
                "baked_json",
                "retired_at",
            } <= _columns(conn, "skill")

    # Production schema helper is idempotent and composes with the rest.
    for db in (first, second):
        with db.write() as conn:
            apply_production_migrations(conn)
            apply_production_migrations(conn)
        with db.connect() as conn:
            assert {
                "production_schema",
                "production_job",
                "production_stage",
            } <= _tables(conn)
            assert {
                "episode_id",
                "series_id",
                "script_version",
                "status",
                "current_stage",
                "request_json",
                "result_json",
            } <= _columns(conn, "production_job")
            assert {
                "production_id",
                "name",
                "position",
                "status",
                "details_json",
            } <= _columns(conn, "production_stage")


def test_w2_cross_module_series_script_prompt_reviews_flow(client):
    writer = _token(client, "writer-bot", ["read", "produce"], ["s1"])
    reviewer = _token(client, "human-reviewer", ["read", "review"], ["s1"])
    outsider = _token(client, "outside-reader", ["read"], ["other-series"])

    # 1. pipeline: series -> episode -> validate -> script.
    series = client.post(
        BASE + "/series",
        json={
            "id": "s1",
            "name": "Ollie English",
            "characters": ["ollie", "pinch"],
            "style_lora": "3dsrx",
        },
        headers=_auth(writer),
    )
    assert series.status_code == 201, series.text
    assert series.json()["audio_policy"] == "native"

    episode = client.post(
        BASE + "/series/s1/episodes",
        json={
            "id": "EP01",
            "number": 1,
            "title": "Beach day",
            "target_sentences": ["Hello, Ollie!", "Good job!"],
        },
        headers=_auth(writer),
    )
    assert episode.status_code == 201, episode.text
    assert [shot["id"] for shot in episode.json()["shots"]] == [
        f"EP01-{index:02d}" for index in range(1, 10)
    ]

    script = make_valid_storyboard(
        [f"EP01-{index:02d}" for index in range(1, 10)],
        targets=("Hello, Ollie!", "Good job!"),
        characters=("ollie", "pinch"),
    )
    script_json = script.model_dump(mode="json")

    validated = client.post(
        BASE + "/episodes/EP01/script:validate",
        json={"script": script_json},
        headers=_auth(writer),
    )
    assert validated.status_code == 200, validated.text
    assert validated.json()["valid"] is True
    assert validated.json()["error_count"] == 0

    stored = client.put(
        BASE + "/episodes/EP01/script",
        json={"expected_version": 0, "source": "manual", "script": script_json},
        headers=_auth(writer),
    )
    assert stored.status_code == 200, stored.text
    assert stored.json()["version"] == 1

    # 2. pipeline: prompt task work orders for one shot.
    created = client.post(
        BASE + "/episodes/EP01/prompt-tasks",
        json={"type": "video", "shot_ids": ["EP01-01"]},
        headers=_auth(writer),
    )
    assert created.status_code == 201, created.text
    task = created.json()["tasks"][0]
    task_id = task["id"]
    assert task["status"] == "open"
    assert task["payload"]["rules"]["required_source"] == "h3-prompt-writing"
    assert task["payload"]["rules"]["audio_policy"] == "native"
    assert task["payload"]["rules"]["music_instruction"] == "low volume under the dialogue"
    assert task["payload"]["timeline"]["end_frame"] == 294
    assert task["payload"]["seconds"] == pytest.approx(12.25)

    # 3. core: claim with lease and submit provenance through the same schema.
    claim = client.post(
        f"{BASE}/prompt-tasks/{task_id}/claim",
        headers=_auth(writer, **{"Idempotency-Key": "w2-claim-1"}),
    )
    assert claim.status_code == 200, claim.text
    grant = claim.json()

    submission = {
        "lease_token": grant["lease_token"],
        "expected_version": grant["expected_version"],
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": grant["nonce"],
        "signature": grant["signature"],
        "prompt": GOOD_PROMPT,
        "provider": "ollama",
        "model": "qwen3.5:27b",
    }
    submitted = client.put(
        f"{BASE}/prompt-tasks/{task_id}",
        json=submission,
        headers=_auth(writer, **{"Idempotency-Key": "w2-submit-1"}),
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "submitted"
    assert submitted.json()["expected_version"] == 2

    # Pipeline work-order view still sees payload/prompt after core submission.
    listed = client.get(
        BASE + "/episodes/EP01/prompt-tasks", headers=_auth(writer)
    )
    assert listed.status_code == 200, listed.text
    listed_task = next(
        item for item in listed.json()["tasks"] if item["id"] == task_id
    )
    assert listed_task["prompt"] == GOOD_PROMPT
    assert listed_task["payload"]["script_version"] == 1

    # 3b. generation: render the shot using the submitted prompt (mock engine).
    render_submit = client.post(
        f"{BASE}/shots/EP01-01/render",
        json={"type": "video", "seed": 7, "gpu": {"vram_mb": 8960, "mode": "shared"}},
        headers=_auth(writer, **{"Idempotency-Key": "w2-render-1"}),
    )
    assert render_submit.status_code == 202, render_submit.text
    queued = render_submit.json()
    assert queued["status"] == "queued"
    assert queued["series_id"] == "s1" and queued["shot_id"] == "EP01-01"
    job_id, render_id = queued["job_id"], queued["render_id"]

    outcome = client.app.state.generation.run_once()
    assert outcome is not None and outcome.state == "succeeded"

    # Core job/render mirrors and generation records agree in the shared DB.
    with client.app.state.db.connect() as db:
        job_row = dict(db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone())
        render_row = dict(
            db.execute("SELECT * FROM render WHERE id=?", (render_id,)).fetchone()
        )
        gen_render_row = dict(
            db.execute("SELECT * FROM gen_render WHERE id=?", (render_id,)).fetchone()
        )
    assert job_row["status"] == "succeeded" and job_row["type"] == "render"
    assert job_row["series_id"] == "s1" and job_row["target"] == "EP01-01"
    assert render_row["status"] == "succeeded" and render_row["shot_id"] == "EP01-01"
    assert gen_render_row["status"] == "succeeded"
    assert gen_render_row["prompt"] == GOOD_PROMPT

    # The extended generation /jobs handler is the effective GET /jobs route.
    jobs = client.get(BASE + "/jobs", params={"status": "succeeded"}, headers=_auth(writer))
    assert jobs.status_code == 200, jobs.text
    assert [item["id"] for item in jobs.json()] == [job_id]
    assert jobs.json()[0]["render_id"] == render_id
    assert jobs.json()[0]["render"]["status"] == "succeeded"

    fetched_render = client.get(
        f"{BASE}/renders/{render_id}", headers=_auth(writer)
    )
    assert fetched_render.status_code == 200, fetched_render.text
    assert fetched_render.json()["prompt"] == GOOD_PROMPT

    # 4. reviews: Q0 gate runs against the pipeline prompt task + core provenance.
    q0 = run_q0_gate(client.app.state.db, task_id)
    assert q0.passed is True and q0.blocked is False
    assert q0.review_id
    assert q0.evidence["series_audio_policy"] == "native"
    assert {check.name: check.status.value for check in q0.checks}["structure"] == "pass"

    # 5. reviews: open a pending Q2 review, read the queue with series scope.
    with client.app.state.db.write() as db:
        pending = repository.open_review(db, "prompt", task_id, "Q2")
    assert pending.status.value == "pending"
    assert pending.expected_version == 2
    assert pending.series_id == "s1"

    queue = client.get(
        BASE + "/reviews/queue",
        params={"gate": "Q2", "subject_type": "prompt"},
        headers=_auth(reviewer),
    )
    assert queue.status_code == 200, queue.text
    assert [item["id"] for item in queue.json()] == [pending.id]

    # A token scoped to another series sees nothing.
    scoped_out = client.get(
        BASE + "/reviews/queue",
        params={"gate": "Q2"},
        headers=_auth(outsider),
    )
    assert scoped_out.status_code == 200
    assert scoped_out.json() == []

    # 6. reviews: verdict with optimistic lock + Idempotency-Key.
    verdict = {
        "expected_version": 2,
        "verdict": "pass",
        "subject_type": "prompt",
        "subject_id": task_id,
        "gate": "Q2",
        "reason_code": "looks_good",
        "tags": ["ok"],
        "notes": "dialogue and timeline reviewed",
        "confidence": 0.9,
        "evidence": {"checked": ["prompt"]},
        "reviewer": "alice",
    }
    decided = client.post(
        f"{BASE}/reviews/{pending.id}/verdict",
        json=verdict,
        headers=_auth(reviewer, **{"Idempotency-Key": "w2-verdict-1"}),
    )
    assert decided.status_code == 200, decided.text
    record = decided.json()
    assert record["status"] == "decided"
    assert record["verdict"] == "pass"
    assert record["expected_version"] == 2
    assert record["agent_name"] == "human-reviewer"

    replay = client.post(
        f"{BASE}/reviews/{pending.id}/verdict",
        json=verdict,
        headers=_auth(reviewer, **{"Idempotency-Key": "w2-verdict-1"}),
    )
    assert replay.status_code == 200
    assert replay.json() == record

    stale = client.post(
        f"{BASE}/reviews/{pending.id}/verdict",
        json=verdict,
        headers=_auth(reviewer, **{"Idempotency-Key": "w2-verdict-2"}),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "already_decided"

    # 7. reviews: audit report aggregates Q0 auto + Q2 human verdicts.
    audit = client.get(
        BASE + "/episodes/EP01/audit-report", headers=_auth(reviewer)
    )
    assert audit.status_code == 200, audit.text
    report = audit.json()
    assert report["episode_id"] == "EP01"
    assert report["series_id"] == "s1"
    # Render-success automation adds Q0 + Q1 + Q1a auto rows and one pending
    # Q2 row for the render; the prompt Q2 review above is the decided one.
    assert report["total_reviews"] == 5
    assert report["by_status"]["decided"] == 4
    assert report["by_status"]["pending"] == 1
    assert len(report["pending_review_ids"]) == 1
    assert report["gates"]["Q0"]["total"] == 1
    assert report["gates"]["Q0"]["verdicts"]["pass"] == 1
    assert report["gates"]["Q1"]["total"] == 1
    assert report["gates"]["Q1a"]["total"] == 1
    assert report["gates"]["Q2"]["total"] == 2
    assert report["gates"]["Q2"]["verdicts"]["pass"] == 1
    assert report["q3"]["approved"] is False
    assert report["q3"]["delivery_blocked"] is True
    review_ids = {item["id"] for item in report["reviews"]}
    assert {q0.review_id, pending.id} <= review_ids
    assert len(review_ids) == 5

    # 8. shared event log: pipeline, core and reviews all append to it.
    stream = client.get(BASE + "/events?since=0", headers=_auth(writer))
    assert stream.status_code == 200
    events = _sse_events(stream)
    kinds = [item["type"] for item in events]
    assert "episode.created" in kinds
    assert "script.version_created" in kinds
    assert "prompt_task.opened" in kinds
    assert "prompt_task.claimed" in kinds
    assert "prompt_task.submitted" in kinds
    assert "job.queued" in kinds
    assert "job.started" in kinds
    assert "job.done" in kinds
    assert "review.recorded" in kinds
    assert "review.needed" in kinds
    assert "review.decided" in kinds
    cursors = [item["cursor"] for item in events]
    assert cursors == sorted(cursors) and len(cursors) == len(set(cursors))
    assert all(item.get("series_id") == "s1" for item in events)
