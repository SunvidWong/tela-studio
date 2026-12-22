"""Server-side A/B blind review sessions: create, next, vote, aggregate."""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from pathlib import Path

from test_training_support import (  # noqa: F401
    BASE,
    auth,
    ctx,
    headers,
)

from app.core.auth import provision
from app.training.image_sanitize import (
    sanitize_image_bytes,
    sanitize_jpeg,
    sanitize_png,
    sanitize_webp,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _png_bytes(tag: str, *, text: dict[str, str] | None = None) -> bytes:
    rgb = hashlib.sha256(tag.encode("utf8")).digest()[:3]
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00" + rgb)
    pieces = [PNG_MAGIC, _chunk(b"IHDR", ihdr)]
    for key, value in (text or {}).items():
        pieces.append(_chunk(b"tEXt", key.encode() + b"\x00" + value.encode()))
    pieces.extend([_chunk(b"IDAT", idat), _chunk(b"IEND", b"")])
    return b"".join(pieces)


def _png(
    root: Path,
    relative: str,
    tag: str,
    *,
    text: dict[str, str] | None = None,
) -> str:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png_bytes(tag, text=text))
    return relative


def _jpeg_with_exif(secret: str) -> bytes:
    app1_payload = b"Exif\x00\x00" + secret.encode()
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    dqt = b"\xff\xdb" + struct.pack(">H", 5) + b"\x00\x01\x02"
    sos = b"\xff\xda" + struct.pack(">H", 4) + b"\x01\x02"
    return b"\xff\xd8" + app1 + dqt + sos + b"scanbytes" + b"\xff\xd9"


def _webp_with_exif(secret: str) -> bytes:
    vp8x = bytes([0x2C]) + b"\x00\x00\x00" + b"\x00\x00\x00" + b"\x00\x00\x00"
    vp8 = b"\x00" * 10
    exif = secret.encode()
    chunks = [
        (b"VP8X", vp8x),
        (b"EXIF", exif),
        (b"C2PA", secret.encode()),
        (b"VP8 ", vp8),
    ]
    body = bytearray(b"WEBP")
    for fourcc, payload in chunks:
        body.extend(fourcc)
        body.extend(struct.pack("<I", len(payload)))
        body.extend(payload)
        if len(payload) & 1:
            body.append(0)
    return b"RIFF" + struct.pack("<I", len(body)) + bytes(body)


def _add_token(ctx, name: str, scopes, *, series=None, agent: str | None = None):
    with ctx.app.state.db.write() as db:
        provision(
            db,
            agent or name,
            scopes,
            lambda token: ctx.tokens.__setitem__(name, token),
            series=series,
            rate_limit=100_000,
            daily_write_limit=100_000,
        )


