"""Server-side A/B blind review sessions: create, next, vote, aggregate."""

from __future__ import annotations

import json
from pathlib import Path

from test_training_support import (  # noqa: F401
    BASE,
    auth,
    ctx,
    headers,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _png(root: Path, relative: str, tag: str) -> str:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG_MAGIC + tag.encode("utf8"))
    return relative


def _pairs(ctx, count: int = 3):
    pairs = []
    for index in range(count):
        base = _png(ctx.tmp_path, f"blind/base_{index}.png", f"base-{index}")
        candidate = _png(
            ctx.tmp_path, f"blind/candidate_{index}.png", f"cand-{index}"
        )
        pairs.append(
            {
                "id": f"sample_{index}",
                "prompt": f"Ollie sample prompt {index}",
                "base_image": base,
                "candidate_image": candidate,
            }
        )
    return pairs


def _create_session(ctx, pairs, *, token="trainer", key=None, **overrides):
    body = {
        "title": "Ollie A/B blind review",
        "series_id": "s1",
        "pairs": pairs,
    }
    body.update(overrides)
    return ctx.client.post(
        BASE + "/training/blind-reviews",
        json=body,
        headers=headers(ctx, token, key),
    )


def test_blind_review_create_next_image_vote_and_aggregate(ctx):
    pairs = _pairs(ctx, 3)
    created = _create_session(ctx, pairs, key="br-create-1")
    assert created.status_code == 201, created.text
    session = created.json()
    session_id = session["id"]
    assert session_id.startswith("brs_")
    assert session["status"] == "open"
    assert session["item_count"] == 3
    assert session["created_by"] == "trainer"
    assert "salt" not in session
    assert session["salt_present"] is True
    assert "mapping" in session["warning"]
    assert len(session["items"]) == 3
    # Organizer sees the hidden mapping but the secret salt is never returned.
    item_by_pair = {item["pair_id"]: item for item in session["items"]}
    assert set(item_by_pair) == {"sample_0", "sample_1", "sample_2"}
    assert all(isinstance(item["a_is_candidate"], bool) for item in session["items"])
    assert session["votes"] == []

    # Reviewers see one unvoted item with opaque A/B image URLs and no mapping.
    reviewer = auth(ctx, "reviewer")
    first = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["done"] is False
    assert first_body["progress"] == {"total": 3, "answered": 0, "remaining": 3}
    item = first_body["item"]
    assert item["id"].startswith("bri_")
    assert item["prompt"] == "Ollie sample prompt 0"
    assert item["number"] == 1
    assert item["a_url"].endswith(f"/items/{item['id']}/image/a")
    assert item["b_url"].endswith(f"/items/{item['id']}/image/b")
    serialized = json.dumps(item).lower()
    assert "a_is_candidate" not in serialized
    assert "base_image" not in serialized
    assert "candidate_image" not in serialized
    assert "candidate" not in serialized
    assert "salt" not in serialized
    assert len(first_body["item"]) == 5

    # Fetching A/B returns the correct image bytes according to the hidden map.
    organizer_item = next(
        entry for entry in session["items"] if entry["id"] == item["id"]
    )
    a_resp = ctx.client.get(BASE + item["a_url"].removeprefix("/api/v1"), headers=reviewer)
    b_resp = ctx.client.get(BASE + item["b_url"].removeprefix("/api/v1"), headers=reviewer)
    assert a_resp.status_code == 200, a_resp.text
    assert b_resp.status_code == 200, b_resp.text
    assert a_resp.headers["content-type"].startswith("image/png")
    assert a_resp.headers["cache-control"] == "no-store"
    assert "content-disposition" not in a_resp.headers
    base_bytes = (ctx.tmp_path / organizer_item["base_image"]).read_bytes()
    cand_bytes = (ctx.tmp_path / organizer_item["candidate_image"]).read_bytes()
    if organizer_item["a_is_candidate"]:
        assert a_resp.content == cand_bytes
        assert b_resp.content == base_bytes
    else:
        assert a_resp.content == base_bytes
        assert b_resp.content == cand_bytes
    assert b"base_" not in a_resp.headers.get("content-disposition", "").encode()

    # Before voting, next returns the same item again.
    still_first = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
    ).json()
    assert still_first["item"]["id"] == item["id"]

    # Vote on all items as the reviewer.
    votes = ["a", "b", "tie"]
    item_ids = []
    for index, vote in enumerate(votes):
        current = ctx.client.post(
            BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
        ).json()
        assert current["done"] is False
        current_item = current["item"]
        item_ids.append(current_item["id"])
        submitted = ctx.client.post(
            BASE + f"/training/blind-reviews/{session_id}/votes",
            json={"item_id": current_item["id"], "vote": vote},
            headers=headers(ctx, "reviewer", f"vote-{index}"),
        )
        assert submitted.status_code == 200, submitted.text
        submitted_body = submitted.json()
        assert submitted_body["recorded"] is True
        assert submitted_body["updated"] is False
        assert submitted_body["vote"] == vote
        assert submitted_body["progress"] == {
            "total": 3,
            "answered": index + 1,
            "remaining": 2 - index,
        }
        # Vote responses never reveal the mapping.
        assert "a_is_candidate" not in json.dumps(submitted_body)
        assert "candidate" not in json.dumps(submitted_body).lower()
    # Updating an existing vote is idempotent-ish and marks updated=true.
    update = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item_ids[0], "vote": "a"},
        headers=headers(ctx, "reviewer", "vote-0-update"),
    )
    assert update.status_code == 200, update.text
    assert update.json()["updated"] is True
    assert update.json()["progress"]["answered"] == 3

    done = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
    ).json()
    assert done["done"] is True
    assert done["item"] is None
    assert done["progress"] == {"total": 3, "answered": 3, "remaining": 0}

    # A second reviewer (admin token also carries train) can vote the same set.
    second_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item_ids[0], "vote": "b"},
        headers=auth(ctx, "admin"),
    )
    assert second_vote.status_code == 200, second_vote.text
    assert second_vote.json()["progress"]["answered"] == 1

    aggregate_resp = ctx.client.get(
        BASE + f"/training/blind-reviews/{session_id}/aggregate",
        headers=auth(ctx, "trainer"),
    )
    assert aggregate_resp.status_code == 200, aggregate_resp.text
    summary = aggregate_resp.json()
    assert summary["mapping_source"] == "server_salt"
    assert summary["items_total"] == 3
    assert summary["items_voted"] == 3
    assert summary["votes_received"] == 4
    assert summary["reviewer_count"] == 2
    assert summary["completed"] is True
    assert summary["counts"] == {"a": 1, "b": 2, "tie": 1, "both_bad": 0, "skip": 0}
    assert summary["both_bad"] == 0 and summary["skipped"] == 0
    assert summary["decided"] == 4
    assert summary["scored"] == 4
    # Compute expected wins from the organizer mapping and the submitted votes.
    mapping = {entry["id"]: entry["a_is_candidate"] for entry in session["items"]}
    expected_candidate = 0
    expected_base = 0
    for item_id, vote, _reviewer_id in (
        (item_ids[0], "a", "reviewer"),
        (item_ids[1], "b", "reviewer"),
        (item_ids[2], "tie", "reviewer"),
        (item_ids[0], "b", "admin"),
    ):
        if vote == "tie":
            continue
        voted_a = vote == "a"
        if voted_a == mapping[item_id]:
            expected_candidate += 1
        else:
            expected_base += 1
    assert summary["candidate_wins"] == expected_candidate
    assert summary["base_wins"] == expected_base
    assert summary["ties"] == 1
    assert summary["candidate_win_rate"] == round(expected_candidate / 4, 4)
    assert summary["base_win_rate"] == round(expected_base / 4, 4)
    assert summary["tie_rate"] == 0.25
    assert summary["preference_score"] == round(
        (expected_candidate + 0.5) / 4, 4
    )
    expected_conclusion = (
        "candidate"
        if summary["preference_score"] > 0.5
        else "base"
        if summary["preference_score"] < 0.5
        else "tie"
    )
    assert summary["conclusion"] == expected_conclusion
    assert len(summary["per_item"]) == 3
    assert len(summary["by_reviewer"]) == 2
    assert {item["reviewer"] for item in summary["reviewers"]} == {"admin", "reviewer"}
    reviewer_votes = {item["reviewer"]: item["votes"] for item in summary["reviewers"]}
    assert reviewer_votes == {"admin": 1, "reviewer": 3}

    # Organizer view includes mapping and votes; reviewer-facing endpoints do not.
    organizer = ctx.client.get(
        BASE + f"/training/blind-reviews/{session_id}", headers=auth(ctx, "trainer")
    )
    assert organizer.status_code == 200
    assert len(organizer.json()["votes"]) == 4
    assert len(organizer.json()["items"]) == 3

    # Close the session; further next/vote calls are rejected.
    closed = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/close",
        headers=headers(ctx, "trainer", "close-1"),
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["closed"] is True
    assert closed.json()["already_closed"] is False
    closed_again = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/close",
        headers=headers(ctx, "trainer", "close-2"),
    )
    assert closed_again.status_code == 200
    assert closed_again.json()["already_closed"] is True
    after_close = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
    )
    assert after_close.status_code == 409
    assert after_close.json()["code"] == "blind_review_closed"
    vote_after_close = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item_ids[0], "vote": "a"},
        headers=reviewer,
    )
    assert vote_after_close.status_code == 409
    assert vote_after_close.json()["code"] == "blind_review_closed"


