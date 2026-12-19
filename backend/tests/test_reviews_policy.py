"""Repository, migration and policy tests for the Review Center."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.db import Database
from app.core.errors import Error
from app.reviews import migrations, repository
from app.reviews.models import (
    ReviewCreate,
    ReviewGate,
    ReviewMode,
    ReviewRecord,
    ReviewStatus,
    ReviewVerdict,
    VerdictRequest,
    VlmCheckResult,
    VlmReviewResult,
)
from app.reviews.repository import SubjectContext, check_self_review, model_family


def ensure(client):
    migrations.ensure_schema(client.app.state.db)


def seed_render(client, render_id="r1", *, version=1, prompt_id="p", author_agent=None, author_model=None):
    ensure(client)
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT INTO render(id, shot_id, prompt_id, version, path, status, author_agent, author_model)
               VALUES(?, 's', ?, ?, 'clip.mp4', 'done', ?, ?)""",
            (render_id, prompt_id, version, author_agent, author_model),
        )


def test_migrations_idempotent_and_add_columns(client, tmp_path):
    ensure(client)
    ensure(client)
    with client.app.state.db.connect() as db:
        review_columns = {row["name"] for row in db.execute("PRAGMA table_info(review)")}
        assert {
            "series_id",
            "status",
            "mode",
            "authoritative",
            "notes",
            "agent_name",
            "model_name",
            "contact_sheet_url",
            "supersedes_id",
            "updated_at",
        } <= review_columns
        render_columns = {row["name"] for row in db.execute("PRAGMA table_info(render)")}
        assert {"author_agent", "author_model"} <= render_columns
        cut_columns = {row["name"] for row in db.execute("PRAGMA table_info(episode_cut)")}
        assert {"author_agent", "author_model"} <= cut_columns
        indexes = {row["name"] for row in db.execute("PRAGMA index_list(review)")}
        assert {"review_queue_idx", "review_subject_idx", "review_series_idx"} <= indexes
        assert [
            row["name"] for row in db.execute("SELECT name FROM migrations")
        ] == ["0001_initial.sql"]
        assert (
            db.execute(
                "SELECT COUNT(*) FROM reviews_schema WHERE name=?",
                (migrations.SCHEMA_VERSION,),
            ).fetchone()[0]
            == 1
        )

    # Fresh database without an explicit core init: ensure_schema bootstraps it.
    fresh = Database(tmp_path / "fresh.db")
    migrations.ensure_schema(fresh)
    migrations.ensure_schema(fresh)
    with fresh.connect() as db:
        assert "series_id" in {row["name"] for row in db.execute("PRAGMA table_info(review)")}
        assert db.execute("SELECT COUNT(*) FROM reviews_schema").fetchone()[0] == 1


def test_models_validation_and_model_family():
    create = ReviewCreate(
        subject_type="render",
        subject_id="r1",
        expected_version=1,
        gate="Q2",
        tags=[" a ", "", "b"],
        confidence=0.5,
    )
    assert create.tags == ["a", "b"]
    with pytest.raises(ValidationError):
        ReviewCreate(
            subject_type="render",
            subject_id="r1",
            expected_version=1,
            gate="Q9",
        )
    with pytest.raises(ValidationError):
        ReviewCreate(
            subject_type="render",
            subject_id="r1",
            expected_version=1,
            gate="Q2",
            unexpected=True,
        )

    verdict = VerdictRequest(expected_version=1, verdict="pass-flagged", reviewer="alice")
    assert verdict.tags == []
    for bad in (
        {"expected_version": 1, "verdict": "pass"},  # reviewer missing
        {"expected_version": 1, "verdict": "nope", "reviewer": "alice"},
        {"expected_version": 1, "verdict": "pass", "reviewer": "alice", "confidence": -0.1},
        {"expected_version": 1, "verdict": "pass", "reviewer": "alice", "extra": 1},
    ):
        with pytest.raises(ValidationError):
            VerdictRequest(**bad)

    with pytest.raises(ValidationError):
        VlmReviewResult(provider="p", model="m", request_id="r", checks=[])
    with pytest.raises(ValidationError):
        VlmCheckResult(name="x", verdict="pass", confidence=2)

    assert model_family("qwen3-vl:8b") == "qwen"
    assert model_family("Qwen/Qwen3-VL-32B") == "qwen"
    assert model_family("qwen4:35b-a3b") == "qwen"
    assert model_family("gpt-6.3") == "gpt"
    assert model_family("GPT-6.3-mini") == "gpt"
    assert model_family("claude-sonnet-4.5") == "claude"
    assert model_family("gemini-2.5-pro") == "gemini"
    assert model_family("llama3.1:8b") == "llama"
    assert model_family(None) is None and model_family("") is None
    assert model_family("qwen3") != model_family("gpt-6.3")


def test_check_self_review_layers():
    ctx = SubjectContext(
        subject_type=repository.SubjectType.RENDER,
        subject_id="r1",
        expected_version=1,
        series_id="a",
        author_agent="Author-Bot",
        author_model="qwen3-vl:8b",
    )
    with pytest.raises(Error) as excinfo:
        check_self_review(
            ctx, gate="Q2", agent_name="author-bot", model_name=None
        )
    assert excinfo.value.status == 403 and excinfo.value.code == "self_review_forbidden"

    with pytest.raises(Error) as excinfo:
        check_self_review(
            ctx, gate="Q3", agent_name="other", model_name="qwen4:35b-a3b"
        )
    assert excinfo.value.status == 403 and excinfo.value.code == "self_review_forbidden"

    with pytest.raises(Error) as excinfo:
        check_self_review(
            ctx, gate="Q2", agent_name="other", model_name="gpt-6.3"
        )
    assert excinfo.value.status == 403 and excinfo.value.code == "human_review_required"

    # Q3 allows authorized models from a different family; human has no model.
    check_self_review(ctx, gate="Q3", agent_name="other", model_name="gpt-6.3")
    check_self_review(ctx, gate="Q2", agent_name="other", model_name=None)
    # The authenticated token agent also triggers self-review.
    with pytest.raises(Error):
        check_self_review(
            ctx,
            gate="Q2",
            agent_name=None,
            model_name=None,
            principal_agent="author-bot",
        )


