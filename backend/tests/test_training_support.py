"""Shared fixtures/helpers for the Training Skill API tests (not a test module)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app
from app.pipeline import migrations as pipeline_migrations
from app.training import include_training_router

BASE = "/api/v1"

TOKEN_SPECS = {
    "reader": (["read"], ["s1"]),
    "reader_all": (["read"], None),
    "outsider": (["read"], ["s2"]),
    "producer": (["produce", "read"], ["s1"]),
    "trainer": (["train", "read"], None),
    "trainer_s1": (["train", "read"], ["s1"]),
    "reviewer": (["review", "read"], None),
    "admin": (["admin", "read", "train"], None),
}


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Settings(data_root=tmp_path))
    include_training_router(app)
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with app.state.db.write() as db:
            pipeline_migrations.ensure_schema(db)
            db.execute("INSERT INTO series(id,name) VALUES('s1','Ollie')")
            db.execute("INSERT INTO series(id,name) VALUES('s2','Other')")
            for name, (scopes, series) in TOKEN_SPECS.items():

                def deliver(token, name=name):
                    tokens[name] = token

                provision(
                    db,
                    name,
                    scopes,
                    deliver,
                    series=series,
                    rate_limit=100_000,
                    daily_write_limit=100_000,
                )
        yield SimpleNamespace(
            client=client,
            app=app,
            tokens=tokens,
            tmp_path=tmp_path,
            adapters=app.state.training_adapters,
        )


def auth(ctx, name: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[name]}


def headers(ctx, name: str, key: str | None = None) -> dict[str, str]:
    result = auth(ctx, name)
    if key:
        result["Idempotency-Key"] = key
    return result


def same_path(actual: str | Path, expected: str | Path) -> bool:
    """Compare a command argv path against its expected resolved path.

    POSIX and ASCII Windows paths must match literally (``actual == str(expected)``),
    preserving the original strict assertion. Windows non-ASCII data roots route
    through the ASCII alias layer, so only then accept an absolute ASCII alias
    that names the same file/directory (``samefile`` or ``resolve``).
    """

    actual_text = os.fspath(actual)
    expected_text = str(expected)
    if os.name == "nt" and not expected_text.isascii():
        actual_path = Path(actual_text)
        if not actual_path.is_absolute() or not actual_text.isascii():
            return False
        try:
            if os.path.samefile(actual_path, Path(expected_text)):
                return True
        except OSError:
            pass
        try:
            return actual_path.resolve() == Path(expected_text).resolve()
        except OSError:
            return False
    return actual_text == expected_text


def dataset_body(**overrides):
    body = {
        "name": "Ollie Style Dataset",
        "series_id": "s1",
        "type": "style",
        "description": "Approved Ollie first frames and clips for style LoRA",
        "license": "internal-owner-approved",
        "consent": {"allow_training": True, "signed_by": "owner", "scope": "training"},
    }
    body.update(overrides)
    return body


def create_dataset(ctx, token: str = "trainer", key: str | None = None, **overrides):
    return ctx.client.post(
        BASE + "/training/datasets",
        json=dataset_body(**overrides),
        headers=headers(ctx, token, key),
    )


def register_source(ctx, source_type: str, source_id: str, **fields):
    return ctx.adapters.source_lookup.register(source_type, source_id, **fields)


def register_approved(ctx, source_type: str, source_id: str, **fields):
    return ctx.adapters.source_lookup.add_approved(source_type, source_id, **fields)


def register_rejected(ctx, source_type: str, source_id: str, **fields):
    return ctx.adapters.source_lookup.add_rejected(source_type, source_id, **fields)


def insert_review(
    ctx,
    review_id: str,
    *,
    verdict: str | None = "pass",
    subject_type: str = "render",
    subject_id: str = "r1",
    gate: str = "Q2",
    tags: list[str] | None = None,
    status: str | None = None,
):
    with ctx.app.state.db.write() as db:
        columns = {
            r[1] for r in db.execute("PRAGMA table_info(review)")
        }
        values = {
            "id": review_id,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "expected_version": 1,
            "gate": gate,
            "verdict": verdict,
            "reason": "test",
            "tags": json.dumps(tags or []),
            "evidence_json": "{}",
            "reviewer": "alice",
            "confidence": 0.9,
        }
        if status is not None and "status" in columns:
            values["status"] = status
        names = ",".join(values)
        marks = ",".join("?" for _ in values)
        db.execute(f"INSERT INTO review({names}) VALUES({marks})", tuple(values.values()))
    return review_id


def add_item(ctx, dataset_id: str, *, token: str = "trainer", key: str | None = None, **body):
    return ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/items",
        json=body,
        headers=headers(ctx, token, key),
    )


def make_frozen_dataset(ctx, *, with_negative: bool = False, token: str = "trainer", **overrides):
    register_approved(
        ctx,
        "render",
        "r1",
        path="projects/ollie/EP01/clips/clip01_v1.mp4",
        content="approved-clip-1",
        caption="Ollie finds a shell on the beach",
        tags=["ollie", "beach"],
    )
    dataset = create_dataset(ctx, token=token, **overrides)
    assert dataset.status_code == 201, dataset.text
    dataset_id = dataset.json()["id"]
    item = add_item(
        ctx,
        dataset_id,
        token=token,
        source_type="render",
        source_id="r1",
        split="train",
        caption="Ollie finds a shell on the beach",
        tags=["ollie", "beach"],
    )
    assert item.status_code == 201, item.text
    negative_id = None
    if with_negative:
        register_rejected(
            ctx,
            "render",
            "neg1",
            path="projects/ollie/EP01/clips/clip_bad_v1.mp4",
            content="rejected-clip-1",
        )
        neg = add_item(
            ctx,
            dataset_id,
            token=token,
            source_type="render",
            source_id="neg1",
            negative=True,
            caption="Rejected retake kept as a negative eval sample",
        )
        assert neg.status_code == 201, neg.text
        negative_id = neg.json()["id"]
    snap = ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        headers=headers(ctx, token),
    )
    assert snap.status_code == 200, snap.text
    manifest = snap.json()["manifest"]
    return SimpleNamespace(
        dataset_id=dataset_id,
        dataset=ctx.client.get(
            BASE + f"/training/datasets/{dataset_id}", headers=auth(ctx, "trainer")
        ).json(),
        item_id=item.json()["id"],
        negative_id=negative_id,
        manifest=manifest,
        manifest_hash=snap.json()["manifest_hash"],
    )


def job_body(dataset_id: str, **overrides):
    body = {
        "dataset_id": dataset_id,
        "skill_type": "style",
        "skill_name": "Ollie 3D Style LoRA",
        "base_model": "MiniMax-H3-Base-FL2VA",
        "base_checkpoint": "h3-int4-v1.3.safetensors",
        "trainer_adapter": "fake-trainer",
        "config": {
            "rank": 8,
            "alpha": 16,
            "steps": 12,
            "lr": 0.0001,
            "batch": 2,
            "num_ctx": 8192,
            "simulate": {"steps": 3, "checkpoint_every": 1},
        },
        "priority": 5,
    }
    body.update(overrides)
    return body


def create_job(ctx, dataset_id: str, *, token: str = "trainer", key: str | None = None, **overrides):
    return ctx.client.post(
        BASE + "/training/jobs",
        json=job_body(dataset_id, **overrides),
        headers=headers(ctx, token, key),
    )


def make_succeeded_job(ctx, *, token: str = "trainer", **overrides):
    frozen = make_frozen_dataset(ctx, **overrides.pop("dataset_overrides", {}))
    job = create_job(ctx, frozen.dataset_id, token=token, **overrides)
    assert job.status_code == 202, job.text
    payload = job.json()
    assert payload["status"] == "succeeded", payload
    return frozen, payload


def approve_approval(ctx, approval_id: str, *, approve: bool = True):
    action = "approve" if approve else "reject"
    response = ctx.client.post(
        BASE + f"/approvals/{approval_id}/{action}",
        json={"reason": "owner reviewed"},
        headers=auth(ctx, "admin"),
    )
    return response


def events_since(ctx, since: int = 0, token: str = "reader_all"):
    response = ctx.client.get(
        BASE + f"/events?since={since}", headers=auth(ctx, token)
    )
    assert response.status_code == 200, response.text
    items = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            items.append(json.loads(line[len("data: ") :]))
    return items
