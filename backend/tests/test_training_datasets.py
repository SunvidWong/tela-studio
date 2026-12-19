"""Dataset CRUD, approved-source filtering, negatives and immutable snapshots."""

from __future__ import annotations

import json
from pathlib import Path

from test_training_support import (  # noqa: F401
    BASE,
    add_item,
    auth,
    create_dataset,
    ctx,
    dataset_body,
    headers,
    insert_review,
    register_approved,
    register_rejected,
    register_source,
)

from app.training.common import canonical_hash


def test_dataset_create_list_get_and_series_scope(ctx):
    created = create_dataset(ctx)
    assert created.status_code == 201, created.text
    dataset = created.json()
    dataset_id = dataset["id"]
    assert dataset["id"].startswith("ds_")
    assert dataset["kind"] == "style" and dataset["type"] == "style"
    assert dataset["status"] == "draft"
    assert dataset["version"] == 1
    assert dataset["series_id"] == "s1"
    assert dataset["license"] == "internal-owner-approved"
    assert dataset["consent"]["allow_training"] is True
    assert dataset["item_count"] == 0
    assert dataset["manifest"] is None
    assert dataset["created_by"] == "trainer"
    assert dataset["items"] == []

    listed = ctx.client.get(BASE + "/training/datasets", headers=auth(ctx, "reader"))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [dataset_id]

    outsider = ctx.client.get(BASE + "/training/datasets", headers=auth(ctx, "outsider"))
    assert outsider.status_code == 200
    assert outsider.json() == []

    hidden = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}", headers=auth(ctx, "outsider")
    )
    assert hidden.status_code == 403
    assert hidden.json()["code"] == "forbidden"

    fetched = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}", headers=auth(ctx, "trainer_s1")
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == dataset_id


def test_item_eligibility_filters_and_negative_samples(ctx):
    register_approved(
        ctx,
        "render",
        "r1",
        path="projects/ollie/EP01/clips/clip01_v1.mp4",
        content="approved-clip-1",
        caption="Ollie at the beach",
        tags=["ollie"],
    )
    register_rejected(
        ctx,
        "render",
        "neg1",
        path="projects/ollie/EP01/clips/clip_bad_v1.mp4",
        content="rejected-clip-1",
    )
    ctx.adapters.source_lookup.add_pass_flagged("render", "flagged1", content="flagged")
    ctx.adapters.source_lookup.add_redone("render", "redone1", content="redone")
    register_source(ctx, "render", "unapproved1", approved=False, content="unapproved")

    created = create_dataset(ctx)
    assert created.status_code == 201
    dataset_id = created.json()["id"]

    approved = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r1",
        split="train",
        caption="Ollie at the beach",
        tags=["ollie", "beach"],
    )
    assert approved.status_code == 201, approved.text
    item = approved.json()
    assert item["split"] == "train" and item["negative"] is False
    assert item["status"] == "accepted"
    assert len(item["sha256"]) == 64
    assert item["source_review_id"] is None
    assert item["approved_by"] == "trainer"
    assert item["caption"] == "Ollie at the beach"
    assert item["tags"] == ["ollie", "beach"]

    # Approved sources are deduplicated by sha256 even across source ids.
    register_approved(ctx, "render", "r1_copy", content="approved-clip-1")
    dup_content = add_item(
        ctx, dataset_id, source_type="render", source_id="r1_copy"
    )
    assert dup_content.status_code == 409
    assert dup_content.json()["code"] == "duplicate_item"
    dup_same = add_item(ctx, dataset_id, source_type="render", source_id="r1")
    assert dup_same.status_code == 409
    assert dup_same.json()["code"] == "duplicate_item"

    # pass-flagged / redone / unapproved / missing sources are rejected with reasons.
    flagged = add_item(ctx, dataset_id, source_type="render", source_id="flagged1")
    assert flagged.status_code == 422
    flagged_body = flagged.json()
    assert flagged_body["code"] == "source_not_eligible"
    assert "source_pass_flagged" in flagged_body["details"]["reasons"]

    redone = add_item(ctx, dataset_id, source_type="render", source_id="redone1")
    assert redone.status_code == 422
    assert "source_redone" in redone.json()["details"]["reasons"]

    unapproved = add_item(ctx, dataset_id, source_type="render", source_id="unapproved1")
    assert unapproved.status_code == 422
    assert "source_not_approved" in unapproved.json()["details"]["reasons"]

    missing = add_item(ctx, dataset_id, source_type="render", source_id="does_not_exist")
    assert missing.status_code == 422
    assert missing.json()["details"]["reasons"] == ["source_not_found"]

    # Negative sample must come from a rejected source and stays eval-only (val).
    negative_from_approved = add_item(
        ctx, dataset_id, source_type="render", source_id="r1", negative=True
    )
    assert negative_from_approved.status_code in (409, 422)
    register_approved(ctx, "ff", "ff_ok", content="first-frame-ok")
    neg_wrong = add_item(
        ctx, dataset_id, source_type="ff", source_id="ff_ok", negative=True, split="val"
    )
    assert neg_wrong.status_code == 422
    assert "source_not_rejected" in neg_wrong.json()["details"]["reasons"]

    negative = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="neg1",
        negative=True,
        caption="Rejected take used as negative eval sample",
        tags=["negative"],
    )
    assert negative.status_code == 201, negative.text
    neg = negative.json()
    assert neg["split"] == "val"
    assert neg["negative"] is True
    assert neg["status"] == "eval_only"

    register_rejected(ctx, "render", "neg2", content="rejected-2")
    neg_train = add_item(
        ctx, dataset_id, source_type="render", source_id="neg2", negative=True, split="train"
    )
    assert neg_train.status_code == 422
    assert neg_train.json()["code"] == "negative_cannot_train"

    fetched = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}", headers=auth(ctx, "trainer")
    )
    assert fetched.status_code == 200
    view = fetched.json()
    assert view["item_count"] == 2
    assert view["train_count"] == 1
    assert view["val_count"] == 1
    assert view["negative_count"] == 1
    assert view["train_count"] + view["val_count"] == view["item_count"]
    assert all(
        not (entry["negative"] and entry["split"] == "train") for entry in view["items"]
    )