def _pairs(ctx, count: int = 3, *, text: dict[str, str] | None = None):
    pairs = []
    for index in range(count):
        base = _png(ctx.tmp_path, f"blind/base_{index}.png", f"base-{index}", text=text)
        candidate = _png(
            ctx.tmp_path,
            f"blind/candidate_{index}.png",
            f"cand-{index}",
            text=text,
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
    a_resp = ctx.client.get(
        BASE + item["a_url"].removeprefix("/api/v1"), headers=reviewer
    )
    b_resp = ctx.client.get(
        BASE + item["b_url"].removeprefix("/api/v1"), headers=reviewer
    )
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
        assert "a_is_candidate" not in json.dumps(submitted_body)
        assert "candidate" not in json.dumps(submitted_body).lower()
    # Updating an existing vote marks updated=true.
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

    # Event stream records votes without the raw A/B choice.
    with ctx.app.state.db.connect() as db:
        vote_events = db.execute(
            "SELECT payload_json FROM event WHERE type='training.blind_review.vote'"
        ).fetchall()
    assert vote_events
    for row in vote_events:
        payload = json.loads(row["payload_json"])
        assert "vote" not in payload
        assert payload["session_id"] == session_id

    # A second pure-review token can vote the same set.
    _add_token(ctx, "reviewer2", ["review", "read"])
    second_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item_ids[0], "vote": "b"},
        headers=auth(ctx, "reviewer2"),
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
    assert summary["votes_total"] == 4
    assert summary["unblinded_count"] == 0
    assert summary["reviewer_count"] == 2
    assert summary["completed"] is True
    assert summary["counts"] == {"a": 1, "b": 2, "tie": 1, "both_bad": 0, "skip": 0}
    assert summary["both_bad"] == 0 and summary["skipped"] == 0
    assert summary["decided"] == 4
    assert summary["scored"] == 4
    mapping = {entry["id"]: entry["a_is_candidate"] for entry in session["items"]}
    expected_candidate = 0
    expected_base = 0
    for item_id, vote in (
        (item_ids[0], "a"),
        (item_ids[1], "b"),
        (item_ids[2], "tie"),
        (item_ids[0], "b"),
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
    assert summary["preference_score"] == round((expected_candidate + 0.5) / 4, 4)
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
    assert {item["reviewer"] for item in summary["reviewers"]} == {
        "reviewer",
        "reviewer2",
    }
    reviewer_votes = {item["reviewer"]: item["votes"] for item in summary["reviewers"]}
    assert reviewer_votes == {"reviewer": 3, "reviewer2": 1}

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


def test_blind_review_permissions_and_blind_role_separation(ctx):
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
    reader_image = ctx.client.get(
        BASE + item["a_url"].removeprefix("/api/v1"), headers=auth(ctx, "reader")
    )
    assert reader_image.status_code == 403
    reader_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "reader"),
    )
    assert reader_vote.status_code == 403

    # Organizer/mapping-capable tokens cannot act as blind reviewers.
    _add_token(ctx, "combo_trainer_reviewer", ["train", "review", "read"])
    combo_next = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "combo_trainer_reviewer"),
    )
    assert combo_next.status_code == 403
    assert combo_next.json()["details"]["reason"] == "organizer_scopes_cannot_vote"
    combo_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "combo_trainer_reviewer"),
    )
    assert combo_vote.status_code == 403
    assert combo_vote.json()["details"]["reason"] == "organizer_scopes_cannot_vote"
    admin_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "admin"),
    )
    assert admin_vote.status_code == 403
    admin_image = ctx.client.get(
        BASE + item["a_url"].removeprefix("/api/v1"), headers=auth(ctx, "admin")
    )
    assert admin_image.status_code == 403
    # A different token that merely shares the creator's agent name may vote
    # (identity is checked by api_key id, not agent name).
    _add_token(ctx, "creator_reviewer", ["review", "read"], agent="trainer")
    creator_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "creator_reviewer"),
    )
    assert creator_vote.status_code == 200, creator_vote.text
    # The exact creator key id is still rejected even if its scopes later
    # become review-only.
    _add_token(ctx, "same_id_creator", ["train", "read"], agent="same-id-creator")
    same_id_session = _create_session(ctx, pairs[:1], token="same_id_creator")
    assert same_id_session.status_code == 201, same_id_session.text
    same_id_session_id = same_id_session.json()["id"]
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE api_key SET scopes=? WHERE agent_name=?",
            (json.dumps(["review", "read"]), "same-id-creator"),
        )
    same_id_next = ctx.client.post(
        BASE + f"/training/blind-reviews/{same_id_session_id}/next",
        headers=auth(ctx, "same_id_creator"),
    )
    assert same_id_next.status_code == 403, same_id_next.text
    assert same_id_next.json()["details"]["reason"] == "session_creator_cannot_vote"
    # Legacy sessions with no created_by_id fall back to the agent name.
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE blind_review_session SET created_by_id=NULL WHERE id=?",
            (same_id_session_id,),
        )
    legacy_next = ctx.client.post(
        BASE + f"/training/blind-reviews/{same_id_session_id}/next",
        headers=auth(ctx, "same_id_creator"),
    )
    assert legacy_next.status_code == 403, legacy_next.text
    assert legacy_next.json()["details"]["reason"] == "session_creator_cannot_vote"

    # Series-scoped tokens: session on s1 is invisible to s2.
    scoped = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "outsider"),
    )
    assert scoped.status_code == 403
    _add_token(ctx, "outsider_reviewer", ["review", "read"], series=["s2"])
    scoped_reviewer = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "outsider_reviewer"),
    )
    assert scoped_reviewer.status_code == 403
    scoped_vote = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/votes",
        json={"item_id": item["id"], "vote": "a"},
        headers=auth(ctx, "outsider_reviewer"),
    )
    assert scoped_vote.status_code == 403
    # trainer_s1 (train scope, series s1) can create and manage on s1.
    s1_created = _create_session(ctx, pairs[:1], token="trainer_s1")
    assert s1_created.status_code == 201, s1_created.text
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
    assert bad_image_side.status_code in (404, 422)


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
    (ctx.tmp_path / "blind/not-really.png").write_bytes(b"not a png")
    bad_magic = dict(good, base_image="blind/not-really.png")
    resp = _create_session(ctx, [bad_magic])
    assert resp.status_code == 422
    assert resp.json()["details"]["reason"] == "image_magic_mismatch"
    outside = dict(good, base_image=str(ctx.tmp_path.parent / "outside.png"))
    (ctx.tmp_path.parent / "outside.png").write_bytes(_png_bytes("outside"))
    resp = _create_session(ctx, [outside])
    assert resp.status_code == 422
    assert resp.json()["details"]["reason"] == "invalid_path"

    # Duplicate pair ids and empty pairs rejected by schema.
    dup_ids = _create_session(ctx, [good, dict(good)])
    assert dup_ids.status_code == 422
    empty = _create_session(ctx, [])
    assert empty.status_code == 422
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
    assert body["votes_total"] == 0
    assert body["unblinded_count"] == 0
    assert body["scored"] == 0
    assert body["candidate_win_rate"] is None
    assert body["preference_score"] is None
    assert body["conclusion"] == "undecided"
    assert body["completed"] is False
    assert body["counts"] == {"a": 0, "b": 0, "tie": 0, "both_bad": 0, "skip": 0}


