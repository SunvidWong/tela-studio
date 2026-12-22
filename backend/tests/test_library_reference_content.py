"""Reference image content endpoints for library characters/scenes."""

from __future__ import annotations

from test_library_support import (
    BASE,
    add_token,
    auth,
    lib,  # noqa: F401 (pytest fixture)
    write,
)


def _ref_body(root, **overrides):
    body = {
        "name": "Ollie Refs",
        "series_id": "s1",
        "reference_images": [
            {"path": "library/refs/front.png", "caption": "front"},
            {"path": "library/refs/side.png", "kind": "side"},
        ],
    }
    body.update(overrides)
    return body


def test_character_and_scene_reference_content_endpoints(lib):
    root = lib.root
    write(root, "library/refs/front.png", b"\x89PNG\r\n\x1a\nfront-bytes")
    write(root, "library/refs/side.png", b"\x89PNG\r\n\x1a\nside-bytes")
    write(root, "library/refs/set.jpg", b"\xff\xd8\xffset-bytes")

    character = lib.client.post(
        BASE + "/library/characters",
        json=_ref_body(root),
        headers=auth(lib, "producer"),
    )
    assert character.status_code == 201, character.text
    cid = character.json()["id"]

    front = lib.client.get(
        BASE + f"/library/characters/{cid}/refs/0/content", headers=auth(lib, "reader")
    )
    assert front.status_code == 200, front.text
    assert front.content == b"\x89PNG\r\n\x1a\nfront-bytes"
    assert front.headers["content-type"].startswith("image/png")
    assert front.headers["x-content-type-options"] == "nosniff"
    assert "front.png" in front.headers.get("content-disposition", "")

    side = lib.client.get(
        BASE + f"/library/characters/{cid}/refs/1/content", headers=auth(lib, "reader")
    )
    assert side.status_code == 200
    assert side.content == b"\x89PNG\r\n\x1a\nside-bytes"

    scene = lib.client.post(
        BASE + "/library/scenes",
        json={
            "name": "Bedroom",
            "series_id": "s1",
            "reference_images": [
                {"path": "library/refs/set.jpg", "label": "wide"},
            ],
        },
        headers=auth(lib, "producer"),
    )
    assert scene.status_code == 201, scene.text
    sid = scene.json()["id"]
    scene_ref = lib.client.get(
        BASE + f"/library/scenes/{sid}/refs/0/content", headers=auth(lib, "reader")
    )
    assert scene_ref.status_code == 200, scene_ref.text
    assert scene_ref.content == b"\xff\xd8\xffset-bytes"
    assert scene_ref.headers["content-type"].startswith("image/jpeg")

    # Out of range / negative index / unknown record -> 404.
    for path in (
        f"/library/characters/{cid}/refs/2/content",
        f"/library/characters/{cid}/refs/-1/content",
        f"/library/scenes/{sid}/refs/1/content",
        "/library/characters/char_missing/refs/0/content",
        "/library/scenes/scene_missing/refs/0/content",
    ):
        response = lib.client.get(
            BASE + path, headers=auth(lib, "reader")
        )
        assert response.status_code == 404, (path, response.text)
        assert response.json()["code"] == "not_found"

    # Missing file on disk -> 404 (never leaks the filesystem path).
    write(root, "library/refs/front.png", b"")
    (root / "library" / "refs" / "front.png").unlink()
    missing = lib.client.get(
        BASE + f"/library/characters/{cid}/refs/0/content", headers=auth(lib, "reader")
    )
    assert missing.status_code == 404
    assert str(root) not in missing.text

    # Non-image reference -> 415 unsupported_media_type.
    text_ref = lib.client.post(
        BASE + "/library/characters",
        json={
            "name": "Text Ref",
            "reference_images": [{"path": "library/refs/notes.txt"}],
        },
        headers=auth(lib, "producer"),
    )
    assert text_ref.status_code == 201, text_ref.text
    write(root, "library/refs/notes.txt", b"notes")
    not_image = lib.client.get(
        BASE + f"/library/characters/{text_ref.json()['id']}/refs/0/content",
        headers=auth(lib, "reader"),
    )
    assert not_image.status_code == 415
    assert not_image.json()["code"] == "unsupported_media_type"

    # Auth + series scope + soft delete guards.
    assert (
        lib.client.get(BASE + f"/library/characters/{cid}/refs/0/content").status_code
        == 401
    )
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}/refs/1/content",
            headers=auth(lib, "reader"),
        ).status_code
        == 200
    )
    add_token(lib, "s2_reader", ["read"], series=["s2"])
    scoped = lib.client.get(
        BASE + f"/library/characters/{cid}/refs/1/content",
        headers=auth(lib, "s2_reader"),
    )
    assert scoped.status_code == 403
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}/refs/1/content",
            headers=auth(lib, "writer_only"),
        ).status_code
        == 403
    )
    with lib.app.state.db.write() as db:
        db.execute(
            "UPDATE library_character SET deleted_at='2026-12-22T00:00:00+00:00' WHERE id=?",
            (cid,),
        )
    deleted = lib.client.get(
        BASE + f"/library/characters/{cid}/refs/1/content", headers=auth(lib, "reader")
    )
    assert deleted.status_code == 404
