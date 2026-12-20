"""Tests for app.engine.tela_caps (binary feature probe + CUDA runtime inference).

All fixtures are temporary files with synthetic ASCII markers; no real tela
binary, GPU, network or subprocess is touched.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.engine.tela_caps import (
    DEFAULT_FEATURES,
    SCHEME_VERSION,
    UNKNOWN,
    CapabilityEvidence,
    FeatureSpec,
    cache_key,
    default_cache_file,
    default_reader,
    inspect_tela_binary,
    probe_tela_capabilities,
    to_capability_hints,
)


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _feature_names():
    return {spec.name for spec in DEFAULT_FEATURES}


# ---------------------------------------------------------------------------
# Candidate table sanity / provenance
# ---------------------------------------------------------------------------
def test_default_features_are_unique_and_documented():
    names = [spec.name for spec in DEFAULT_FEATURES]
    assert len(names) == len(set(names))
    for spec in DEFAULT_FEATURES:
        assert spec.needles, spec.name
        assert all(isinstance(needle, bytes) and needle for needle in spec.needles)
        assert spec.summary, spec.name
        assert spec.source, spec.name
    # Core candidates come from our own probe / report facts.
    assert {
        "allow_local_paths",
        "spark_reblock_reuse",
        "upscaler",
        "latent_upscaler",
        "controlnet",
        "dial",
        "extend",
        "dub",
        "guidance",
        "spectral",
        "step_cache",
        "nvenc",
        "allow_legacy_render",
    } <= set(names)


def test_feature_spec_custom_table(tmp_path):
    spec = FeatureSpec(name="custom", needles=(b"hello-marker",), source="test")
    binary = _write(tmp_path / "tela.exe", b"\x00hello-marker\x01")
    evidence = probe_tela_capabilities(binary, specs=[spec])
    assert evidence.features == {"custom": True}
    assert evidence.evidence == {"custom": ("tela.exe:hello-marker",)}


# ---------------------------------------------------------------------------
# Feature detection basics
# ---------------------------------------------------------------------------
def test_features_true_false_and_evidence(tmp_path):
    binary = _write(
        tmp_path / "tela.exe",
        b"\x00\x01prefix --controlnet middle h264_nvenc /v1/videos --spark-reblock-reuse\x02\xff",
    )
    evidence = probe_tela_capabilities(binary)
    assert evidence.ok is True
    assert evidence.error is None
    assert evidence.error_code is None
    assert evidence.cached is False
    assert evidence.features["controlnet"] is True
    assert evidence.features["nvenc"] is True
    assert evidence.features["v1_videos"] is True
    assert evidence.features["spark_reblock_reuse"] is True
    assert evidence.features["spectral"] is False
    assert evidence.features["allow_local_paths"] is False
    assert set(evidence.features) == _feature_names()
    assert "tela.exe:--controlnet" in evidence.evidence["controlnet"]
    assert evidence.evidence["spectral"] == ()
    assert evidence.binary_path == str(binary)
    assert evidence.real_path == os.path.realpath(binary)
    assert evidence.size == binary.stat().st_size
    assert evidence.mtime_ns == binary.stat().st_mtime_ns
    assert evidence.probed_at > 0
    assert evidence.scheme_version == SCHEME_VERSION
    assert str(binary) in evidence.files_scanned
    assert any("scanned" in note for note in evidence.notes)


def test_binary_garbage_does_not_invent_features(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"\x00\xff\x01hello world nothing to see\x02\xfe")
    evidence = probe_tela_capabilities(binary)
    assert set(evidence.features) == _feature_names()
    assert all(value is False for value in evidence.features.values())
    assert all(hits == () for hits in evidence.evidence.values())


def test_case_insensitive_marker_matching(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"\x00\xffLITECA\x01\x02Step-Cache\x03\xff")
    evidence = probe_tela_capabilities(binary)
    assert evidence.features["step_cache"] is True
    assert any("liteca" in hit.lower() for hit in evidence.evidence["step_cache"])


def test_needle_split_across_chunk_boundary(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"abc--controlnetdefgh--dialxyz")
    evidence = probe_tela_capabilities(binary, chunk_size=4)
    assert evidence.features["controlnet"] is True
    assert evidence.features["dial"] is True
    assert evidence.features["spectral"] is False


def test_short_read_reader_still_matches_boundary(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"0123456789--controlnet9876543210")
    data = binary.read_bytes()

    def short_reader(path, offset, size):
        return data[offset : offset + 2]

    evidence = probe_tela_capabilities(binary, reader=short_reader)
    assert evidence.features["controlnet"] is True
    assert evidence.features["spectral"] is False


def test_reader_injection_is_used_and_cached_on_second_call(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial --window-frames 141")
    calls = []

    def counting_reader(path, offset, size):
        calls.append((path, offset, size))
        return default_reader(path, offset, size)

    cache = {}
    first = probe_tela_capabilities(binary, cache=cache, reader=counting_reader)
    assert first.features["dial"] is True
    assert first.features["windowed"] is True
    assert first.cached is False
    assert calls
    assert calls[0][0] == binary
    assert calls[0][1] == 0
    call_count = len(calls)

    second = probe_tela_capabilities(binary, cache=cache, reader=counting_reader)
    assert second.cached is True
    assert second.features == first.features
    assert len(calls) == call_count  # cache hit did not re-read the binary


# ---------------------------------------------------------------------------
# Structured errors: missing / directory / empty / permission / read errors
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "setup,expected_code",
    [
        ("missing", "missing_binary"),
        ("directory", "not_a_file"),
        ("empty", "empty_binary"),
    ],
)
def test_structured_input_errors(tmp_path, setup, expected_code):
    if setup == "missing":
        target = tmp_path / "does-not-exist.exe"
    elif setup == "directory":
        target = tmp_path / "tela-dir"
        target.mkdir()
    else:
        target = _write(tmp_path / "tela.exe", b"")
    evidence = probe_tela_capabilities(target)
    assert evidence.ok is False
    assert evidence.error_code == expected_code
    assert evidence.error
    assert set(evidence.features) == _feature_names()
    assert all(value == UNKNOWN for value in evidence.features.values())
    assert all(hits == () for hits in evidence.evidence.values())
    assert evidence.cuda_version == UNKNOWN
    # Evidence is JSON-serialisable even on errors.
    json.dumps(evidence.to_dict())


def test_permission_error_from_reader_is_structured(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial--controlnet")

    def deny_reader(path, offset, size):
        raise PermissionError("access denied")

    evidence = probe_tela_capabilities(binary, reader=deny_reader)
    assert evidence.ok is False
    assert evidence.error_code == "permission_denied"
    assert "access denied" in evidence.error
    assert all(value == UNKNOWN for value in evidence.features.values())


def test_oserror_from_reader_is_structured(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial--controlnet")

    def broken_reader(path, offset, size):
        raise OSError("disk went away")

    evidence = probe_tela_capabilities(binary, reader=broken_reader)
    assert evidence.ok is False
    assert evidence.error_code == "read_error"
    assert "disk went away" in evidence.error


def test_partial_read_keeps_found_true_and_rest_unknown(tmp_path):
    data = b"--dial" + b"x" * 40
    binary = _write(tmp_path / "tela.exe", data)

    def fail_after_first_chunk(path, offset, size):
        if offset == 0:
            return data[:8]
        raise OSError("disk error mid-scan")

    evidence = probe_tela_capabilities(binary, reader=fail_after_first_chunk, chunk_size=8)
    assert evidence.ok is False
    assert evidence.error_code == "read_error"
    assert evidence.features["dial"] is True
    assert evidence.features["spectral"] == UNKNOWN
    assert evidence.features["controlnet"] == UNKNOWN


def test_non_bytes_reader_result_is_structured(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial")

    def bad_reader(path, offset, size):
        return "not bytes"  # type: ignore[return-value]

    evidence = probe_tela_capabilities(binary, reader=bad_reader)
    assert evidence.ok is False
    assert evidence.error_code == "read_error"


# ---------------------------------------------------------------------------
# Chunk budget, companions and extra files
# ---------------------------------------------------------------------------
def test_max_bytes_truncation_marks_unmatched_unknown_and_skips_cache(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--controlnet" + b"x" * 100)
    cache = {}
    evidence = probe_tela_capabilities(binary, cache=cache, max_bytes=20, chunk_size=8)
    assert evidence.ok is True
    assert evidence.features["controlnet"] is True
    assert evidence.features["spectral"] == UNKNOWN
    assert evidence.features["nvenc"] == UNKNOWN
    assert any("truncat" in note for note in evidence.notes)
    assert cache == {}  # incomplete scan is not cached

    again = probe_tela_capabilities(binary, cache=cache, max_bytes=20, chunk_size=8)
    assert again.cached is False


def test_extra_files_are_scanned(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"nothing here")
    extra = _write(tmp_path / "tela-extra.bin", b"\x00--spectral\x01--guidance stages")
    evidence = probe_tela_capabilities(binary, extra_files=["tela-extra.bin"])
    assert evidence.features["spectral"] is True
    assert evidence.features["guidance"] is True
    assert evidence.features["controlnet"] is False
    assert str(extra) in evidence.files_scanned


def test_missing_extra_file_marks_unmatched_unknown(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial")
    evidence = probe_tela_capabilities(binary, extra_files=["missing-extra.bin"])
    assert evidence.ok is True  # structured note, not a hard error
    assert evidence.features["dial"] is True
    assert evidence.features["spectral"] == UNKNOWN
    assert any("scan target missing" in note for note in evidence.notes)


def test_companion_tela_dll_is_scanned_but_cuda_dlls_are_not(tmp_path):
    _write(tmp_path / "tela.exe", b"main binary without markers")
    _write(tmp_path / "tela.dll", b"\x00--dial\x01")
    _write(tmp_path / "cudart64_12.dll", b"--spectral --controlnet")  # must not feed feature scan
    evidence = probe_tela_capabilities(tmp_path / "tela.exe")
    assert evidence.features["dial"] is True
    assert evidence.features["spectral"] is False
    assert evidence.features["controlnet"] is False
    assert evidence.cuda_version == "12"
    scanned_names = {Path(path).name for path in evidence.files_scanned}
    assert scanned_names == {"tela.exe", "tela.dll"}


def test_single_exe_without_companions_is_complete(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial")
    evidence = probe_tela_capabilities(binary)
    assert evidence.ok is True
    assert evidence.features["dial"] is True
    assert evidence.features["spectral"] is False
    assert not any("scan target" in note for note in evidence.notes)


# ---------------------------------------------------------------------------
# Cache: dict and file, invalidation on mtime / size / scheme_version
# ---------------------------------------------------------------------------
def test_cache_dict_hit_and_mtime_size_invalidation(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--controlnet")
    cache = {}
    st = binary.stat()
    expected_key = cache_key(os.path.realpath(binary), st.st_mtime_ns, st.st_size, SCHEME_VERSION)

    first = probe_tela_capabilities(binary, cache=cache)
    assert first.cached is False
    assert expected_key in cache
    hit = probe_tela_capabilities(binary, cache=cache)
    assert hit.cached is True
    assert hit.features == first.features

    # mtime change -> new key -> miss
    os.utime(binary, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    mtime_changed = probe_tela_capabilities(binary, cache=cache)
    assert mtime_changed.cached is False
    assert mtime_changed.mtime_ns != st.st_mtime_ns

    # size change -> miss
    with binary.open("ab") as handle:
        handle.write(b" --dial")
    size_changed = probe_tela_capabilities(binary, cache=cache)
    assert size_changed.cached is False
    assert size_changed.size == binary.stat().st_size
    assert size_changed.features["dial"] is True


def test_cache_scheme_version_change_is_miss(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial")
    cache = {}
    st = binary.stat()
    old_key = cache_key(os.path.realpath(binary), st.st_mtime_ns, st.st_size, SCHEME_VERSION - 1)
    cache[old_key] = {"features": {"dial": True}, "scheme_version": SCHEME_VERSION - 1}
    evidence = probe_tela_capabilities(binary, cache=cache)
    assert evidence.cached is False
    assert evidence.scheme_version == SCHEME_VERSION


def test_cache_file_roundtrip_and_corruption_recovery(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--controlnet")
    cache_file = tmp_path / "cache" / "tela_caps_cache.json"

    first = probe_tela_capabilities(binary, cache=cache_file)
    assert first.cached is False
    assert cache_file.exists()
    entries = json.loads(cache_file.read_text(encoding="utf8"))
    assert len(entries) == 1
    stored = next(iter(entries.values()))
    assert stored["features"]["controlnet"] is True

    second = probe_tela_capabilities(binary, cache=cache_file)
    assert second.cached is True
    assert second.features == first.features

    # Corrupted cache file is ignored and rewritten with a valid entry.
    cache_file.write_text("{not-json", encoding="utf8")
    third = probe_tela_capabilities(binary, cache=cache_file)
    assert third.cached is False
    assert third.features["controlnet"] is True
    assert isinstance(json.loads(cache_file.read_text(encoding="utf8")), dict)


def test_errors_are_not_cached(tmp_path):
    cache = {}
    missing = probe_tela_capabilities(tmp_path / "missing.exe", cache=cache)
    assert missing.ok is False
    assert cache == {}

    empty = _write(tmp_path / "empty.exe", b"")
    probe_tela_capabilities(empty, cache=cache)
    assert cache == {}


def test_default_cache_file_under_data_root(tmp_path):
    assert default_cache_file(tmp_path) == tmp_path / "cache" / "tela_caps_cache.json"
    assert str(tmp_path) in str(default_cache_file(tmp_path))


# ---------------------------------------------------------------------------
# CUDA runtime inference from sibling DLL/SO names
# ---------------------------------------------------------------------------
def test_inspect_windows_cudart_cublas_cudnn(tmp_path):
    _write(tmp_path / "tela.exe", b"x")
    _write(tmp_path / "cudart64_12.dll", b"")
    _write(tmp_path / "cublasLt64_12.dll", b"")
    _write(tmp_path / "cudnn64_9.dll", b"")
    info = inspect_tela_binary(tmp_path / "tela.exe")
    assert info.cuda_version == "12"
    assert info.binary_dir == str(tmp_path)
    assert set(info.runtime_files) == {"cudart64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"}
    assert any("cudart" in note for note in info.notes)
    assert any("cuDNN" in note for note in info.notes)


def test_inspect_multiple_majors_prefers_cudart_highest(tmp_path):
    _write(tmp_path / "tela.exe", b"x")
    _write(tmp_path / "cudart64_12.dll", b"")
    _write(tmp_path / "cudart64_13.dll", b"")
    _write(tmp_path / "cublas64_11.dll", b"")
    info = inspect_tela_binary(tmp_path / "tela.exe")
    assert info.cuda_version == "13"
    assert any("multiple CUDA runtime majors" in note for note in info.notes)


def test_inspect_cublas_fallback_when_no_cudart(tmp_path):
    _write(tmp_path / "tela.exe", b"x")
    _write(tmp_path / "cublas64_11.dll", b"")
    info = inspect_tela_binary(tmp_path / "tela.exe")
    assert info.cuda_version == "11"
    assert any("cublas filename" in note for note in info.notes)


def test_inspect_cudnn_only_is_unknown_without_wrong_inference(tmp_path):
    _write(tmp_path / "tela.exe", b"x")
    _write(tmp_path / "cudnn64_9.dll", b"")
    info = inspect_tela_binary(tmp_path / "tela.exe")
    assert info.cuda_version == UNKNOWN
    assert info.runtime_files == ("cudnn64_9.dll",)
    assert any("not used for CUDA major inference" in note for note in info.notes)


def test_inspect_linux_libcudart_variants(tmp_path):
    _write(tmp_path / "tela", b"x")
    _write(tmp_path / "libcudart.so.13", b"")
    _write(tmp_path / "libcublas.so.13.2", b"")
    info = inspect_tela_binary(tmp_path / "tela")
    assert info.cuda_version == "13"
    assert {Path(name).name for name in info.runtime_files} == {"libcudart.so.13", "libcublas.so.13.2"}

    linux_dir = tmp_path / "linux2"
    _write(linux_dir / "tela", b"x")
    _write(linux_dir / "libcudart.so.12.8", b"")
    info2 = inspect_tela_binary(linux_dir / "tela")
    assert info2.cuda_version == "12"
    assert any("libcudart.so.12.8" in note for note in info2.notes)


def test_inspect_missing_dir_and_no_runtime_files_are_unknown(tmp_path):
    missing = inspect_tela_binary(tmp_path / "no-such-dir" / "tela.exe")
    assert missing.cuda_version == UNKNOWN
    assert missing.notes

    plain = tmp_path / "plain"
    _write(plain / "tela.exe", b"x")
    info = inspect_tela_binary(plain / "tela.exe")
    assert info.cuda_version == UNKNOWN
    assert info.runtime_files == ()
    assert any("no CUDA runtime" in note for note in info.notes)


def test_inspect_does_not_crash_when_binary_is_directory(tmp_path):
    target = tmp_path / "tela.exe"
    target.mkdir()
    info = inspect_tela_binary(target)
    assert info.cuda_version == UNKNOWN  # no runtime files next to it


# ---------------------------------------------------------------------------
# Evidence helpers / CapabilityReport-compatible hints
# ---------------------------------------------------------------------------
def test_feature_state_helper():
    evidence = CapabilityEvidence(features={"a": True, "b": False, "c": UNKNOWN})
    assert evidence.feature_state("a") is True
    assert evidence.feature_state("b") is False
    assert evidence.feature_state("c") is None
    assert evidence.feature_state("absent") is None
    assert evidence.ok is True
    assert CapabilityEvidence(error="boom", error_code="x").ok is False


def test_to_capability_hints_roundtrip(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--controlnet\x00--dial")
    evidence = probe_tela_capabilities(binary)
    hints = to_capability_hints(evidence)
    assert hints["engine"] == "tela"
    assert hints["source"] == "binary_probe"
    assert hints["scheme_version"] == SCHEME_VERSION
    assert hints["binary_path"] == str(binary)
    assert hints["binary_size"] == binary.stat().st_size
    assert hints["binary_mtime_ns"] == binary.stat().st_mtime_ns
    assert hints["cuda_version"] == UNKNOWN
    assert hints["features"]["controlnet"] == "yes"
    assert hints["features"]["dial"] == "yes"
    assert hints["features"]["spectral"] == "no"
    assert set(hints["features"].values()) <= {"yes", "no", "unknown"}
    assert hints["error"] is None
    assert hints["error_code"] is None
    assert hints["cached"] is False
    assert "notes" in hints and "evidence" in hints
    json.dumps(hints)

    # Dict input (duck typing) produces the same feature hints.
    hints_from_dict = to_capability_hints(evidence.to_dict())
    assert hints_from_dict["features"] == hints["features"]


def test_to_capability_hints_unknown_on_error(tmp_path):
    evidence = probe_tela_capabilities(tmp_path / "missing.exe")
    hints = to_capability_hints(evidence)
    assert hints["error_code"] == "missing_binary"
    assert hints["features"]
    assert set(hints["features"].values()) == {"unknown"}


def test_evidence_to_dict_roundtrip(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial\x00liteca")
    evidence = probe_tela_capabilities(binary)
    data = evidence.to_dict()
    restored = CapabilityEvidence.from_dict(data)
    assert restored.features == evidence.features
    assert restored.evidence == evidence.evidence
    assert restored.cuda_version == evidence.cuda_version
    assert restored.binary_path == evidence.binary_path
    assert restored.files_scanned == evidence.files_scanned
    assert restored.notes == evidence.notes
    assert restored.cached is False


def test_from_dict_tolerates_minimal_and_string_features():
    restored = CapabilityEvidence.from_dict(
        {
            "features": {"a": "yes", "b": "no", "c": "unknown", "d": None},
            "evidence": {"a": ["tela.exe:marker"]},
            "cuda_version": "",
        }
    )
    assert restored.features == {"a": True, "b": False, "c": UNKNOWN, "d": UNKNOWN}
    assert restored.evidence == {"a": ("tela.exe:marker",)}
    assert restored.cuda_version == UNKNOWN


def test_probe_is_read_only_on_binary(tmp_path):
    binary = _write(tmp_path / "tela.exe", b"--dial")
    before = binary.read_bytes()
    probe_tela_capabilities(binary)
    assert binary.read_bytes() == before


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 5, 7, 1024])
def test_various_chunk_sizes_find_same_needle(tmp_path, chunk_size):
    binary = _write(tmp_path / "tela.exe", b"xx--preload-codecsyy")
    evidence = probe_tela_capabilities(binary, chunk_size=chunk_size)
    assert evidence.features["preload_codecs"] is True