def test_blind_review_strips_image_metadata_before_serving(ctx):
    secret = "candidate-LoRA-7f3a-secret-prompt"
    pairs = _pairs(
        ctx,
        1,
        text={
            "parameters": f"3dsrx lora:{secret} steps:30 prompt:ollie",
            "workflow": f"candidate workflow {secret}",
        },
    )
    created = _create_session(ctx, pairs)
    assert created.status_code == 201, created.text
    session = created.json()
    session_id = session["id"]
    item = ctx.client.post(
        BASE + f"/training/blind-reviews/{session_id}/next",
        headers=auth(ctx, "reviewer"),
    ).json()["item"]
    organizer_item = session["items"][0]
    a_resp = ctx.client.get(
        BASE + item["a_url"].removeprefix("/api/v1"), headers=auth(ctx, "reviewer")
    )
    b_resp = ctx.client.get(
        BASE + item["b_url"].removeprefix("/api/v1"), headers=auth(ctx, "reviewer")
    )
    assert a_resp.status_code == 200 and b_resp.status_code == 200
    for response in (a_resp, b_resp):
        assert b"tEXt" not in response.content
        assert secret.encode() not in response.content
        assert response.content.startswith(PNG_MAGIC)
        assert b"IHDR" in response.content and b"IDAT" in response.content
    expected_base = sanitize_png(
        (ctx.tmp_path / organizer_item["base_image"]).read_bytes()
    )
    expected_candidate = sanitize_png(
        (ctx.tmp_path / organizer_item["candidate_image"]).read_bytes()
    )
    if organizer_item["a_is_candidate"]:
        assert a_resp.content == expected_candidate
        assert b_resp.content == expected_base
    else:
        assert a_resp.content == expected_base
        assert b_resp.content == expected_candidate
    original_a = (
        ctx.tmp_path
        / (
            organizer_item["candidate_image"]
            if organizer_item["a_is_candidate"]
            else organizer_item["base_image"]
        )
    ).read_bytes()
    assert len(a_resp.content) < len(original_a)

    # JPEG EXIF / APPn and COM segments are stripped; scan data is preserved.
    jpeg = _jpeg_with_exif(secret)
    clean_jpeg = sanitize_jpeg(jpeg)
    assert clean_jpeg.startswith(b"\xff\xd8")
    assert b"\xff\xe1" not in clean_jpeg
    assert secret.encode() not in clean_jpeg
    assert b"scanbytes" in clean_jpeg
    assert clean_jpeg.endswith(b"\xff\xd9")
    # N1: bytes appended after EOI (even with a fake EOI marker) are dropped.
    trailer = b"TRAILER-" + secret.encode() + b"\xff\xd9" + b"more-trailing"
    clean_trailer = sanitize_jpeg(jpeg + trailer)
    assert clean_trailer == clean_jpeg
    assert b"TRAILER" not in clean_trailer
    assert b"more-trailing" not in clean_trailer
    assert secret.encode() not in clean_trailer
    # True marker whitelist: JPGn (FF F5) and other unknown/reserved segments
    # are dropped; DHT/DQT/SOF/SOS segments are retained.
    dqt = b"\xff\xdb" + struct.pack(">H", 5) + b"\x00\x01\x02"
    sos = b"\xff\xda" + struct.pack(">H", 4) + b"\x01\x02"
    dht = b"\xff\xc4" + struct.pack(">H", 4) + b"\x01\x02"
    jpg5_payload = b"LEAK-JPG5"
    jpg5 = b"\xff\xf5" + struct.pack(">H", len(jpg5_payload) + 2) + jpg5_payload
    sof0 = b"\xff\xc0" + struct.pack(">H", 11) + b"\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    whitelist_src = b"\xff\xd8" + sof0 + dht + jpg5 + dqt + sos + b"scan" + b"\xff\xd9"
    whitelisted = sanitize_jpeg(whitelist_src)
    assert b"LEAK-JPG5" not in whitelisted
    assert b"\xff\xf5" not in whitelisted
    assert b"\xff\xc0" in whitelisted and b"\xff\xc4" in whitelisted
    assert b"\xff\xdb" in whitelisted and b"\xff\xda" in whitelisted
    # Progressive/multi-scan JPEGs keep later scans but still stop at EOI.
    multi = (
        b"\xff\xd8"
        + dqt
        + sos
        + b"firstscan"
        + b"\xff\xd0"
        + b"still-scan"
        + dqt
        + sos
        + b"secondscan"
        + b"\xff\xd9"
        + b"after"
    )
    clean_multi = sanitize_jpeg(multi)
    assert b"firstscan" in clean_multi and b"secondscan" in clean_multi
    assert b"after" not in clean_multi and clean_multi.endswith(b"\xff\xd9")

    # N2: WebP whitelist removes EXIF/XMP/ICC and unknown chunks, clears VP8X
    # feature bits.
    webp = _webp_with_exif(secret)
    assert b"EXIF" in webp and secret.encode() in webp
    assert b"C2PA" in webp
    clean_webp = sanitize_webp(webp)
    assert b"EXIF" not in clean_webp
    assert b"C2PA" not in clean_webp
    assert b"VP8X" in clean_webp
    assert secret.encode() not in clean_webp
    assert clean_webp[:4] == b"RIFF" and clean_webp[8:12] == b"WEBP"
    assert sanitize_image_bytes(webp, ".webp") == clean_webp
    assert clean_webp[20] & 0x2C == 0
    # Only metadata chunks (no pixel chunk) are rejected fail-closed.
    no_pixel_body = bytearray(b"WEBP")
    for fourcc, payload in ((b"EXIF", secret.encode()), (b"C2PA", secret.encode())):
        no_pixel_body.extend(fourcc)
        no_pixel_body.extend(struct.pack("<I", len(payload)))
        no_pixel_body.extend(payload)
        if len(payload) & 1:
            no_pixel_body.append(0)
    no_pixel = b"RIFF" + struct.pack("<I", len(no_pixel_body)) + bytes(no_pixel_body)
    try:
        sanitize_webp(no_pixel)
    except ValueError as exc:
        assert "no pixel chunk" in str(exc)
    else:  # pragma: no cover - fail-closed guard
        raise AssertionError("WebP without pixel chunk must be rejected")