def test_open_review_dedupe_supersede_and_create_review(client):
    ensure(client)
    seed_render(client, "r1", prompt_id="p")
    with client.app.state.db.write() as db:
        first = repository.open_review(db, "render", "r1", "Q2", 1)
        again = repository.open_review(db, "render", "r1", "Q2", 1)
    assert first.id == again.id
    assert first.status is ReviewStatus.PENDING
    assert first.mode is ReviewMode.MANUAL
    assert first.series_id == "a"
    assert first.expected_version == 1

    with client.app.state.db.write() as db:
        db.execute("UPDATE render SET version=2 WHERE id='r1'")
    with client.app.state.db.write() as db:
        second = repository.open_review(db, "render", "r1", "Q2", 2)
    assert second.id != first.id
    assert second.supersedes_id == first.id
    assert second.expected_version == 2
    with client.app.state.db.connect() as db:
        old = repository.get_review(db, first.id)
        assert old.status is ReviewStatus.SUPERSEDED
        event_types = [
            row["type"]
            for row in db.execute(
                "SELECT type FROM event WHERE target IN (?, ?) ORDER BY cursor",
                (first.id, second.id),
            )
        ]
    assert event_types == ["review.needed", "review.needed"]

    # create_review: pending then decided manual record; self-review enforced.
    with client.app.state.db.write() as db:
        created = repository.create_review(
            db,
            ReviewCreate(
                subject_type="render",
                subject_id="r1",
                expected_version=2,
                gate="Q2",
                contact_sheet_url="https://example.invalid/sheet.jpg",
                evidence={"checklist": ["x"]},
            ),
        )
    assert created.status is ReviewStatus.PENDING
    assert created.contact_sheet_url == "https://example.invalid/sheet.jpg"
    assert created.evidence == {"checklist": ["x"]}

    with client.app.state.db.write() as db:
        decided = repository.create_review(
            db,
            ReviewCreate(
                subject_type="render",
                subject_id="r1",
                expected_version=2,
                gate="Q2",
                verdict="pass",
                reviewer="alice",
                reason_code="ok",
            ),
        )
    assert decided.status is ReviewStatus.DECIDED
    assert decided.verdict is ReviewVerdict.PASS
    assert decided.mode is ReviewMode.MANUAL

    with client.app.state.db.write() as db:
        db.execute(
            "UPDATE prompt_task SET author_agent='bot', model='qwen3-vl:8b' WHERE id='p'"
        )
    with pytest.raises(Error) as excinfo:
        with client.app.state.db.write() as db:
            repository.create_review(
                db,
                ReviewCreate(
                    subject_type="render",
                    subject_id="r1",
                    expected_version=2,
                    gate="Q2",
                    verdict="pass",
                    reviewer="alice",
                    agent_name="bot",
                ),
            )
    assert excinfo.value.code == "self_review_forbidden"

    with pytest.raises(Error) as excinfo:
        with client.app.state.db.write() as db:
            repository.create_review(
                db,
                ReviewCreate(
                    subject_type="render",
                    subject_id="r1",
                    expected_version=2,
                    gate="Q2",
                    verdict="fail",
                ),
            )
    assert excinfo.value.status == 422
    assert excinfo.value.code == "invalid_input"

    with pytest.raises(Error) as excinfo:
        with client.app.state.db.write() as db:
            repository.create_review(
                db,
                ReviewCreate(
                    subject_type="render",
                    subject_id="r1",
                    expected_version=1,
                    gate="Q2",
                ),
            )
    assert excinfo.value.code == "stale_version"


def test_record_shadow_review_is_never_pending_or_authoritative(client):
    ensure(client)
    seed_render(client, "r1", prompt_id="p")
    with client.app.state.db.write() as db:
        shadow = repository.record_shadow_review(
            db,
            subject_type="render",
            subject_id="r1",
            expected_version=1,
            gate="Q2",
            series_id="a",
            verdict="fail",
            reason_code="action_missing",
            tags=["action_missing"],
            confidence=0.4,
            evidence={"provider": "ollama", "model": "qwen3-vl:8b", "request_id": "r"},
            reviewer="ollama/qwen3-vl:8b",
            agent_name="reviewer",
            model_name="qwen3-vl:8b",
        )
    assert shadow.status is ReviewStatus.SHADOW
    assert shadow.mode is ReviewMode.VLM_SHADOW
    assert shadow.authoritative is False
    assert isinstance(shadow, ReviewRecord)
    with client.app.state.db.connect() as db:
        assert repository.list_queue(db, status="pending") == []
        assert [item.id for item in repository.list_queue(db, status="shadow")] == [
            shadow.id
        ]
        event = db.execute(
            "SELECT * FROM event WHERE type='vlm_review.done'"
        ).fetchone()
        assert event is not None and event["target"] == shadow.id
