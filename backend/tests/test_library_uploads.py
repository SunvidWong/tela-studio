"""Library uploads / assets: content addressing, sandbox, limits, delete, events."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from test_library_support import (
    BASE,
    auth,
    b64,
    events_of,
    event_types,
    headers,
    lib,  # noqa: F401 (pytest fixture)
    write,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\nLIBRARY-IMAGE"
AUDIO_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt LIBRARY-AUDIO"
VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42LIBRARY-VIDEO"
TEXT_BYTES = "1\n00:00:00,000 --> 00:00:01,000\nHello Ollie\n".encode("utf8")


def _upload(ctx, filename, data, *, content_type="image/png", role="producer", **extra):
    body = {
        "filename": filename,
        "content_type": content_type,
        "data_base64": b64(data),
    }
    body.update(extra)
    return ctx.client.post(BASE + "/library/uploads", json=body, headers=auth(ctx, role))


def test_upload_asset_content_reuse_and_listing(lib):
    response = _upload(
        lib,
        "ollie_ref.png",
        PNG_BYTES,
        source="camera",
        episode_id="ep1",
        notes="front reference",
        tags=["ollie", "ref"],
        metadata={"camera": "A7", "nested": {"ok": True}},
    )
    assert response.status_code == 201, response.text
    asset = response.json()
    aid = asset["id"]
    digest = hashlib.sha256(PNG_BYTES).hexdigest()
    assert aid.startswith("asset_")
    assert asset["kind"] == "image"
    assert asset["filename"] == "ollie_ref.png"
    assert asset["content_type"] == "image/png"
    assert asset["size_bytes"] == len(PNG_BYTES)
    assert asset["sha256"] == digest
    assert asset["path"] == f"library/uploads/{digest[:2]}/{digest}/ollie_ref.png"
    assert asset["license_status"] == "unverified"
    assert asset["status"] == "active"
    assert asset["reused"] is False
    assert asset["episode_id"] == "ep1"
    assert asset["source"] == "camera"
    assert asset["tags"] == ["ollie", "ref"]
    assert asset["metadata"] == {"camera": "A7", "nested": {"ok": True}}
    assert asset["content_url"] == f"/api/v1/library/assets/{aid}/content"
    assert asset["thumb_url"] == f"/api/v1/library/assets/{aid}/thumb"
    stored = lib.root / asset["path"]
    assert stored.is_file() and stored.read_bytes() == PNG_BYTES
    assert "library.asset.uploaded" in event_types(lib)

    # Content is streamed safely from data_root with nosniff.
    content = lib.client.get(
        BASE + f"/library/assets/{aid}/content", headers=auth(lib, "reader")
    )
    assert content.status_code == 200
    assert content.content == PNG_BYTES
    assert content.headers["content-type"].startswith("image/png")
    assert content.headers["x-content-type-options"] == "nosniff"

    # Image thumbnail serves the image itself.
    thumb = lib.client.get(
        BASE + f"/library/assets/{aid}/thumb", headers=auth(lib, "reader")
    )
    assert thumb.status_code == 200
    assert thumb.content == PNG_BYTES

    detail = lib.client.get(
        BASE + f"/library/assets/{aid}", headers=auth(lib, "reader")
    )
    assert detail.status_code == 200 and detail.json()["sha256"] == digest

    listed = lib.client.get(
        BASE + "/library/assets",
        params={"kind": "image", "episode_id": "ep1", "license_status": "unverified"},
        headers=auth(lib, "reader"),
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [aid]
    assert listed.headers["X-Total-Count"] == "1"
    assert (
        lib.client.get(
            BASE + "/library/assets",
            params={"kind": "audio"},
            headers=auth(lib, "reader"),
        ).json()
        == []
    )

    # Same content + filename reuses the existing metadata row (no duplicate bytes).
    reused = _upload(lib, "ollie_ref.png", PNG_BYTES)
    assert reused.status_code == 200, reused.text
    assert reused.json()["id"] == aid
    assert reused.json()["reused"] is True

    # Same content under a different name is a new asset row in the same sha dir.
    renamed = _upload(lib, "ollie_ref_copy.png", PNG_BYTES)
    assert renamed.status_code == 201
    assert renamed.json()["id"] != aid
    assert renamed.json()["sha256"] == digest
    assert renamed.json()["path"].startswith(f"library/uploads/{digest[:2]}/{digest}/")

    # Upload idempotency key replays the original response; different bytes conflict.
    body = {
        "filename": "idem.png",
        "content_type": "image/png",
        "data_base64": b64(PNG_BYTES + b"-idem"),
    }
    first = lib.client.post(
        BASE + "/library/uploads",
        json=body,
        headers=headers(lib, "producer", "upload-key-1"),
    )
    second = lib.client.post(
        BASE + "/library/uploads",
        json=body,
        headers=headers(lib, "producer", "upload-key-1"),
    )
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    conflict = lib.client.post(
        BASE + "/library/uploads",
        json={**body, "data_base64": b64(PNG_BYTES + b"-other")},
        headers=headers(lib, "producer", "upload-key-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


def test_upload_kinds_data_url_and_sanitized_filename(lib):
    cases = [
        ("voice.wav", AUDIO_BYTES, "audio/wav", "audio"),
        ("clip.mp4", VIDEO_BYTES, "video/mp4", "video"),
        ("subs.srt", TEXT_BYTES, None, "text"),
        ("archive.bin", b"\x00\x01\x02binary", "application/octet-stream", "other"),
    ]
    for filename, data, content_type, expected_kind in cases:
        body = {"filename": filename, "data_base64": b64(data)}
        if content_type is not None:
            body["content_type"] = content_type
        response = lib.client.post(
            BASE + "/library/uploads", json=body, headers=auth(lib, "producer")
        )
        assert response.status_code == 201, (filename, response.text)
        asset = response.json()
        assert asset["kind"] == expected_kind, filename
        if expected_kind == "audio":
            # Non-image assets get the placeholder SVG thumbnail.
            thumb = lib.client.get(
                BASE + f"/library/assets/{asset['id']}/thumb",
                headers=auth(lib, "reader"),
            )
            assert thumb.status_code == 200
            assert thumb.headers["content-type"].startswith("image/svg+xml")

    data_url = "data:image/png;base64," + b64(PNG_BYTES)
    response = lib.client.post(
        BASE + "/library/uploads",
        json={"filename": "圖 片!.png", "data_base64": data_url},
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 201, response.text
    asset = response.json()
    assert asset["content_type"] == "image/png"
    assert asset["kind"] == "image"
    assert asset["filename"] == "圖_片_.png"
    assert ".." not in asset["path"] and asset["path"].startswith("library/uploads/")


def test_upload_validation_size_limit_and_idempotent_file_write(lib):
    # Invalid base64 / empty payload / bad filename / bad content type.
    for body in (
        {"filename": "a.png", "content_type": "image/png", "data_base64": "!!!not-base64!!!"},
        {"filename": "a.png", "content_type": "image/png", "data_base64": ""},
        {"filename": "../evil.png", "content_type": "image/png", "data_base64": b64(PNG_BYTES)},
        {"filename": "dir/evil.png", "content_type": "image/png", "data_base64": b64(PNG_BYTES)},
        {"filename": "..", "content_type": "image/png", "data_base64": b64(PNG_BYTES)},
    ):
        bad = lib.client.post(
            BASE + "/library/uploads", json=body, headers=auth(lib, "producer")
        )
        assert bad.status_code == 422, (body, bad.text)

    bad_type = lib.client.post(
        BASE + "/library/uploads",
        json={"filename": "a.png", "content_type": "not a type", "data_base64": b64(PNG_BYTES)},
        headers=auth(lib, "producer"),
    )
    assert bad_type.status_code == 422

    bad_meta = lib.client.post(
        BASE + "/library/uploads",
        json={
            "filename": "a.png",
            "content_type": "image/png",
            "data_base64": b64(PNG_BYTES),
            "metadata": {"blob": "x" * 20000},
        },
        headers=auth(lib, "producer"),
    )
    assert bad_meta.status_code == 422

    unknown_episode = _upload(lib, "a.png", PNG_BYTES, episode_id="ep_missing")
    assert unknown_episode.status_code == 404
    assert unknown_episode.json()["code"] == "not_found"

    # Configurable size limit -> 413 payload_too_large.
    lib.app.state.library_upload_max_bytes = 8
    try:
        too_big = _upload(lib, "big.bin", b"123456789", content_type="application/octet-stream")
        assert too_big.status_code == 413
        assert too_big.json()["code"] == "payload_too_large"
        assert too_big.json()["details"]["limit_bytes"] == 8
        exact = _upload(lib, "exact.bin", b"12345678", content_type="application/octet-stream")
        assert exact.status_code == 201
    finally:
        del lib.app.state.library_upload_max_bytes

    # Pre-existing target with different bytes is never overwritten.
    digest = hashlib.sha256(PNG_BYTES).hexdigest()
    target = lib.root / "library" / "uploads" / digest[:2] / digest / "tampered.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"DIFFERENT-BYTES")
    conflict = _upload(lib, "tampered.png", PNG_BYTES)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "upload_conflict"
    assert target.read_bytes() == b"DIFFERENT-BYTES"


def test_upload_scopes_auth_and_events(lib):
    assert (
        lib.client.post(
            BASE + "/library/uploads",
            json={"filename": "a.png", "content_type": "image/png", "data_base64": b64(PNG_BYTES)},
        ).status_code
        == 401
    )
    assert _upload(lib, "a.png", PNG_BYTES, role="reader").status_code == 403
    assert _upload(lib, "a.png", PNG_BYTES, role="models").status_code == 403
    assert _upload(lib, "a.png", PNG_BYTES, role="writer_only").status_code == 201
    assert (
        lib.client.get(BASE + "/library/assets/asset_missing", headers=auth(lib, "reader")).status_code
        == 404
    )
    assert (
        lib.client.get(BASE + "/library/assets/asset_missing/content", headers=auth(lib, "reader")).status_code
        == 404
    )
    assert lib.client.get(BASE + "/library/assets").status_code == 401
    events = events_of(lib, "library.asset.uploaded")
    assert events and events[0]["payload"]["created_by"] == "writer_only"
    assert events[0]["payload"]["sha256"] == hashlib.sha256(PNG_BYTES).hexdigest()


def test_asset_content_sandbox_missing_and_symlink(lib):
    outside = write(lib.tmp_path, "outside.bin", b"OUTSIDE-SECRET")
    response = _upload(lib, "safe.png", PNG_BYTES)
    aid = response.json()["id"]

    # Tampered DB path pointing outside data_root is refused without leaking bytes.
    with lib.app.state.db.write() as db:
        db.execute("UPDATE library_asset SET path=? WHERE id=?", (str(outside), aid))
    escaped = lib.client.get(
        BASE + f"/library/assets/{aid}/content", headers=auth(lib, "reader")
    )
    assert escaped.status_code == 404
    assert escaped.json()["code"] == "asset_content_missing"
    assert b"OUTSIDE-SECRET" not in escaped.content

    # Symlink inside data_root pointing outside is refused as well.
    link = lib.root / "library" / "uploads" / "link-out.bin"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside)
        with lib.app.state.db.write() as db:
            db.execute(
                "UPDATE library_asset SET path=? WHERE id=?",
                ("library/uploads/link-out.bin", aid),
            )
        symlinked = lib.client.get(
            BASE + f"/library/assets/{aid}/content", headers=auth(lib, "reader")
        )
        assert symlinked.status_code == 404
        assert symlinked.json()["code"] == "asset_content_missing"
    except OSError:  # pragma: no cover - platform without symlinks
        pass

    # Missing physical file surfaces as 404 asset_content_missing.
    second = _upload(lib, "gone.png", PNG_BYTES + b"-gone").json()
    (lib.root / second["path"]).unlink()
    missing = lib.client.get(
        BASE + f"/library/assets/{second['id']}/content", headers=auth(lib, "reader")
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "asset_content_missing"


def test_asset_soft_delete_and_admin_purge(lib):
    first = _upload(lib, "soft.png", PNG_BYTES).json()
    file_path = lib.root / first["path"]
    assert file_path.is_file()

    deleted = lib.client.delete(
        BASE + f"/library/assets/{first['id']}", headers=auth(lib, "producer")
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {
        "id": first["id"],
        "deleted": True,
        "already_deleted": False,
        "purged": False,
        "status": "deleted",
        "deleted_at": deleted.json()["deleted_at"],
        "event": "library.asset.deleted",
    }
    assert file_path.is_file()  # soft delete keeps bytes
    again = lib.client.delete(
        BASE + f"/library/assets/{first['id']}", headers=auth(lib, "producer")
    )
    assert again.status_code == 200 and again.json()["already_deleted"] is True
    assert (
        lib.client.get(
            BASE + f"/library/assets/{first['id']}", headers=auth(lib, "reader")
        ).status_code
        == 404
    )
    assert lib.client.get(BASE + "/library/assets", headers=auth(lib, "reader")).json() == []
    events = events_of(lib, "library.asset.deleted")
    assert events[-1]["payload"]["purged"] is False
    assert events[-1]["payload"]["deleted_by"] == "producer"

    # Purge needs admin; producer gets 403 and nothing is deleted.
    second = _upload(lib, "purge.png", PNG_BYTES + b"-purge").json()
    second_path = lib.root / second["path"]
    forbidden = lib.client.delete(
        BASE + f"/library/assets/{second['id']}?purge=true",
        headers=auth(lib, "producer"),
    )
    assert forbidden.status_code == 403
    assert second_path.is_file()
    assert (
        lib.client.get(
            BASE + f"/library/assets/{second['id']}", headers=auth(lib, "reader")
        ).status_code
        == 200
    )

    purged = lib.client.delete(
        BASE + f"/library/assets/{second['id']}?purge=true", headers=auth(lib, "admin")
    )
    assert purged.status_code == 200, purged.text
    assert purged.json()["purged"] is True
    assert not second_path.exists()
    assert events_of(lib, "library.asset.deleted")[-1]["payload"]["purged"] is True

    # Files outside library/uploads are never unlinked even when the row path is tampered.
    external = write(lib.root, "projects/s1/keep.bin", b"KEEP-ME")
    third = _upload(lib, "tampered-delete.png", PNG_BYTES + b"-third").json()
    with lib.app.state.db.write() as db:
        db.execute(
            "UPDATE library_asset SET path=? WHERE id=?",
            ("projects/s1/keep.bin", third["id"]),
        )
    kept = lib.client.delete(
        BASE + f"/library/assets/{third['id']}?purge=true", headers=auth(lib, "admin")
    )
    assert kept.status_code == 200
    assert kept.json()["purged"] is False
    assert external.read_bytes() == b"KEEP-ME"

    # A file still referenced by another active row is not purged until the last row goes.
    fourth = _upload(lib, "shared.png", PNG_BYTES + b"-shared").json()
    shared_path = fourth["path"]
    with lib.app.state.db.write() as db:
        db.execute(
            "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,"
            "source,license_status,status,version,created_at,updated_at) "
            "VALUES('asset_dup',?,?,?,?,?,?,'manual','unverified','active',1,?,?)",
            (
                fourth["kind"],
                "dup.png",
                fourth["content_type"],
                fourth["size_bytes"],
                fourth["sha256"],
                shared_path,
                fourth["created_at"],
                fourth["updated_at"],
            ),
        )
    shared_file = lib.root / shared_path
    assert shared_file.is_file()
    keep_shared = lib.client.delete(
        BASE + "/library/assets/asset_dup?purge=true", headers=auth(lib, "admin")
    )
    assert keep_shared.status_code == 200 and keep_shared.json()["purged"] is False
    assert shared_file.is_file()
    last = lib.client.delete(
        BASE + f"/library/assets/{fourth['id']}?purge=true", headers=auth(lib, "admin")
    )
    assert last.status_code == 200 and last.json()["purged"] is True
    assert not shared_file.exists()

    assert (
        lib.client.delete(BASE + "/library/assets/asset_dup").status_code == 401
    )
    assert (
        lib.client.delete(
            BASE + "/library/assets/asset_dup", headers=auth(lib, "reader")
        ).status_code
        == 403
    )
    assert (
        lib.client.delete(
            BASE + "/library/assets/asset_missing", headers=auth(lib, "producer")
        ).status_code
        == 404
    )
