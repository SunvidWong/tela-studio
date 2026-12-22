"""Assets API: aggregation, metadata safety, thumbnails and path sandboxing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_agent_e2e_support import rest_env

from app.admin_api.migrations import apply as apply_admin_migrations
from app.audio_api.migrations import apply as apply_audio_migrations
from app.delivery.migrations import ensure_schema as ensure_delivery_schema

PNG_SHEET = b"\x89PNG\r\n\x1a\nSHEET-IMAGE-BYTES"
PNG_FRAME = b"\x89PNG\r\n\x1a\nFRAME-IMAGE-BYTES"
WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt FAKE-AUDIO"
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42FAKE-VIDEO"
SRT_TEXT = "1\n00:00:00,000 --> 00:00:01,000\nHello, Ollie!\n"
OUTSIDE_BYTES = b"OUTSIDE-SECRET-BYTES"
SECRET_BYTES = b"TOP-SECRET-CREDENTIAL"
OUTSIDE_SECRET = "sk-super-secret-asset-123456"
ARTIFACT_SECRET = "sk-artifact-secret-999999"


def _code(response):
    return response.json().get("code")


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def asset_env(tmp_path):
    with rest_env(tmp_path) as env:
        data_root = Path(env.app.state.settings.data_root)
        with env.app.state.db.write() as db:
            apply_audio_migrations(db)
            apply_admin_migrations(db)
        ensure_delivery_schema(env.app.state.db)

        sheet = _write(
            data_root / "projects" / "s1" / "ep1" / "out" / "sheet.png", PNG_SHEET
        )
        frame = _write(data_root / "renders" / "frame.png", PNG_FRAME)
        wav = _write(data_root / "library" / "music" / "m1.wav", WAV_BYTES)
        mp4 = _write(data_root / "renders" / "r_test1.mp4", MP4_BYTES)
        srt = _write(
            data_root / "projects" / "s1" / "ep1" / "out" / "subs.srt",
            SRT_TEXT.encode("utf8"),
        )
        outside = _write(tmp_path / "outside-secret.png", OUTSIDE_BYTES)
        secret_file = _write(data_root / "secrets" / "creds.txt", SECRET_BYTES)
        link_out = data_root / "library" / "link-out.png"
        link_in = data_root / "library" / "link-in.png"
        try:
            link_out.symlink_to(outside)
            link_in.symlink_to(sheet)
        except OSError:
            link_out = None
            link_in = None

        with env.app.state.db.write() as db:
            db.execute("INSERT INTO series(id,name) VALUES('s1','Series One')")
            db.execute("INSERT INTO series(id,name) VALUES('s2','Series Two')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('ep1','s1')")
            db.execute("INSERT INTO shot(id,episode_id) VALUES('shot1','ep1')")

            def add_audio(asset_id, **values):
                columns = ",".join(values)
                marks = ",".join("?" for _ in values)
                db.execute(
                    f"INSERT INTO audio_asset(id,{columns}) VALUES(?,{marks})",
                    (asset_id, *values.values()),
                )

            add_audio(
                "audio_m1",
                type="music",
                version=1,
                path=str(wav),
                license_status="unverified",
                status="ready",
                series_id="s1",
                episode_id="ep1",
                provider="local",
                model="ace-step",
                prompt="playful jingle",
                metadata_json=json.dumps(
                    {
                        "tags": ["jingle"],
                        "token": OUTSIDE_SECRET,
                        "source": {"api_key": OUTSIDE_SECRET},
                        "thumbnail_path": str(sheet),
                        "outside_file_path": str(outside),
                    }
                ),
                created_by="writer",
                created_at="2026-12-19 10:00:00",
                updated_at="2026-12-19 10:00:00",
            )
            add_audio(
                "audio_s2",
                type="sfx",
                version=1,
                path=str(data_root / "library" / "music" / "m2.wav"),
                license_status="unverified",
                status="ready",
                series_id="s2",
                metadata_json="{}",
                created_at="2026-12-19 10:01:00",
                updated_at="2026-12-19 10:01:00",
            )
            add_audio(
                "audio_global",
                type="voice",
                version=1,
                path=None,
                license_status="local_mit",
                status="ready",
                metadata_json="{}",
                created_at="2026-12-19 10:02:00",
            )
            add_audio(
                "audio_outside",
                type="music",
                version=1,
                path=str(outside),
                license_status="unverified",
                status="ready",
                series_id="s1",
                metadata_json="{}",
            )
            add_audio(
                "audio_traversal",
                type="music",
                version=1,
                path=str(data_root / ".." / "outside-secret.png"),
                license_status="unverified",
                status="ready",
                series_id="s1",
                metadata_json="{}",
            )
            add_audio(
                "audio_secret",
                type="music",
                version=1,
                path=str(secret_file),
                license_status="unverified",
                status="ready",
                series_id="s1",
                metadata_json="{}",
            )
            if link_out is not None:
                add_audio(
                    "audio_symlink",
                    type="music",
                    version=1,
                    path=str(link_out),
                    license_status="unverified",
                    status="ready",
                    series_id="s1",
                    metadata_json=json.dumps({"thumbnail_path": str(link_out)}),
                )
                add_audio(
                    "audio_symlink_inside",
                    type="music",
                    version=1,
                    path=str(link_in),
                    license_status="unverified",
                    status="ready",
                    series_id="s1",
                    metadata_json=json.dumps({"thumbnail_path": str(link_in)}),
                )

            db.execute(
                """INSERT INTO delivery_artifact(
                       id,episode_id,series_id,kind,version,path,sha256,size_bytes,
                       metadata_json,created_by,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "art_1",
                    "ep1",
                    "s1",
                    "srt",
                    1,
                    str(srt),
                    "a" * 64,
                    len(SRT_TEXT),
                    json.dumps({"note": "subs", "api_key": ARTIFACT_SECRET}),
                    "writer",
                    "2026-12-19 10:03:00",
                ),
            )
            db.execute(
                """INSERT INTO gen_render(
                       id,shot_id,series_id,type,version,job_id,status,stale,
                       output_path,engine,seed,frames,fps,lora_json,sampling_json,
                       refs_json,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "r_test1",
                    "shot1",
                    "s1",
                    "video",
                    1,
                    "job_1",
                    "succeeded",
                    0,
                    str(mp4),
                    "mock",
                    7,
                    294,
                    24.0,
                    "[]",
                    "{}",
                    "[]",
                    "2026-12-19 10:04:00",
                    "2026-12-19 10:04:00",
                ),
            )
            db.execute(
                """INSERT INTO gen_render(
                       id,shot_id,series_id,type,version,job_id,status,stale,
                       output_path,engine,seed,frames,fps,lora_json,sampling_json,
                       refs_json,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "r_frame",
                    "shot1",
                    "s1",
                    "first_frame",
                    1,
                    "job_2",
                    "succeeded",
                    0,
                    str(frame),
                    "mock",
                    8,
                    1,
                    24.0,
                    "[]",
                    "{}",
                    "[]",
                    "2026-12-19 10:05:00",
                    "2026-12-19 10:05:00",
                ),
            )
            db.execute(
                "INSERT INTO render(id,shot_id,prompt_id,version,path,status) VALUES(?,?,?,?,?,?)",
                ("r_core1", "shot1", None, 1, str(mp4), "succeeded"),
            )
            db.execute(
                """INSERT INTO voice_profile(
                       id,name,provider,consent_hash,consent_scope,expires_at,
                       revoked_at,status,ref_audio_path,role,language,metadata_json,
                       created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "voice_1",
                    "Ollie Voice",
                    "qwen3-tts",
                    "d" * 64,
                    "clone",
                    "2027-01-01",
                    None,
                    "active",
                    str(wav),
                    "ollie",
                    "en",
                    json.dumps({"note": "voice card"}),
                    "2026-12-19 10:06:00",
                    "2026-12-19 10:06:00",
                ),
            )

        yield {
            "env": env,
            "data_root": data_root,
            "sheet": sheet,
            "frame": frame,
            "wav": wav,
            "mp4": mp4,
            "srt": srt,
            "outside": outside,
            "secret_file": secret_file,
            "link_out": link_out,
            "link_in": link_in,
        }


def test_assets_list_detail_pagination_and_metadata(asset_env):
    env = asset_env["env"]
    expected_total = 10 + (2 if asset_env["link_in"] is not None else 0)
    listed = env.get("reader", "/assets")
    assert listed.status_code == 200, listed.text
    assert listed.headers["x-total-count"] == str(expected_total)
    items = listed.json()
    assert isinstance(items, list) and len(items) == expected_total
    ids = {item["id"] for item in items}
    assert {
        "audio_m1",
        "audio_global",
        "audio_outside",
        "audio_traversal",
        "audio_secret",
        "art_1",
        "r_test1",
        "r_frame",
        "r_core1",
        "voice_1",
    } <= ids
    assert "audio_s2" not in ids  # other series is hidden from s1 tokens
    for item in items:
        assert set(item) >= {"id", "kind", "type", "metadata", "content_url", "thumb_url"}
    by_id = {item["id"]: item for item in items}

    audio = by_id["audio_m1"]
    assert audio["kind"] == "audio_asset"
    assert audio["type"] == "music"
    assert audio["path"] == "library/music/m1.wav"
    assert audio["content_url"] == "/api/v1/assets/audio_m1/content"
    assert audio["thumb_url"] == "/api/v1/assets/audio_m1/thumb"
    assert audio["metadata"]["tags"] == ["jingle"]
    assert audio["metadata"]["token"] == "[REDACTED]"
    assert audio["metadata"]["source"]["api_key"] == "[REDACTED]"
    assert audio["metadata"]["thumbnail_path"] == "projects/s1/ep1/out/sheet.png"
    assert audio["metadata"]["outside_file_path"] is None

    artifact = by_id["art_1"]
    assert artifact["kind"] == "delivery_artifact"
    assert artifact["artifact_kind"] == "srt"
    assert artifact["metadata"]["api_key"] == "[REDACTED]"
    assert artifact["metadata"]["note"] == "subs"
    assert artifact["content_url"] == "/api/v1/assets/art_1/content"

    render = by_id["r_test1"]
    assert render["kind"] == "render" and render["type"] == "video"
    assert render["metadata"]["seed"] == 7
    assert render["metadata"]["frames"] == 294
    assert render["content_url"] == "/api/v1/assets/r_test1/content"
    core_render = by_id["r_core1"]
    assert core_render["kind"] == "render"
    assert core_render["series_id"] == "s1"

    voice = by_id["voice_1"]
    assert voice["kind"] == "voice_profile"
    assert voice["consent_hash_present"] is True
    assert "d" * 64 not in listed.text
    assert OUTSIDE_SECRET not in listed.text
    assert ARTIFACT_SECRET not in listed.text
    assert "key_hash" not in listed.text
    for token in env.tokens.values():
        assert token not in listed.text

    # detail by id from each source family
    for asset_id in ("audio_m1", "art_1", "r_test1", "r_frame", "r_core1", "voice_1"):
        response = env.get("reader", f"/assets/{asset_id}")
        assert response.status_code == 200, (asset_id, response.text)
        detail = response.json()
        assert detail["id"] == asset_id
        assert "metadata" in detail and "content_url" in detail and "thumb_url" in detail
        assert OUTSIDE_SECRET not in response.text
    missing = env.get("reader", "/assets/does-not-exist")
    assert missing.status_code == 404 and _code(missing) == "not_found"
    assert env.get("reader", "/assets/does-not-exist/thumb").status_code == 404
    assert env.get("reader", "/assets/does-not-exist/content").status_code == 404

    # kind filters
    only_artifacts = env.get("reader", "/assets", params={"kind": "delivery_artifact"})
    assert [item["id"] for item in only_artifacts.json()] == ["art_1"]
    only_music = env.get("reader", "/assets", params={"kind": "music"})
    music_rows = only_music.json()
    assert "audio_m1" in {item["id"] for item in music_rows}
    assert all(item["type"] == "music" for item in music_rows)
    assert "audio_s2" not in {item["id"] for item in music_rows}
    assert "audio_global" not in {item["id"] for item in music_rows}
    only_voices = env.get("reader", "/assets", params={"kind": "voice_profile"})
    assert [item["id"] for item in only_voices.json()] == ["voice_1"]
    only_renders = env.get("reader", "/assets", params={"kind": "render"})
    assert {item["id"] for item in only_renders.json()} == {
        "r_test1",
        "r_frame",
        "r_core1",
    }

    # pagination via limit/offset and response headers
    first = env.get("reader", "/assets", params={"limit": 5, "offset": 0})
    assert first.status_code == 200
    assert len(first.json()) == 5
    assert first.headers["x-total-count"] == str(expected_total)
    assert first.headers["x-limit"] == "5"
    assert first.headers["x-offset"] == "0"
    assert first.headers["x-next-offset"] == "5"
    collected: list[str] = []
    offset = 0
    while True:
        page = env.get("reader", "/assets", params={"limit": 5, "offset": offset})
        assert page.status_code == 200
        rows = page.json()
        collected.extend(item["id"] for item in rows)
        if "x-next-offset" not in page.headers:
            break
        offset = int(page.headers["x-next-offset"])
    assert len(collected) == expected_total
    assert len(set(collected)) == expected_total
    beyond = env.get("reader", "/assets", params={"offset": 50})
    assert beyond.status_code == 200 and beyond.json() == []
    assert beyond.headers["x-total-count"] == str(expected_total)
    assert env.get("reader", "/assets", params={"limit": 0}).status_code == 422
    assert env.get("reader", "/assets", params={"limit": 501}).status_code == 422
    assert env.get("reader", "/assets", params={"offset": -1}).status_code == 422


def test_assets_thumb_and_content_safe_files(asset_env):
    env = asset_env["env"]
    # raster thumb from metadata
    thumb = env.get("reader", "/assets/audio_m1/thumb")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/png"
    assert thumb.content == PNG_SHEET
    assert thumb.headers["x-content-type-options"] == "nosniff"
    # first frame render thumbnail
    frame_thumb = env.get("reader", "/assets/r_frame/thumb")
    assert frame_thumb.status_code == 200
    assert frame_thumb.headers["content-type"] == "image/png"
    assert frame_thumb.content == PNG_FRAME
    # symlink resolving inside data_root is safe
    if asset_env["link_in"] is not None:
        inside = env.get("reader", "/assets/audio_symlink_inside/thumb")
        assert inside.status_code == 200
        assert inside.headers["content-type"] == "image/png"
        assert inside.content == PNG_SHEET
    # non-image assets return the SVG placeholder
    for asset_id in ("art_1", "r_test1", "voice_1"):
        placeholder = env.get("reader", f"/assets/{asset_id}/thumb")
        assert placeholder.status_code == 200, asset_id
        assert placeholder.headers["content-type"].startswith("image/svg+xml")
        assert placeholder.text.lstrip().startswith("<svg")
        assert "<svg" in placeholder.text
    # content endpoint serves safe files with useful media types
    audio_content = env.get("reader", "/assets/audio_m1/content")
    assert audio_content.status_code == 200
    assert audio_content.headers["content-type"].startswith("audio/wav")
    assert audio_content.content == WAV_BYTES
    srt_content = env.get("reader", "/assets/art_1/content")
    assert srt_content.status_code == 200
    assert srt_content.headers["content-type"].startswith("text/plain")
    assert "Hello, Ollie!" in srt_content.text
    video_content = env.get("reader", "/assets/r_test1/content")
    assert video_content.status_code == 200
    assert video_content.headers["content-type"].startswith("video/mp4")
    assert video_content.content == MP4_BYTES
    core_content = env.get("reader", "/assets/r_core1/content")
    assert core_content.status_code == 200
    assert core_content.content == MP4_BYTES
    voice_content = env.get("reader", "/assets/voice_1/content")
    assert voice_content.status_code == 200
    assert voice_content.content == WAV_BYTES
    # asset without a file has no content URL and 404 on content
    global_item = env.get("reader", "/assets/audio_global").json()
    assert global_item["content_url"] is None
    assert env.get("reader", "/assets/audio_global/content").status_code == 404


def test_assets_list_filters_episode_license_status_status_source(asset_env):
    env = asset_env["env"]

    # episode_id matches direct episode owners and renders resolved via shot->episode
    by_episode = env.get("reader", "/assets", params={"episode_id": "ep1"})
    assert by_episode.status_code == 200, by_episode.text
    episode_ids = {item["id"] for item in by_episode.json()}
    assert episode_ids == {"audio_m1", "art_1", "r_test1", "r_frame", "r_core1"}
    assert by_episode.headers["x-total-count"] == "5"
    assert "x-next-offset" not in by_episode.headers
    assert all(item.get("episode_id") == "ep1" for item in by_episode.json())
    no_episode = env.get("reader", "/assets", params={"episode_id": "ep-missing"})
    assert no_episode.status_code == 200
    assert no_episode.json() == []
    assert no_episode.headers["x-total-count"] == "0"

    # license_status is only defined on audio_asset records (others do not match)
    local_mit = env.get("reader", "/assets", params={"license_status": "local_mit"})
    assert local_mit.status_code == 200
    assert [item["id"] for item in local_mit.json()] == ["audio_global"]
    unverified = env.get("reader", "/assets", params={"license_status": "unverified"})
    assert unverified.status_code == 200
    unverified_rows = unverified.json()
    assert "audio_m1" in {item["id"] for item in unverified_rows}
    assert all(
        item["kind"] == "audio_asset" and item["license_status"] == "unverified"
        for item in unverified_rows
    )
    assert {"art_1", "r_test1", "voice_1"}.isdisjoint(
        {item["id"] for item in unverified_rows}
    )
    assert unverified.headers["x-total-count"] == str(len(unverified_rows))
    verified = env.get("reader", "/assets", params={"license_status": "verified"})
    assert verified.status_code == 200
    assert verified.json() == [] and verified.headers["x-total-count"] == "0"

    # status matches each record family's own status field
    succeeded = env.get("reader", "/assets", params={"status": "succeeded"})
    assert succeeded.status_code == 200
    assert {item["id"] for item in succeeded.json()} == {
        "r_test1",
        "r_frame",
        "r_core1",
    }
    assert succeeded.headers["x-total-count"] == "3"
    ready = env.get("reader", "/assets", params={"status": "READY"})
    assert ready.status_code == 200
    ready_ids = {item["id"] for item in ready.json()}
    assert {"audio_m1", "art_1"} <= ready_ids
    assert {"r_test1", "r_frame", "r_core1", "voice_1"}.isdisjoint(ready_ids)
    active = env.get("reader", "/assets", params={"status": "active"})
    assert [item["id"] for item in active.json()] == ["voice_1"]

    # source identifies the aggregate record family
    source_artifacts = env.get("reader", "/assets", params={"source": "delivery_artifact"})
    assert source_artifacts.status_code == 200
    assert [item["id"] for item in source_artifacts.json()] == ["art_1"]
    source_renders = env.get("reader", "/assets", params={"source": "render"})
    assert {item["id"] for item in source_renders.json()} == {
        "r_test1",
        "r_frame",
        "r_core1",
    }
    source_audio = env.get("reader", "/assets", params={"source": "audio_asset"})
    assert all(item["kind"] == "audio_asset" for item in source_audio.json())
    source_voice = env.get("reader", "/assets", params={"source": "voice_profile"})
    assert [item["id"] for item in source_voice.json()] == ["voice_1"]

    # combined filters + pagination headers reflect the filtered total
    combined = env.get(
        "reader",
        "/assets",
        params={
            "kind": "render",
            "episode_id": "ep1",
            "status": "succeeded",
            "source": "render",
            "limit": 1,
        },
    )
    assert combined.status_code == 200, combined.text
    assert len(combined.json()) == 1
    assert combined.headers["x-total-count"] == "3"
    assert combined.headers["x-next-offset"] == "1"
    rest = env.get(
        "reader",
        "/assets",
        params={
            "kind": "render",
            "episode_id": "ep1",
            "status": "succeeded",
            "source": "render",
            "limit": 1,
            "offset": 1,
        },
    )
    assert rest.status_code == 200 and len(rest.json()) == 1
    collected = {combined.json()[0]["id"], rest.json()[0]["id"]}
    assert collected <= {"r_test1", "r_frame", "r_core1"}

    for field in ("kind", "episode_id", "license_status", "status", "source"):
        invalid = env.get("reader", "/assets", params={field: ""})
        assert invalid.status_code == 422, field
        assert _code(invalid) == "invalid_input"
        assert invalid.json()["details"]["fields"] == [field]
    too_long = env.get("reader", "/assets", params={"status": "x" * 121})
    assert too_long.status_code == 422 and _code(too_long) == "invalid_input"
    control = env.get("reader", "/assets", params={"source": "bad\x01value"})
    assert control.status_code == 422 and _code(control) == "invalid_input"


def test_assets_reject_traversal_secrets_and_escaping_symlinks(asset_env):
    env = asset_env["env"]
    unsafe_ids = ["audio_outside", "audio_traversal", "audio_secret"]
    if asset_env["link_out"] is not None:
        unsafe_ids.append("audio_symlink")
    for asset_id in unsafe_ids:
        detail = env.get("reader", f"/assets/{asset_id}")
        assert detail.status_code == 200, asset_id
        body = detail.json()
        assert body["path"] is None
        assert body["content_url"] is None
        assert OUTSIDE_BYTES.decode() not in detail.text
        assert SECRET_BYTES.decode() not in detail.text

        content = env.get("reader", f"/assets/{asset_id}/content")
        assert content.status_code == 404, asset_id
        assert content.content.find(OUTSIDE_BYTES) == -1
        assert content.content.find(SECRET_BYTES) == -1
        assert _code(content) == "not_found"

        thumb = env.get("reader", f"/assets/{asset_id}/thumb")
        assert thumb.status_code == 200, asset_id
        assert thumb.headers["content-type"].startswith("image/svg+xml")
        assert OUTSIDE_BYTES not in thumb.content
        assert SECRET_BYTES not in thumb.content
        assert thumb.content.find(OUTSIDE_BYTES) == -1
        assert thumb.content.find(SECRET_BYTES) == -1


def test_assets_auth_and_series_scope(asset_env):
    env = asset_env["env"]
    assert env.client.get("/api/v1/assets").status_code == 401
    assert env.client.get("/api/v1/assets/audio_m1").status_code == 401
    assert env.client.get("/api/v1/assets/audio_m1/thumb").status_code == 401
    assert env.client.get("/api/v1/assets/audio_m1/content").status_code == 401
    assert env.get("producer_only", "/assets").status_code == 403
    assert env.get("voice", "/assets").status_code == 403
    assert env.get("admin", "/assets").status_code == 200
    assert env.get("admin", "/assets/audio_m1/thumb").status_code == 200

    # s1-scoped tokens cannot see/detail/thumb s2 assets, but s2 tokens can.
    assert env.get("reader", "/assets/audio_s2").status_code == 403
    assert env.get("reader", "/assets/audio_s2/thumb").status_code == 403
    assert env.get("reader", "/assets/audio_s2/content").status_code == 403
    other_detail = env.get("other", "/assets/audio_s2")
    assert other_detail.status_code == 200
    assert other_detail.json()["id"] == "audio_s2"
    other_thumb = env.get("other", "/assets/audio_s2/thumb")
    assert other_thumb.status_code == 200
    assert other_thumb.headers["content-type"].startswith("image/svg+xml")
    other_list = env.get("other", "/assets")
    other_ids = {item["id"] for item in other_list.json()}
    assert "audio_s2" in other_ids
    assert "audio_global" in other_ids
    assert "audio_m1" not in other_ids
    assert "art_1" not in other_ids