def test_blind_review_permissions_and_scoping(ctx):
    pairs = _pairs(ctx, 2)
    created = _create_session(ctx, pairs)
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    # Reviewer cannot manage sessions or see the organizer mapping.
    for method, path, body in (
        ("get", f"/training/blind-reviews/{session_id}", None),
        ("get", f"/training/blind-reviews/{session_id}/aggregate", None),
        ("post", f"/training/blind-reviews/{session_id}/close", None),
        (
            "post",
            "/training/blind-reviews",
            {"title": "Nope", "pairs": pairs},
        ),
    ):
        if body is None:
            response = getattr(ctx.client, method)(
                BASE + path, headers=auth(ctx, "reviewer")
            )
        else:
            response = getattr(ctx.client, method)(
                BASE + path, json=body, headers=auth(ctx, "reviewer")
            )
        assert response.status_code == 403, (path, response.text)
    # Reader (no review/train scope) cannot claim or vote.
    item = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "reviewer"),
    ).json()["item"]
    reader_next = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "reader"),
    )
    assert reader_next.status_code == 403
    reader_image = ctx.client.get(BASE + item["a_url"].removeprefix("/api/v1"), headers=auth(ctx, "reader"))
    assert reader_image.status_code == 403
    reader_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "reader"),
    )
    assert reader_vote.status_code == 403

    # Series-scoped tokens: session on s1 is invisible to s2.
    scoped = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "outsider"),
    )
    assert scoped.status_code == 403
    scoped_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "outsider"),
    )
    assert scoped_vote.status_code == 403
    # trainer_s1 (train scope, series s1) can create and manage on s1.
    s1_created = _create_session(ctx, pairs[:1], token="trainer_s1")
    assert s1_created.status_code == 201, s1_created.text
    # s2 session cannot be created by trainer_s1 through series_id, and job/skill
    # lookups are checked.
    wrong_series = _create_session(
        ctx, pairs[:1], token="trainer_s1", series_id="s2"
    )
    assert wrong_series.status_code == 403
    missing_job = _create_session(ctx, pairs[:1], job_id="job_missing")
    assert missing_job.status_code == 404
    missing_skill = _create_session(ctx, pairs[:1], skill_id="skill_missing")
    assert missing_skill.status_code == 404

    # Invalid vote choices/item ids/unknown sessions.
    bad_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "maybe"},
        headers=auth(ctx, "reviewer"),
    )
    assert bad_vote.status_code == 422
    unknown_item = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": "bri_missing", "vote": "a"},
        headers=auth(ctx, "reviewer"),
    )
    assert unknown_item.status_code == 404
    unknown_session = ctx.client.post(
        BASE + "/training/blind-reviews/brs_missing/next",
        headers=auth(ctx, "reviewer"),
    )
    assert unknown_session.status_code == 404
    bad_image_side = ctx.client.get(
        BASE + item["a_url"].removeprefix("/api/v1").rsplit("/", 1)[0] + "/c",
        headers=auth(ctx, "reviewer"),
    )
    assert bad_image_side.status_code == 422 or bad_image_side.status_code == 404