def test_blind_review_aggregate_excludes_unblinded_votes_by_default(ctx):
    created = _create_session(ctx, _pairs(ctx, 2))
    assert created.status_code == 201, created.text
    session = created.json()
    session_id = session["id"]
    reviewer = auth(ctx, "reviewer")
    item_ids = []
    for index, vote in enumerate(["a", "tie"]):
        item = ctx.client.post(
            BASE + f"/training/blind-reviews/{session_id}/next", headers=reviewer
        ).json()["item"]
        item_ids.append(item["id"])
        assert (
            ctx.client.post(
                BASE + f"/training/blind-reviews/{session_id}/votes",
                json={"item_id": item["id"], "vote": vote},
                headers=headers(ctx, "reviewer", f"legacy-vote-{index}"),
            ).status_code
            == 200
        )
    # Simulate a legacy vote from an organizer-scope principal inserted directly.
    with ctx.app.state.db.connect() as db:
        admin_id = db.execute(
            "SELECT id FROM api_key WHERE agent_name='admin'"
        ).fetchone()["id"]
    with ctx.app.state.db.write() as db:
        db.execute(
            """INSERT INTO blind_review_vote(
                   id,session_id,item_id,reviewer_id,reviewer,vote,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                "brv_legacy_admin",
                session_id,
                item_ids[0],
                admin_id,
                "admin",
                "a",
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
            ),
        )
    default_summary = ctx.client.get(
        BASE + f"/training/blind-reviews/{session_id}/aggregate",
        headers=auth(ctx, "trainer"),
    ).json()
    assert default_summary["votes_received"] == 2
    assert default_summary["votes_total"] == 3
    assert default_summary["unblinded_count"] == 1
    assert default_summary["unblinded_excluded"] is True
    assert default_summary["unblinded_votes"][0]["reviewer"] == "admin"
    assert default_summary["unblinded_votes"][0]["reason"] == "organizer_scope"
    assert default_summary["reviewer_count"] == 1
    assert default_summary["counts"] == {
        "a": 1,
        "b": 0,
        "tie": 1,
        "both_bad": 0,
        "skip": 0,
    }
    included = ctx.client.get(
        BASE + f"/training/blind-reviews/{session_id}/aggregate",
        params={"include_unblinded": "true"},
        headers=auth(ctx, "trainer"),
    ).json()
    assert included["votes_received"] == 3
    assert included["votes_total"] == 3
    assert included["unblinded_count"] == 1
    assert included["unblinded_excluded"] is False
    assert included["include_unblinded"] is True
    assert included["counts"]["a"] == 2
    assert included["reviewer_count"] == 2
