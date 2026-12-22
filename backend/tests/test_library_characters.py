"""Library character/scene cards: CRUD, scopes, conflicts, versions, paths, events."""

from __future__ import annotations

from test_library_support import (
    BASE,
    add_token,
    auth,
    event_types,
    events_of,
    headers,
    lib,  # noqa: F401 (pytest fixture)
    write,
)


def test_library_migrations_and_router_are_idempotent(lib):
    from app.library import (
        apply_library_migrations,
        ensure_schema,
        include_library_router,
    )

    with lib.app.state.db.write() as db:
        apply_library_migrations(db)
        apply_library_migrations(db)
    ensure_schema(lib.app.state.db)
    include_library_router(lib.app)
    include_library_router(lib.app)
    with lib.app.state.db.connect() as db:
        core_migrations = {row[0] for row in db.execute("SELECT name FROM migrations")}
        assert core_migrations == {"0001_initial.sql"}
        library_tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'library_%'"
            )
        }
        assert {
            "library_schema",
            "library_character",
            "library_scene",
            "library_model",
            "library_asset",
        } <= library_tables
    spec = lib.app.openapi()
    assert sorted(spec["paths"]["/api/v1/library/characters"]) == ["get", "post"]
    assert sorted(spec["paths"]["/api/v1/assets/{asset_id}"]) == ["get"]
    assert sorted(spec["paths"]["/api/v1/assets/{asset_id}/license"]) == ["post"]


def _character_body(root, **overrides):
    body = {
        "name": "Ollie",
        "role": "ollie",
        "description": "Curious 3D kid explorer",
        "appearance": "round face, teal hoodie, yellow backpack",
        "prompt_tokens": ["3dsrx", "soft clay render"],
        "reference_images": [
            str(root / "library" / "refs" / "ollie_front.png"),
            {"path": "library/refs/ollie_side.png", "caption": "side view", "kind": "side"},
        ],
        "voice_id": "voice_ollie",
        "tags": ["main", "hero"],
        "notes": "owner-approved design",
    }
    body.update(overrides)
    return body