def test_blind_review_rejects_duplicate_or_invalid_images(ctx):
    good = _pairs(ctx, 1)[0]
    # Identical bytes within a pair.
    same = _png(ctx.tmp_path, "blind/same.png", "same")
    pair_same = dict(good, base_image=same, candidate_image=same)
    resp = _create_session(ctx, [pair_same])
    assert resp.status_code == 422, resp.text
    assert resp.json()["details"]["reason"] == "identical_base_and_candidate"

    # Duplicate bytes across different pairs.
    shared = _png(ctx.tmp_path, "blind/shared.png", "shared")
    pair_a = dict(good, base_image=shared, candidate_image=good["candidate_image"])
    pair_b = dict(
        good,
        id="sample_1",
        base_image=shared,
        candidate_image=_png(ctx.tmp_path, "blind/cand_b.png", "cand-b"),
    )
    dup = _create_session(ctx, [pair_a, pair_b])
    assert dup.status_code == 422, dup.text
    assert dup.json()["details"]["reason"] == "duplicate_image_content"

    # Missing file, unsupported extension/magic, outside data_root.
    missing = dict(good, base_image="blind/missing.png")
    resp = _create_session(ctx, [missing])
    assert resp.status_code == 422
    assert resp.json()["details"]["reason"] == "image_not_found"
    _png(ctx.tmp_path, "blind/fake.png", "fake")
    (ctx.tmp_path / "blind/not-really.png").write_bytes(b"not a png")
    bad_magic = dict(good, base_image="blind/not-really.png")
    resp = _create_session(ctx, [bad_magic])
    assert resp.status_code == 422
    assert resp.json()["details"]["reason"] == "image_magic_mismatch"
    outside = dict(good, base_image=str(ctx.tmp_path.parent / "outside.png"))
    (ctx.tmp_path.parent / "outside.png").write_bytes(PNG_MAGIC + b"outside")
    resp = _create_session(ctx, [outside])
    assert resp.status_code == 422
    assert resp.json()["details"]["reason"] == "invalid_path"

    # Duplicate pair ids and empty pairs rejected by schema.
    dup_ids = _create_session(ctx, [good, dict(good)])
    assert dup_ids.status_code == 422
    empty = _create_session(ctx, [])
    assert empty.status_code == 422
    # Unknown extra fields forbidden.
    bad_field = _create_session(ctx, [good], extra_field=1)
    assert bad_field.status_code == 422


def test_blind_review_aggregate_empty_session(ctx):
    created = _create_session(ctx, _pairs(ctx, 2))
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    summary = ctx.client.get(
        BASE + f"/training/blind-reviews/{session_id}/aggregate",
        headers=auth(ctx, "trainer"),
    )
    assert summary.status_code == 200
    body = summary.json()
    assert body["votes_received"] == 0
    assert body["scored"] == 0
    assert body["candidate_win_rate"] is None
    assert body["preference_score"] is None
    assert body["conclusion"] == "undecided"
    assert body["completed"] is False
    assert body["counts"] == {"a": 0, "b": 0, "tie": 0, "both_bad": 0, "skip": 0}
