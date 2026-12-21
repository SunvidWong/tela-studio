"""Tests for embedded MP4 comment / PNG iTXt metadata (P1-7)."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from app.delivery.embedded_metadata import (
    DEFAULT_PNG_KEY,
    EMBEDDED_SCHEMA_ID,
    MetadataError,
    assert_no_secrets,
    build_ffprobe_comment_command,
    build_metadata_envelope,
    build_mp4_metadata_command,
    encode_png_itxt_chunk,
    find_secret_fields,
    parse_metadata_comment,
    read_mp4_metadata,
    read_png_all_itxt,
    read_png_itxt,
    read_png_itxt_map,
    serialize_metadata_comment,
    write_mp4_metadata,
    write_png_itxt,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
requires_ffmpeg = pytest.mark.skipif(
    not FFMPEG or not FFPROBE,
    reason="ffmpeg/ffprobe are not installed on this host",
)


# ---------------------------------------------------------------------------
# PNG helpers / fixtures
# ---------------------------------------------------------------------------


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _raw_itxt(
    keyword: str,
    text: bytes,
    *,
    flag: int = 0,
    method: int = 0,
    language: str = "",
    translated: str = "",
) -> bytes:
    data = (
        keyword.encode("ascii")
        + b"\x00"
        + bytes([flag, method])
        + language.encode("ascii")
        + b"\x00"
        + translated.encode("utf8")
        + b"\x00"
        + text
    )
    return _png_chunk(b"iTXt", data)


def make_png(path: Path, *, extra_chunks: list[bytes] | None = None) -> bytes:
    width, height = 2, 2
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # Two rows of RGB pixels with filter byte 0.
    raw = b"\x00" + bytes([255, 0, 0, 0, 255, 0]) + b"\x00" + bytes([0, 0, 255, 255, 255, 0])
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"tEXt", b"Author\x00Tela Studio")
        + b"".join(extra_chunks or [])
        + _png_chunk(b"IDAT", zlib.compress(raw))
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(png)
    return png


def _chunk_raws(data: bytes) -> list[tuple[bytes, bytes]]:
    pos = 8
    out = []
    while pos < len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        ctype = data[pos + 4 : pos + 8]
        raw = data[pos : pos + 12 + length]
        out.append((ctype, raw))
        pos += 12 + length
        if ctype == b"IEND":
            break
    return out


def test_png_itxt_write_read_ascii_chinese_multikey_and_preserves_idat(tmp_path):
    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    original = make_png(src)
    idat_before = [raw for ctype, raw in _chunk_raws(original) if ctype == b"IDAT"]
    text_before = [raw for ctype, raw in _chunk_raws(original) if ctype == b"tEXt"]

    info = write_png_itxt(src, dst, DEFAULT_PNG_KEY, '{"hello":"world"}')
    assert info["ok"] is True
    assert info["key"] == DEFAULT_PNG_KEY
    assert info["replaced"] is False
    assert read_png_itxt(dst, DEFAULT_PNG_KEY) == '{"hello":"world"}'
    assert read_png_itxt(dst, "missing") is None

    # IDAT and other chunks are byte-identical (no recompression).
    out = dst.read_bytes()
    assert out.startswith(b"\x89PNG\r\n\x1a\n")
    assert [raw for ctype, raw in _chunk_raws(out) if ctype == b"IDAT"] == idat_before
    assert [raw for ctype, raw in _chunk_raws(out) if ctype == b"tEXt"] == text_before
    chunk_types = [ctype for ctype, _raw in _chunk_raws(out)]
    assert chunk_types[-2:] == [b"iTXt", b"IEND"]

    chinese = json.dumps({"提示詞": "小葉在沙灘撿起貝殼。", "emoji": "🌊🎬"}, ensure_ascii=False)
    multi = tmp_path / "multi.png"
    write_png_itxt(src, multi, "tela_studio.meta", chinese)
    write_png_itxt(multi, multi, "second_key", "line1\nline2\n中文內容")
    assert read_png_itxt(multi, "tela_studio.meta") == chinese
    assert read_png_itxt(multi, "second_key") == "line1\nline2\n中文內容"
    entries = {entry.keyword: entry for entry in read_png_all_itxt(multi)}
    assert set(entries) == {"tela_studio.meta", "second_key"}
    assert entries["second_key"].compressed is False
    assert entries["second_key"].language_tag == ""
    assert entries["second_key"].translated_keyword == ""
    assert read_png_itxt_map(multi)["second_key"] == "line1\nline2\n中文內容"
    assert multi.read_bytes().count(b"IDAT") == 1


def test_png_itxt_replace_and_duplicate_policy(tmp_path):
    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    make_png(src)
    write_png_itxt(src, dst, "meta", "first")
    write_png_itxt(dst, dst, "other", "keep me")
    info = write_png_itxt(dst, dst, "meta", "second", replace=True)
    assert info["replaced"] is True
    assert info["in_place"] is True
    assert read_png_itxt(dst, "meta") == "second"
    assert read_png_itxt(dst, "other") == "keep me"
    assert len(read_png_all_itxt(dst)) == 2

    with pytest.raises(MetadataError) as exc:
        write_png_itxt(dst, dst, "meta", "third", replace=False)
    assert exc.value.code == "duplicate_key"
    assert read_png_itxt(dst, "meta") == "second"


def test_png_itxt_rejects_non_png_truncated_bad_crc_and_trailing(tmp_path):
    bad = tmp_path / "not.png"
    bad.write_bytes(b"GIF89a not a png")
    with pytest.raises(MetadataError) as exc:
        read_png_itxt(bad, "meta")
    assert exc.value.code == "not_png"
    with pytest.raises(MetadataError) as exc:
        write_png_itxt(bad, tmp_path / "out.png", "meta", "x")
    assert exc.value.code == "not_png"

    src = tmp_path / "src.png"
    data = make_png(src)
    truncated = tmp_path / "truncated.png"
    truncated.write_bytes(data[: len(data) - 20])
    with pytest.raises(MetadataError) as exc:
        read_png_itxt(truncated, "meta")
    assert exc.value.code == "png_truncated"

    # Flip one byte inside the IDAT payload -> CRC mismatch.
    idat_pos = data.index(b"IDAT")
    corrupt = bytearray(data)
    corrupt[idat_pos + 10] ^= 0xFF
    corrupted = tmp_path / "bad_crc.png"
    corrupted.write_bytes(bytes(corrupt))
    with pytest.raises(MetadataError) as exc:
        read_png_all_itxt(corrupted)
    assert exc.value.code == "png_crc_mismatch"

    trailing = tmp_path / "trailing.png"
    trailing.write_bytes(data + b"junk")
    with pytest.raises(MetadataError) as exc:
        read_png_itxt(trailing, "meta")
    assert exc.value.code == "png_trailing_data"

    no_iend = tmp_path / "no_iend.png"
    no_iend.write_bytes(data[: data.index(b"IEND") - 4])
    with pytest.raises(MetadataError) as exc:
        read_png_itxt(no_iend, "meta")
    assert exc.value.code in {"png_truncated", "not_png"}


def test_png_itxt_validation_and_limits(tmp_path):
    src = tmp_path / "src.png"
    make_png(src)
    for key in ["", "a" * 80, " leading", "trailing ", "double  space", "中文key", "bad\x00key"]:
        with pytest.raises(MetadataError) as exc:
            encode_png_itxt_chunk(key, "text")
        assert exc.value.code == "invalid_keyword", key
    with pytest.raises(MetadataError) as exc:
        write_png_itxt(src, tmp_path / "out.png", "meta", "x" * 11, max_text_bytes=10)
    assert exc.value.code == "png_text_too_large"
    assert exc.value.details["size_bytes"] == 11
    with pytest.raises(MetadataError) as exc:
        write_png_itxt(src, tmp_path / "out.png", "meta", 123)  # type: ignore[arg-type]
    assert exc.value.code == "invalid_text"
    with pytest.raises(MetadataError) as exc:
        write_png_itxt(tmp_path / "gone.png", tmp_path / "out.png", "meta", "x")
    assert exc.value.code == "source_missing"


def test_png_itxt_read_compressed_and_unsupported_flag(tmp_path):
    compressed_path = tmp_path / "compressed.png"
    raw_text = "壓縮的 iTXt 文字 compressed".encode()
    make_png(
        compressed_path,
        extra_chunks=[_raw_itxt("packed", zlib.compress(raw_text), flag=1)],
    )
    entry = read_png_all_itxt(compressed_path)[0]
    assert entry.keyword == "packed"
    assert entry.compressed is True
    assert entry.text == "壓縮的 iTXt 文字 compressed"

    unsupported = tmp_path / "flag2.png"
    make_png(unsupported, extra_chunks=[_raw_itxt("weird", b"data", flag=2)])
    with pytest.raises(MetadataError) as exc:
        read_png_all_itxt(unsupported)
    assert exc.value.code == "unsupported_itxt_compression"

    bad_utf8 = tmp_path / "bad_utf8.png"
    make_png(bad_utf8, extra_chunks=[_raw_itxt("bad", b"\xff\xfe", flag=0)])
    with pytest.raises(MetadataError) as exc:
        read_png_all_itxt(bad_utf8)
    assert exc.value.code == "png_invalid_utf8"

    # Writing a different key must preserve an existing compressed iTXt raw.
    out = tmp_path / "out.png"
    write_png_itxt(compressed_path, out, "meta", "hello")
    entries = {entry.keyword: entry for entry in read_png_all_itxt(out)}
    assert set(entries) == {"packed", "meta"}
    assert entries["packed"].text == "壓縮的 iTXt 文字 compressed"


# ---------------------------------------------------------------------------
# MP4 metadata pure logic / argv
# ---------------------------------------------------------------------------


def test_serialize_and_parse_metadata_comment_roundtrip():
    metadata = {
        "job_id": "job_123",
        "prompt": "小葉在沙灘撿起貝殼。",
        "cut_id": "cut_a",
        "nested": {"seed": 42, "tags": ["a", "b"]},
        "created": "2026-01-02T03:04:05Z",
    }
    comment = serialize_metadata_comment(metadata)
    assert "ensure_ascii" not in comment
    assert "小葉在沙灘撿起貝殼。" in comment  # UTF-8 kept verbatim
    assert " " not in comment  # compact JSON
    parsed_json = json.loads(comment)
    assert parsed_json == {"schema": EMBEDDED_SCHEMA_ID, "data": metadata}
    assert build_metadata_envelope(metadata) == parsed_json

    result = parse_metadata_comment(comment)
    assert result.present is True
    assert result.recognized is True
    assert bool(result) is True
    assert result.data == metadata
    assert result.schema == EMBEDDED_SCHEMA_ID
    assert result.to_dict()["recognized"] is True


def test_parse_metadata_comment_handles_absent_foreign_and_bad_payloads():
    absent = parse_metadata_comment(None)
    assert absent.present is False and absent.recognized is False
    assert absent.reason == "absent"
    blank = parse_metadata_comment("   ")
    assert blank.present is False

    plain = parse_metadata_comment("made with some other tool")
    assert plain.present is True and plain.recognized is False
    assert plain.raw == "made with some other tool"
    assert plain.reason == "not_json"
    assert plain.data is None

    foreign = parse_metadata_comment('{"foo":1}')
    assert foreign.recognized is False and foreign.reason == "not_project_json"

    wrong_schema = parse_metadata_comment('{"schema":"tela-studio.embedded/v99","data":{}}')
    assert wrong_schema.recognized is False
    assert wrong_schema.reason == "unsupported_schema"
    assert wrong_schema.schema == "tela-studio.embedded/v99"

    bad_data = parse_metadata_comment(json.dumps({"schema": EMBEDDED_SCHEMA_ID, "data": [1]}))
    assert bad_data.recognized is False and bad_data.reason == "invalid_payload"


def test_metadata_size_and_secret_guards():
    assert find_secret_fields({"job_id": "j1", "prompt": "no secrets here"}) == []
    assert find_secret_fields({"api_key": "abc"}) == ["api_key"]
    assert find_secret_fields({"nested": {"password": "x"}}) == ["nested.password"]
    assert find_secret_fields({"items": [{"access_token": "x"}]}) == ["items[0].access_token"]
    assert find_secret_fields({"note": "Bearer abcdefghijklmnop"}) == ["note"]
    assert find_secret_fields({"note": "-----BEGIN RSA PRIVATE KEY-----"}) == ["note"]
    assert find_secret_fields({"note": "sk-abcdefghijklmnopqrst"}) == ["note"]
    for payload in [
        {"api_key": "abc"},
        {"secret": "shh"},
        {"authorization": "whatever"},
        {"nested": {"token": "abc"}},
        {"prompt": "Bearer abcdefghijklmnop"},
    ]:
        with pytest.raises(MetadataError) as exc:
            assert_no_secrets(payload)
        assert exc.value.code == "secret_detected"

    with pytest.raises(MetadataError) as exc:
        serialize_metadata_comment({"token": "abc"})
    assert exc.value.code == "secret_detected"
    assert "token" in exc.value.details["fields"]

    with pytest.raises(MetadataError) as exc:
        serialize_metadata_comment({"prompt": "x" * 50}, max_bytes=20)
    assert exc.value.code == "metadata_too_large"
    assert exc.value.details["size_bytes"] > 20
    with pytest.raises(MetadataError) as exc:
        serialize_metadata_comment({"bad": float("nan")})
    assert exc.value.code == "invalid_metadata"
    with pytest.raises(MetadataError) as exc:
        serialize_metadata_comment({"bad": object()})  # type: ignore[dict-item]
    assert exc.value.code == "invalid_metadata"
    with pytest.raises(MetadataError) as exc:
        serialize_metadata_comment(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert exc.value.code == "invalid_metadata"


def test_mp4_and_ffprobe_command_builders():
    argv = build_mp4_metadata_command(
        Path("/tmp/src.mp4"),
        "/tmp/dst.mp4",
        '{"schema":"x"}',
        ffmpeg_bin="/opt/ffmpeg",
    )
    assert argv[0] == "/opt/ffmpeg"
    assert Path(argv[argv.index("-i") + 1]) == Path("/tmp/src.mp4")
    assert argv[argv.index("-map") + 1] == "0"
    assert argv[argv.index("-map_metadata") + 1] == "0"
    assert argv[argv.index("-c") + 1] == "copy"
    assert argv[argv.index("-movflags") + 1] == "+faststart"
    assert argv[argv.index("-metadata") + 1] == 'comment={"schema":"x"}'
    assert Path(argv[-1]) == Path("/tmp/dst.mp4")
    assert argv.count("-i") == 1
    assert not any(token in {"|", "&&", ";"} for token in argv)

    stripped = build_mp4_metadata_command(
        "/tmp/src.mp4", "/tmp/dst.mp4", "c", keep_existing=False, ffmpeg_bin="ffmpeg"
    )
    assert stripped[0] == "ffmpeg"
    assert stripped[stripped.index("-map_metadata") + 1] == "-1"
    assert stripped[stripped.index("-c") + 1] == "copy"

    probe = build_ffprobe_comment_command(Path("/tmp/a.mp4"), ffprobe_bin="/opt/ffprobe")
    assert probe[0] == "/opt/ffprobe"
    assert probe[probe.index("-show_entries") + 1] == "format_tags=comment"
    assert probe[probe.index("-of") + 1] == "json"
    assert Path(probe[-1]) == Path("/tmp/a.mp4")


def test_mp4_helpers_structured_errors_without_ffmpeg(tmp_path):
    missing = tmp_path / "gone.mp4"
    with pytest.raises(MetadataError) as exc:
        write_mp4_metadata(missing, tmp_path / "out.mp4", {"job_id": "j"})
    assert exc.value.code == "source_missing"
    with pytest.raises(MetadataError) as exc:
        read_mp4_metadata(missing)
    assert exc.value.code == "source_missing"
    with pytest.raises(MetadataError) as exc:
        write_mp4_metadata(missing, tmp_path / "out.mp4", {"api_key": "x"})
    assert exc.value.code == "source_missing"

    src = tmp_path / "src.mp4"
    src.write_bytes(b"not a real mp4")
    with pytest.raises(MetadataError) as exc:
        write_mp4_metadata(
            src, tmp_path / "out.mp4", {"api_key": "secret"}, ffmpeg_bin="/nonexistent/ffmpeg"
        )
    assert exc.value.code == "secret_detected"
    with pytest.raises(MetadataError) as exc:
        write_mp4_metadata(
            src, tmp_path / "out.mp4", {"job_id": "j"}, ffmpeg_bin="/nonexistent/ffmpeg"
        )
    assert exc.value.code == "ffmpeg_unavailable"
    assert not (tmp_path / "out.mp4").exists()
    assert list(tmp_path.glob(".*.meta-*")) == []
    with pytest.raises(MetadataError) as exc:
        read_mp4_metadata(src, ffprobe_bin="/nonexistent/ffprobe")
    assert exc.value.code == "ffprobe_unavailable"


# ---------------------------------------------------------------------------
# Real ffmpeg round-trip (skipped when ffmpeg/ffprobe are missing)
# ---------------------------------------------------------------------------


def _run(argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=check)


def _probe(path: Path) -> dict:
    proc = _run(
        [
            FFPROBE or "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ]
    )
    return json.loads(proc.stdout or "{}")


def _stream_md5(path: Path, stream: str) -> str:
    proc = _run(
        [
            FFMPEG or "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            stream,
            "-c",
            "copy",
            "-f",
            "md5",
            "-",
        ]
    )
    return proc.stdout.strip()


@pytest.fixture
def tiny_mp4(tmp_path):
    if not FFMPEG or not FFPROBE:
        pytest.skip("ffmpeg/ffprobe are not installed")
    path = tmp_path / "tiny.mp4"
    proc = _run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x120:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-metadata",
            "title=Demo Title",
            "-metadata",
            "artist=Tela QA",
            "-metadata",
            "comment=plain legacy comment",
            str(path),
        ],
        check=False,
    )
    if proc.returncode != 0 or not path.is_file():
        pytest.skip(f"ffmpeg could not generate tiny mp4: {proc.stderr[-300:]}")
    return path


@requires_ffmpeg
def test_mp4_write_read_keeps_metadata_and_stream_copy(tmp_path, tiny_mp4):
    src = tiny_mp4
    dst = tmp_path / "tagged.mp4"
    metadata = {
        "job_id": "job_123",
        "cut_id": "cut_a",
        "prompt": "小葉在沙灘撿起貝殼，阿海走過來搭話。",
        "prompt_language": "zh-Hant",
        "nested": {"seed": 42, "tags": ["a", "b"]},
        "created": "2026-01-02T03:04:05Z",
    }
    info = write_mp4_metadata(src, dst, metadata, ffmpeg_bin=FFMPEG, timeout=60)
    assert info["ok"] is True
    assert info["schema"] == EMBEDDED_SCHEMA_ID
    assert info["in_place"] is False
    assert info["comment_bytes"] == len(serialize_metadata_comment(metadata).encode("utf8"))
    assert dst.stat().st_size > 0

    result = read_mp4_metadata(dst, ffprobe_bin=FFPROBE)
    assert result.present and result.recognized
    assert result.data == metadata
    assert result.schema == EMBEDDED_SCHEMA_ID

    # Other tags preserved; comment replaced with our compact JSON envelope.
    tags = _probe(dst)["format"]["tags"]
    tags_ci = {key.casefold(): value for key, value in tags.items()}
    assert tags_ci["title"] == "Demo Title"
    assert tags_ci["artist"] == "Tela QA"
    assert tags_ci["comment"].startswith('{"schema":"tela-studio.embedded/v1"')

    # Read legacy comment on the source file: raw kept, not recognized.
    legacy = read_mp4_metadata(src, ffprobe_bin=FFPROBE)
    assert legacy.present is True
    assert legacy.recognized is False
    assert legacy.raw == "plain legacy comment"

    # No comment at all -> absent without error.
    nocomment = tmp_path / "nocomment.mp4"
    _run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src),
            "-map",
            "0",
            "-map_metadata",
            "-1",
            "-c",
            "copy",
            str(nocomment),
        ]
    )
    absent = read_mp4_metadata(nocomment, ffprobe_bin=FFPROBE)
    assert absent.present is False and absent.recognized is False and absent.raw is None

    # Stream copy (no re-encode): codecs/dimensions/frame counts/durations and
    # per-stream packet hashes are unchanged.
    before = _probe(src)
    after = _probe(dst)
    before_video = next(s for s in before["streams"] if s["codec_type"] == "video")
    after_video = next(s for s in after["streams"] if s["codec_type"] == "video")
    before_audio = next(s for s in before["streams"] if s["codec_type"] == "audio")
    after_audio = next(s for s in after["streams"] if s["codec_type"] == "audio")
    for key in ("codec_name", "width", "height", "pix_fmt", "nb_frames"):
        assert after_video.get(key) == before_video.get(key), key
    for key in ("codec_name", "sample_rate", "channels"):
        assert after_audio.get(key) == before_audio.get(key), key
    assert float(after["format"]["duration"]) == pytest.approx(
        float(before["format"]["duration"]), abs=0.05
    )
    assert float(after_video["duration"]) == pytest.approx(
        float(before_video["duration"]), abs=0.05
    )
    assert _stream_md5(dst, "0:v:0") == _stream_md5(src, "0:v:0")
    assert _stream_md5(dst, "0:a:0") == _stream_md5(src, "0:a:0")


@requires_ffmpeg
def test_mp4_in_place_overwrite_and_keep_existing_false(tmp_path, tiny_mp4):
    work = tmp_path / "inplace.mp4"
    shutil.copyfile(tiny_mp4, work)
    first = {"job_id": "job_1", "prompt": "第一次寫入"}
    write_mp4_metadata(work, work, first, ffmpeg_bin=FFMPEG, timeout=60)
    result = read_mp4_metadata(work, ffprobe_bin=FFPROBE)
    assert result.recognized and result.data == first
    assert list(tmp_path.glob(".*.meta-*")) == []

    second = {"job_id": "job_2", "prompt": "第二次寫入覆盖", "revision": 2}
    info = write_mp4_metadata(work, work, second, ffmpeg_bin=FFMPEG, timeout=60)
    assert info["in_place"] is True
    result2 = read_mp4_metadata(work, ffprobe_bin=FFPROBE)
    assert result2.recognized and result2.data == second
    tags = {key.casefold(): value for key, value in _probe(work)["format"]["tags"].items()}
    assert tags["title"] == "Demo Title"  # existing tags survive in-place rewrite
    assert list(tmp_path.glob(".*.meta-*")) == []

    stripped = tmp_path / "stripped.mp4"
    write_mp4_metadata(
        tiny_mp4,
        stripped,
        {"job_id": "job_3"},
        keep_existing=False,
        ffmpeg_bin=FFMPEG,
        timeout=60,
    )
    stripped_tags = {
        key.casefold(): value for key, value in _probe(stripped)["format"]["tags"].items()
    }
    assert "title" not in stripped_tags
    assert "artist" not in stripped_tags
    assert read_mp4_metadata(stripped, ffprobe_bin=FFPROBE).data == {"job_id": "job_3"}