def test_character_crud_versions_conflicts_and_events(lib):
    root = lib.root
    write(root, "library/refs/ollie_front.png", b"\x89PNG-front")
    write(root, "library/refs/ollie_side.png", b"\x89PNG-side")

    created = lib.client.post(
        BASE + "/library/characters",
        json=_character_body(root),
        headers=auth(lib, "producer"),
    )
    assert created.status_code == 201, created.text
    character = created.json()
    cid = character["id"]
    assert cid.startswith("char_")
    assert character["kind"] == "character"
    assert character["version"] == 1
    assert character["status"] == "active"
    assert character["created_by"] == "producer"
    assert character["prompt_tokens"] == ["3dsrx", "soft clay render"]
    # Reference image paths are normalized to data_root-relative POSIX paths.
    assert character["reference_images"] == [
        {"path": "library/refs/ollie_front.png"},
        {
            "path": "library/refs/ollie_side.png",
            "caption": "side view",
            "kind": "side",
        },
    ]
    assert "library.character.created" in event_types(lib)

    listed = lib.client.get(BASE + "/library/characters", headers=auth(lib, "reader"))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [cid]
    assert listed.headers["X-Total-Count"] == "1"
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}", headers=auth(lib, "reader")
        ).json()["name"]
        == "Ollie"
    )
    assert (
        lib.client.get(
            BASE + "/library/characters", params={"tag": "hero"}, headers=auth(lib, "reader")
        ).json()[0]["id"]
        == cid
    )
    assert (
        lib.client.get(
            BASE + "/library/characters", params={"tag": "missing"}, headers=auth(lib, "reader")
        ).json()
        == []
    )

    audit = lib.client.get(
        BASE + "/audit/events",
        params={"type": "library.character.created", "actor": "producer"},
        headers=auth(lib, "reader"),
    )
    assert audit.status_code == 200
    audit_events = audit.json()["events"]
    assert audit_events and audit_events[0]["actor"] == "producer"
    assert audit_events[0]["payload"]["character_id"] == cid

    patched = lib.client.patch(
        BASE + f"/library/characters/{cid}",
        json={
            "expected_version": 1,
            "notes": "revised notes",
            "tags": ["main", "revised"],
            "appearance": "teal hoodie",
        },
        headers=auth(lib, "producer"),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2
    assert body["notes"] == "revised notes"
    assert body["tags"] == ["main", "revised"]
    assert body["appearance"] == "teal hoodie"
    assert events_of(lib, "library.character.updated")[0]["payload"]["changed"] == [
        "appearance",
        "notes",
        "tags",
    ]

    stale = lib.client.patch(
        BASE + f"/library/characters/{cid}",
        json={"expected_version": 1, "notes": "stale"},
        headers=auth(lib, "producer"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 2

    # Empty body, unknown fields and invalid status are rejected with 422.
    for payload in (
        {},
        {"bogus": 1},
        {"status": "deleted"},
        {"prompt_tokens": [""]},
        {"name": "Ollie", "expected_version": 0},
    ):
        bad = lib.client.patch(
            BASE + f"/library/characters/{cid}",
            json=payload,
            headers=auth(lib, "producer"),
        )
        assert bad.status_code == 422, (payload, bad.text)

    # Case-insensitive duplicate names conflict (new or rename).
    duplicate = lib.client.post(
        BASE + "/library/characters",
        json={"name": "ollie"},
        headers=auth(lib, "producer"),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "name_conflict"
    other = lib.client.post(
        BASE + "/library/characters",
        json={"name": "Pinch"},
        headers=auth(lib, "producer"),
    )
    assert other.status_code == 201
    rename = lib.client.patch(
        BASE + f"/library/characters/{other.json()['id']}",
        json={"name": "OLLIE"},
        headers=auth(lib, "producer"),
    )
    assert rename.status_code == 409
    assert rename.json()["code"] == "name_conflict"

    deleted = lib.client.delete(
        BASE + f"/library/characters/{cid}", headers=auth(lib, "producer")
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    assert deleted.json()["already_deleted"] is False
    again = lib.client.delete(
        BASE + f"/library/characters/{cid}", headers=auth(lib, "producer")
    )
    assert again.status_code == 200
    assert again.json()["already_deleted"] is True
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}", headers=auth(lib, "reader")
        ).status_code
        == 404
    )
    remaining = lib.client.get(BASE + "/library/characters", headers=auth(lib, "reader")).json()
    assert [item["id"] for item in remaining] == [other.json()["id"]]
    assert events_of(lib, "library.character.deleted")[0]["payload"]["deleted_by"] == "producer"
    # A deleted name can be registered again.
    recreated = lib.client.post(
        BASE + "/library/characters",
        json={"name": "Ollie"},
        headers=auth(lib, "producer"),
    )
    assert recreated.status_code == 201


def test_character_idempotency(lib):
    body = {"name": "Idem Ollie", "tags": ["a"]}
    first = lib.client.post(
        BASE + "/library/characters",
        json=body,
        headers=headers(lib, "producer", "char-key-1"),
    )
    second = lib.client.post(
        BASE + "/library/characters",
        json=body,
        headers=headers(lib, "producer", "char-key-1"),
    )
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    conflict = lib.client.post(
        BASE + "/library/characters",
        json={"name": "Different", "tags": ["a"]},
        headers=headers(lib, "producer", "char-key-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    cid = first.json()["id"]
    patch_body = {"expected_version": 1, "notes": "idem patch"}
    p1 = lib.client.patch(
        BASE + f"/library/characters/{cid}",
        json=patch_body,
        headers=headers(lib, "producer", "char-patch-1"),
    )
    p2 = lib.client.patch(
        BASE + f"/library/characters/{cid}",
        json=patch_body,
        headers=headers(lib, "producer", "char-patch-1"),
    )
    assert p1.status_code == 200 and p2.status_code == 200
    assert p1.json()["version"] == 2
    assert p2.json()["version"] == 2


def test_character_scopes_and_series_visibility(lib):
    assert (
        lib.client.post(
            BASE + "/library/characters", json={"name": "NoAuth"}
        ).status_code
        == 401
    )
    assert (
        lib.client.post(
            BASE + "/library/characters",
            json={"name": "Reader"},
            headers=auth(lib, "reader"),
        ).status_code
        == 403
    )
    created = lib.client.post(
        BASE + "/library/characters",
        json={"name": "Scoped Ollie", "series_id": "s1"},
        headers=auth(lib, "producer"),
    )
    assert created.status_code == 201
    cid = created.json()["id"]
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}", headers=auth(lib, "reader")
        ).status_code
        == 200
    )
    assert (
        lib.client.patch(
            BASE + f"/library/characters/{cid}",
            json={"notes": "reader cannot write"},
            headers=auth(lib, "reader"),
        ).status_code
        == 403
    )
    assert (
        lib.client.delete(
            BASE + f"/library/characters/{cid}", headers=auth(lib, "reader")
        ).status_code
        == 403
    )

    add_token(lib, "scoped_s2", ["produce", "read"], series=["s2"])
    assert (
        lib.client.get(
            BASE + f"/library/characters/{cid}", headers=auth(lib, "scoped_s2")
        ).status_code
        == 403
    )
    assert (
        lib.client.get(BASE + "/library/characters", headers=auth(lib, "scoped_s2")).json()
        == []
    )
    assert (
        lib.client.post(
            BASE + "/library/characters",
            json={"name": "Wrong Series", "series_id": "s1"},
            headers=auth(lib, "scoped_s2"),
        ).status_code
        == 403
    )
    assert (
        lib.client.get(
            BASE + "/library/characters/missing", headers=auth(lib, "reader")
        ).status_code
        == 404
    )


def test_character_reference_image_path_sandbox(lib):
    root = lib.root
    outside = write(lib.tmp_path, "outside-secret.png", b"OUTSIDE")
    write(root, "secrets/creds.txt", b"TOP-SECRET")
    write(root, "library/refs/inside.png", b"INSIDE")
    link = root / "library" / "link-out.png"
    try:
        link.symlink_to(outside)
        symlink_ready = True
    except OSError:  # pragma: no cover - platform without symlinks
        symlink_ready = False

    bad_paths = [
        "../outside-secret.png",
        "library/../secrets/creds.txt",
        "secrets/creds.txt",
        "studio.db",
        ".env",
        str(outside),
        "//server/share/evil.png",
        "\\\\server\\share\\evil.png",
        "C:\\Windows\\System32\\evil.png",
    ]
    if symlink_ready:
        bad_paths.append("library/link-out.png")
    for raw in bad_paths:
        response = lib.client.post(
            BASE + "/library/characters",
            json={"name": "Bad Path", "reference_images": [raw]},
            headers=auth(lib, "producer"),
        )
        assert response.status_code == 422, (raw, response.text)
        assert response.json()["code"] == "invalid_path"

    unknown_key = lib.client.post(
        BASE + "/library/characters",
        json={
            "name": "Bad Shape",
            "reference_images": [{"path": "library/refs/inside.png", "content": "x"}],
        },
        headers=auth(lib, "producer"),
    )
    assert unknown_key.status_code == 422

    good = lib.client.post(
        BASE + "/library/characters",
        json={"name": "Good Path", "reference_images": ["library/refs/inside.png"]},
        headers=auth(lib, "producer"),
    )
    assert good.status_code == 201, good.text
    assert good.json()["reference_images"] == [{"path": "library/refs/inside.png"}]

    bad_patch = lib.client.patch(
        BASE + f"/library/characters/{good.json()['id']}",
        json={"reference_images": [str(outside)]},
        headers=auth(lib, "producer"),
    )
    assert bad_patch.status_code == 422
    untouched = lib.client.get(
        BASE + f"/library/characters/{good.json()['id']}", headers=auth(lib, "reader")
    ).json()
    assert untouched["version"] == 1
    assert untouched["reference_images"] == [{"path": "library/refs/inside.png"}]


def test_scene_crud_versions_conflicts_and_sandbox(lib):
    root = lib.root
    write(root, "library/scenes/beach.png", b"\x89PNG-beach")
    body = {
        "name": "Sunny Beach",
        "location": "Ollie's island beach",
        "time_of_day": "morning",
        "lighting": "warm golden light",
        "description": "Wide sandy beach with tide pools",
        "prompt_tokens": ["3dsrx", "ocean waves"],
        "reference_images": ["library/scenes/beach.png"],
        "tags": ["exterior", "day"],
        "notes": "recurring scene",
    }
    created = lib.client.post(
        BASE + "/library/scenes", json=body, headers=auth(lib, "producer")
    )
    assert created.status_code == 201, created.text
    scene = created.json()
    sid = scene["id"]
    assert sid.startswith("scene_")
    assert scene["version"] == 1
    assert scene["location"] == "Ollie's island beach"
    assert scene["time_of_day"] == "morning"
    assert scene["reference_images"] == [{"path": "library/scenes/beach.png"}]
    assert "library.scene.created" in event_types(lib)

    listed = lib.client.get(BASE + "/library/scenes", headers=auth(lib, "reader"))
    assert [item["id"] for item in listed.json()] == [sid]

    patched = lib.client.patch(
        BASE + f"/library/scenes/{sid}",
        json={"expected_version": 1, "lighting": "sunset", "status": "archived"},
        headers=auth(lib, "producer"),
    )
    assert patched.status_code == 200
    assert patched.json()["version"] == 2
    assert patched.json()["status"] == "archived"
    assert events_of(lib, "library.scene.updated")[0]["payload"]["changed"] == [
        "lighting",
        "status",
    ]
    archived = lib.client.get(
        BASE + "/library/scenes", params={"status": "archived"}, headers=auth(lib, "reader")
    ).json()
    assert [item["id"] for item in archived] == [sid]

    stale = lib.client.patch(
        BASE + f"/library/scenes/{sid}",
        json={"expected_version": 1, "lighting": "night"},
        headers=auth(lib, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"

    duplicate = lib.client.post(
        BASE + "/library/scenes",
        json={"name": "sunny beach"},
        headers=auth(lib, "producer"),
    )
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "name_conflict"

    for payload in (
        {"name": "Bad Scene", "reference_images": ["../escape.png"]},
        {"name": "Bad Scene", "reference_images": [str(lib.tmp_path / "outside.png")]},
        {"name": "Bad Scene", "reference_images": ["secrets/x.png"]},
    ):
        bad = lib.client.post(
            BASE + "/library/scenes", json=payload, headers=auth(lib, "producer")
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "invalid_path"

    assert (
        lib.client.post(
            BASE + "/library/scenes", json={"name": "No Auth"}
        ).status_code
        == 401
    )
    assert (
        lib.client.post(
            BASE + "/library/scenes",
            json={"name": "Reader"},
            headers=auth(lib, "reader"),
        ).status_code
        == 403
    )
    assert (
        lib.client.post(
            BASE + "/library/scenes",
            json={"name": "Unknown Field", "appearance": "nope"},
            headers=auth(lib, "producer"),
        ).status_code
        == 422
    )

    deleted = lib.client.delete(
        BASE + f"/library/scenes/{sid}", headers=auth(lib, "producer")
    )
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    again = lib.client.delete(
        BASE + f"/library/scenes/{sid}", headers=auth(lib, "producer")
    )
    assert again.status_code == 200 and again.json()["already_deleted"] is True
    assert (
        lib.client.get(
            BASE + f"/library/scenes/{sid}", headers=auth(lib, "reader")
        ).status_code
        == 404
    )
    assert (
        lib.client.delete(
            BASE + f"/library/scenes/{sid}", headers=auth(lib, "reader")
        ).status_code
        == 403
    )