def test_source_review_id_validation(ctx):
    insert_review(ctx, "rv_pass", verdict="pass")
    insert_review(ctx, "rv_flagged", verdict="pass-flagged", tags=["pass-flagged"])
    insert_review(ctx, "rv_fail", verdict="fail", tags=["bad_character"])
    insert_review(ctx, "rv_fail_neg", verdict="fail")

    created = create_dataset(ctx)
    assert created.status_code == 201
    dataset_id = created.json()["id"]

    register_approved(ctx, "render", "r_rev_ok", content="rev-ok")
    ok = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_rev_ok",
        source_review_id="rv_pass",
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["source_review_id"] == "rv_pass"

    register_approved(ctx, "render", "r_rev_flagged", content="rev-flagged")
    flagged = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_rev_flagged",
        source_review_id="rv_flagged",
    )
    assert flagged.status_code == 422
    assert "source_review_pass_flagged" in flagged.json()["details"]["reasons"]

    register_approved(ctx, "render", "r_rev_fail", content="rev-fail")
    failed = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_rev_fail",
        source_review_id="rv_fail",
    )
    assert failed.status_code == 422
    assert "source_review_rejected" in failed.json()["details"]["reasons"]

    register_approved(ctx, "render", "r_rev_missing", content="rev-missing")
    missing = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_rev_missing",
        source_review_id="rv_missing",
    )
    assert missing.status_code == 422
    assert "source_review_not_found" in missing.json()["details"]["reasons"]

    register_rejected(ctx, "render", "r_neg_rev", content="neg-rev")
    neg = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_neg_rev",
        negative=True,
        source_review_id="rv_fail_neg",
    )
    assert neg.status_code == 201, neg.text
    assert neg.json()["split"] == "val" and neg.json()["negative"] is True

    register_rejected(ctx, "render", "r_neg_pass", content="neg-pass")
    neg_bad = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="r_neg_pass",
        negative=True,
        source_review_id="rv_pass",
    )
    assert neg_bad.status_code == 422
    assert "source_review_not_rejected" in neg_bad.json()["details"]["reasons"]


