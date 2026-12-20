"""Integration tests: P1-7 embedded metadata wired into delivery flows."""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    FakeFfmpegRunner,
    add_review,
    create_approved_cut,
    make_clip,
    make_delivery_client,
    make_file,
    probe_media,
    require_ffmpeg,
    seed_render,
)

from app.delivery.embedded_metadata import MetadataError, read_mp4_metadata
from app.delivery.metadata_flow import (
    embed_png_metadata,
    metadata_embedding_enabled,
    metadata_payload,
    read_embedded_metadata,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_png(path: Path) -> None:
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"\x00" + bytes([255, 0, 0, 0, 255, 0]) + b"\x00" + bytes([0, 0, 255, 255, 255, 0])
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw))
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def _png_chunks(data: bytes):
    pos = 8
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        yield data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + length]
        pos += 12 + length


def test_metadata_switch_payload_and_png_roundtrip(monkeypatch, tmp_path):
    monkeypatch.delenv("TELA_EMBED_METADATA", raising=False)
    assert metadata_embedding_enabled() is True
    monkeypatch.setenv("TELA_EMBED_METADATA", "off")
    assert metadata_embedding_enabled() is False

    payload = metadata_payload(job_id="job_1", cut_id="cut_1", ignored=None, frames=294)
    assert payload == {"job_id": "job_1", "cut_id": "cut_1", "frames": 294}

    png = tmp_path / "cover.png"
    _make_png(png)
    before_idat = next(body for kind, body in _png_chunks(png.read_bytes()) if kind == b"IDAT")
    disabled = embed_png_metadata(png, payload)
    assert disabled["status"] == "disabled" and disabled["ok"] is False

    embedded = embed_png_metadata(png, payload, enabled=True)
    assert embedded["status"] == "embedded" and embedded["ok"] is True
    assert embedded["media_type"] == "png"
    read_back = read_embedded_metadata(png)
    assert read_back["recognized"] is True
    assert read_back["source"] == "embedded"
    assert read_back["data"]["job_id"] == "job_1"
    assert read_back["data"]["frames"] == 294
    # IDAT bytes remain byte-for-byte identical and decodable.
    after_idat = next(body for kind, body in _png_chunks(png.read_bytes()) if kind == b"IDAT")
    assert after_idat == before_idat
    assert zlib.decompress(after_idat)


def test_assemble_with_fake_runner_skips_embedded_metadata(dclient):
    clip = make_file(dclient, "clips/r1.mp4", "fake-bytes")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    fake = FakeFfmpegRunner(frames=294, duration=12.25)
    dclient.app.state.ffmpeg_runner = fake
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    embedded = body["embedded_metadata"]
    assert embedded["status"] == "skipped"
    assert embedded["reason"] == "runner_not_real"
    assert embedded["ok"] is False
    assert body["execution"]["embedded_metadata"] == embedded
    assert body["warnings"] == []
    assert body["artifact"]["sha256"] == _sha256(body["output"]["path"])


def test_assemble_real_embeds_metadata_and_endpoint_reads_back(dclient):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    embedded = body["embedded_metadata"]
    assert embedded["status"] == "embedded"
    assert embedded["ok"] is True
    assert embedded["media_type"] == "mp4"
    assert embedded["schema"] == "tela-studio.embedded/v1"

    output = Path(body["output"]["path"])
    assert body["artifact"]["sha256"] == _sha256(output)
    assert body["media"]["assembled"]["sha256"] == _sha256(output)
    parsed = read_mp4_metadata(output)
    assert parsed.recognized is True
    assert parsed.data["job_id"] == body["job_id"]
    assert parsed.data["cut_id"] == cut["id"]
    assert parsed.data["artifact_kind"] == "assembled_video"
    assert parsed.data["expected_frames"] == 294
    probe = probe_media(output)
    assert probe["ok"] and probe["has_video"] and probe["has_audio"]
    assert probe["frame_count"] == 294

    endpoint = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{body['artifact']['artifact_id']}/embedded-metadata"
    )
    assert endpoint.status_code == 200, endpoint.text
    doc = endpoint.json()
    assert doc["source"] == "embedded"
    assert doc["embedded"]["recognized"] is True
    assert doc["embedded"]["data"]["job_id"] == body["job_id"]
    assert doc["sidecar"]["executed"] is True


def test_assemble_disabled_env_skips_embedding(monkeypatch, dclient):
    require_ffmpeg(dclient.tmp_path)
    monkeypatch.setenv("TELA_EMBED_METADATA", "0")
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    embedded = body["embedded_metadata"]
    assert embedded["status"] == "disabled"
    assert embedded["reason"] == "env_disabled"
    output = Path(body["output"]["path"])
    assert body["artifact"]["sha256"] == _sha256(output)
    parsed = read_mp4_metadata(output)
    assert parsed.present is False and parsed.reason == "absent"


def test_assemble_metadata_failure_is_explicit_warning(monkeypatch, dclient):
    require_ffmpeg(dclient.tmp_path)
    from app.delivery import metadata_flow

    def _fail(*_args, **_kwargs):
        raise MetadataError("ffmpeg_failed", "simulated metadata failure")

    monkeypatch.setattr(metadata_flow, "write_mp4_metadata", _fail)
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    embedded = body["embedded_metadata"]
    assert embedded["status"] == "failed"
    assert embedded["reason"] == "ffmpeg_failed"
    assert "embedded_metadata_failed:ffmpeg_failed" in body["warnings"]
    output = Path(body["output"]["path"])
    assert body["artifact"]["sha256"] == _sha256(output)
    assert probe_media(output)["ok"] is True


def test_deliver_real_embeds_metadata_in_both_deliverables(dclient):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "burn_in": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["degraded"] is False
    assert body["video"]["real"] is True
    embedded = body["video"]["embedded_metadata"]
    for key in ("full_subs", "full_nosubs"):
        entry = embedded[key]
        assert entry["status"] == "embedded", entry
        path = Path(body["deliverables"][key]["path"])
        parsed = read_mp4_metadata(path)
        assert parsed.recognized is True
        assert parsed.data["delivery_id"] == body["delivery_id"]
        assert parsed.data["deliverable"] == key
        assert parsed.data["artifact_kind"] == "delivery_video"
        assert body["deliverables"][key]["sha256"] == _sha256(path)
    assert body["warnings"] == []
    assert body["checksums"]["verification"]["ok"] is True
    art_id = body["deliverables"]["full_nosubs"]["artifact_id"]
    endpoint = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{art_id}/embedded-metadata"
    )
    assert endpoint.status_code == 200, endpoint.text
    doc = endpoint.json()
    assert doc["source"] == "embedded"
    assert doc["embedded"]["data"]["deliverable"] == "full_nosubs"


def test_deliver_degraded_placeholder_skips_metadata(dclient):
    require_ffmpeg(dclient.tmp_path)
    dummy = make_file(dclient, "clips/dummy.mp4", "definitely not a video")
    seed_render(dclient, "r1", path=dummy)
    cut = create_approved_cut(dclient, ("r1",))
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["degraded"] is True
    embedded = body["video"]["embedded_metadata"]
    for key in ("full_subs", "full_nosubs"):
        assert embedded[key]["status"] == "skipped"
        assert embedded[key]["reason"] == "placeholder_not_media"
    assert body["warnings"] == []