def test_snapshot_is_immutable_with_manifest_hash_and_export_manifest(ctx):
    register_approved(
        ctx,
        "render",
        "clip1",
        path="projects/ollie/EP01/clips/clip01_v1.mp4",
        content="snapshot-clip-1",
        caption="Ollie on the beach",
    )
    register_rejected(ctx, "render", "neg1", content="snapshot-neg-1")
    insert_review(ctx, "rv_snap", verdict="pass")

    created = create_dataset(ctx)
    dataset_id = created.json()["id"]
    assert add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="clip1",
        source_review_id="rv_snap",
        split="train",
    ).status_code == 201
    negative = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="neg1",
        negative=True,
        caption="negative eval sample",
    )
    assert negative.status_code == 201
    negative_id = negative.json()["id"]

    before_freeze = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}/manifest", headers=auth(ctx, "trainer")
    )
    assert before_freeze.status_code == 409
    assert before_freeze.json()["code"] == "dataset_not_frozen"

    stale = ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        json={"expected_version": 1},
        headers=headers(ctx, "trainer"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"

    snap = ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        json={"expected_version": 3},
        headers=headers(ctx, "trainer", "snap-1"),
    )
    assert snap.status_code == 200, snap.text
    body = snap.json()
    manifest = body["manifest"]
    assert body["status"] == "frozen"
    assert body["dataset_id"] == dataset_id
    assert body["manifest_hash"] == manifest["manifest_hash"]
    assert len(body["manifest_hash"]) == 64
    assert manifest["license"] == "internal-owner-approved"
    assert manifest["consent"]["allow_training"] is True
    assert manifest["item_count"] == 2
    assert manifest["train_count"] == 1
    assert manifest["val_count"] == 1
    assert manifest["negative_count"] == 1
    assert negative_id not in manifest["splits"]["train"]
    assert negative_id in manifest["splits"]["val"]
    assert manifest["negative_item_ids"] == [negative_id]
    assert manifest["source_policy"]["approved_only"] is True
    assert any(item["source_review_id"] == "rv_snap" for item in manifest["items"])
    assert all(len(item["sha256"]) == 64 for item in manifest["items"])
    recomputed = canonical_hash(
        {key: value for key, value in manifest.items() if key != "manifest_hash"}
    )
    assert recomputed == manifest["manifest_hash"]

    manifest_path = Path(body["manifest_path"])
    assert manifest_path.is_file()
    assert json.loads(manifest_path.read_text(encoding="utf8")) == manifest

    # Repeating snapshot is idempotent and returns the same frozen manifest.
    again = ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        headers=headers(ctx, "trainer"),
    )
    assert again.status_code == 200
    assert again.json()["manifest_hash"] == body["manifest_hash"]

    # Items cannot be changed after freezing (409).
    late = add_item(ctx, dataset_id, source_type="render", source_id="other")
    assert late.status_code == 409
    assert late.json()["code"] == "dataset_frozen"

    manifest_resp = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}/manifest", headers=auth(ctx, "trainer")
    )
    assert manifest_resp.status_code == 200
    assert manifest_resp.json() == manifest
    export_manifest = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}/export-manifest",
        headers=auth(ctx, "trainer"),
    )
    assert export_manifest.status_code == 200
    assert export_manifest.json()["manifest_hash"] == manifest["manifest_hash"]
    # The manifest requires train scope (read-only token is refused).
    denied = ctx.client.get(
        BASE + f"/training/datasets/{dataset_id}/manifest", headers=auth(ctx, "reader")
    )
    assert denied.status_code == 403
    # No secret-looking fields are present in the manifest.
    text = json.dumps(manifest, ensure_ascii=False).lower()
    for marker in ("github_token", "api_key", "bearer ", "secret"):
        assert marker not in text


def test_snapshot_empty_dataset_and_idempotent_dataset_create(ctx):
    empty = create_dataset(ctx, key="ds-key-1")
    assert empty.status_code == 201
    dataset_id = empty.json()["id"]
    snap = ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        headers=headers(ctx, "trainer"),
    )
    assert snap.status_code == 409
    assert snap.json()["code"] == "dataset_empty"

    replay = create_dataset(ctx, key="ds-key-1")
    assert replay.status_code == 201
    assert replay.json() == empty.json()

    conflict = create_dataset(ctx, key="ds-key-1", name="Different dataset name")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


def test_default_db_source_lookup_uses_core_render_and_review(ctx):
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO render(id,version,path,status) VALUES(?,?,?,?)",
            ("r_core_ok", 1, "projects/ollie/EP03/clips/clip01_v1.mp4", "succeeded"),
        )
        db.execute(
            "INSERT INTO render(id,version,path,status) VALUES(?,?,?,?)",
            ("r_core_bad", 2, "projects/ollie/EP03/clips/clip_bad_v2.mp4", "succeeded"),
        )
        db.execute(
            "INSERT INTO render(id,version,path,status) VALUES(?,?,?,?)",
            ("r_core_pending", 1, "projects/ollie/EP03/clips/clip02_v1.mp4", "succeeded"),
        )
    insert_review(
        ctx, "rv_core_ok", verdict="pass", subject_type="render", subject_id="r_core_ok"
    )
    insert_review(
        ctx, "rv_core_bad", verdict="fail", subject_type="render", subject_id="r_core_bad"
    )
    created = create_dataset(ctx)
    dataset_id = created.json()["id"]

    ok = add_item(ctx, dataset_id, source_type="render", source_id="r_core_ok")
    assert ok.status_code == 201, ok.text
    assert ok.json()["path"] == "projects/ollie/EP03/clips/clip01_v1.mp4"
    assert ok.json()["source_review_id"] == "rv_core_ok"
    assert len(ok.json()["sha256"]) == 64

    bad = add_item(ctx, dataset_id, source_type="render", source_id="r_core_bad")
    assert bad.status_code == 422
    reasons = bad.json()["details"]["reasons"]
    assert "source_redone" in reasons or "source_review_rejected" in reasons

    pending = add_item(ctx, dataset_id, source_type="render", source_id="r_core_pending")
    assert pending.status_code == 422
    assert "source_not_approved" in pending.json()["details"]["reasons"]
