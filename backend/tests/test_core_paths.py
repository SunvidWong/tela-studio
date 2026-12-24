"""Tests for app.core.paths (Windows ASCII path aliases, P0-3).

All Win32-specific behavior is exercised through injected PathOps; real
Windows junction/hard-link checks are marked skipif and only run on Windows.
No network, GPU or C: write is used.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

from app.core import paths
from app.core.paths import (
    AliasResult,
    CleanupReport,
    PathOps,
    _ascii_safe_name,
    _needs_alias,
    ascii_lora_arg,
    build_ascii_env,
    cleanup_aliases,
    cleanup_anchor,
    codepage_diagnostics,
    default_alias_root,
    prepare_tela_paths,
    to_ascii_path,
    to_ascii_path_info,
)


class FakeWinOps(PathOps):
    """Windows decision logic on a POSIX host.

    Directory junction creation is simulated with a POSIX directory symlink.
    This only exercises the alias decision/flow logic; real Windows junction
    semantics are covered by the skipif test at the bottom of this file.
    """

    def __init__(self) -> None:
        super().__init__(platform="win32", os_name="nt")

    def create_junction(self, source, dest):
        os.symlink(os.fspath(source), os.fspath(dest), target_is_directory=True)


class FailingHardlinkOps(FakeWinOps):
    def create_hardlink(self, source, dest):
        raise OSError("simulated exFAT / cross-volume hardlink failure")


class FailingJunctionOps(FakeWinOps):
    def create_junction(self, source, dest):
        raise OSError("simulated junction failure")


class DiagOps(FakeWinOps):
    def __init__(self, *, build=19045, acp=936, oemcp=936):
        super().__init__()
        self._build = build
        self._acp = acp
        self._oemcp = oemcp

    def windows_build_number(self):
        return self._build

    def get_acp(self):
        return self._acp

    def get_oemcp(self):
        return self._oemcp


def posix_ops() -> PathOps:
    return PathOps(platform="darwin", os_name="posix")


def test_needs_alias_detects_non_ascii_only():
    assert _needs_alias("C:/ASCII/Models/model.safetensors") is False
    assert _needs_alias("path with spaces/ok.txt") is False
    assert _needs_alias("D:/TelaStudio/模型/h3") is True
    assert _needs_alias(Path("mix 中文/file.txt")) is True
    assert paths.needs_alias("模型") is True


def test_ascii_safe_name_keeps_ascii_ext_and_deterministic_hash():
    assert _ascii_safe_name("lora_v1.safetensors", key="/x/lora_v1.safetensors") == "lora_v1.safetensors"
    k1 = "/tmp/模型/風格_v2.safetensors"
    k2 = "/tmp/模型/另一支_v2.safetensors"
    first = _ascii_safe_name("風格_v2.safetensors", key=k1)
    second = _ascii_safe_name("風格_v2.safetensors", key=k1)
    other = _ascii_safe_name("風格_v2.safetensors", key=k2)
    assert first == second
    assert first != other
    assert re.fullmatch(r"v2-[0-9a-f]{8}\.safetensors", first)
    assert other != first
    assert _ascii_safe_name("風格_v2.safetensors", key=k1) == first
    assert first.isascii()
    assert paths.ascii_safe_name is _ascii_safe_name

    pure = _ascii_safe_name("模型.safetensors", key="/tmp/模型.safetensors")
    assert re.fullmatch(r"file-[0-9a-f]{8}\.safetensors", pure)
    short = _ascii_safe_name("模型.safetensors", key="/k", hash_len=6)
    assert re.fullmatch(r"file-[0-9a-f]{6}\.safetensors", short)
    long_hash = _ascii_safe_name("模型.safetensors", key="/k", hash_len=10)
    assert re.fullmatch(r"file-[0-9a-f]{10}\.safetensors", long_hash)
    with pytest.raises(ValueError):
        _ascii_safe_name("模型.safetensors", key="/k", hash_len=5)
    with pytest.raises(ValueError):
        _ascii_safe_name("模型.safetensors", key="/k", hash_len=11)
    with pytest.raises(ValueError):
        _ascii_safe_name("")


def test_ascii_safe_name_rejects_traversal_and_windows_reserved_names():
    for raw in ("../../模型.exe", "..\\..\\模型.dll", "模型.exe"):
        name = _ascii_safe_name(raw, key="/tmp/" + raw)
        assert "/" not in name and "\\" not in name and ".." not in name
        assert name.isascii()
        assert name.endswith((".exe", ".dll"))
    con = _ascii_safe_name("CON.txt", key="/tmp/CON.txt")
    assert con != "CON.txt"
    assert con.startswith("file-CON-") and con.endswith(".txt")
    assert con.isascii() and "/" not in con
    spaced = _ascii_safe_name("my model.safetensors", key="/tmp/my model.safetensors")
    assert " " not in spaced and spaced.endswith(".safetensors")
    trailing = _ascii_safe_name("模型. ", key="/tmp/模型. ")
    assert trailing.isascii() and not trailing.endswith((" ", ".")) and "/" not in trailing


def test_posix_to_ascii_path_is_noop(tmp_path):
    ops = posix_ops()
    source = tmp_path / "工作台目錄" / "模型 檔案.safetensors"
    text = str(source)
    assert to_ascii_path(text, alias_root=tmp_path / "aliases", ops=ops) == text
    assert to_ascii_path(source, alias_root=tmp_path / "aliases", ops=ops) == text
    info = to_ascii_path_info(text, is_dir=False, alias_root=tmp_path / "aliases", ops=ops)
    assert isinstance(info, AliasResult) and info.kind == "noop" and info.aliased is False
    assert (tmp_path / "aliases").exists() is False

    lora = ascii_lora_arg(str(source) + ":0.8:fold", ops=ops)
    assert lora == os.path.abspath(text) + ":0.8:fold"
    assert ascii_lora_arg(text, ops=ops) == os.path.abspath(text)
    with pytest.raises(ValueError):
        ascii_lora_arg("", ops=ops)


def test_windows_ascii_path_is_noop_without_creating_alias_root(tmp_path):
    ops = FakeWinOps()
    alias_root = tmp_path / "aliases"
    info = to_ascii_path_info(
        "C:/ASCII/Models/model.safetensors",
        is_dir=False,
        alias_root=alias_root,
        ops=ops,
    )
    assert info.kind == "noop" and info.aliased is False and info.path == "C:/ASCII/Models/model.safetensors"
    assert not alias_root.exists()


def test_windows_directory_alias_creates_junction_and_reuses_cache(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    source = ascii_tmp / "工作台目錄" / "models" / "h3"
    source.mkdir(parents=True)
    (source / "marker.txt").write_text("ok", encoding="utf8")

    first = to_ascii_path_info(source, is_dir=True, alias_root=alias_root, ops=ops)
    assert first.aliased is True and first.kind == "dir-junction" and first.reused is False
    assert first.reason is None
    assert first.path.isascii()
    assert Path(first.path).is_relative_to(alias_root)
    assert Path(first.path).is_dir()
    assert (Path(first.path) / "marker.txt").read_text(encoding="utf8") == "ok"
    assert source.is_dir() and (source / "marker.txt").exists()
    assert ops.same_target(first.path, source)
    assert len(Path(first.path).name) == 10

    second = to_ascii_path_info(source, is_dir=True, alias_root=alias_root, ops=ops)
    assert second.aliased is True and second.kind == "dir-junction" and second.reused is True
    assert second.path == first.path
    assert len(list((alias_root / "dirs").iterdir())) == 1


def test_windows_file_alias_hardlinks_and_reuses(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    source_dir = ascii_tmp / "素材"
    source_dir.mkdir()
    source = source_dir / "模型_v2.safetensors"
    source.write_bytes(b"weights")

    first = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert first.aliased is True and first.kind == "file-hardlink" and first.reused is False
    assert first.path.isascii() and Path(first.path).is_relative_to(alias_root)
    assert re.fullmatch(r"v2-[0-9a-f]{8}\.safetensors", Path(first.path).name)
    assert Path(first.path).read_bytes() == b"weights"
    assert os.path.samefile(first.path, source)
    assert os.stat(source).st_nlink == 2

    second = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert second.kind == "file-hardlink" and second.reused is True and second.path == first.path
    assert os.stat(source).st_nlink == 2

    # ASCII filename under a non-ASCII directory keeps its ASCII name.
    ascii_name_file = source_dir / "english.safetensors"
    ascii_name_file.write_bytes(b"abc")
    third = to_ascii_path_info(ascii_name_file, is_dir=False, alias_root=alias_root, ops=ops)
    assert Path(third.path).name == "english.safetensors"
    assert third.path.isascii() and os.path.samefile(third.path, ascii_name_file)


def test_windows_file_copy_fallback_and_size_limit(ascii_tmp):
    ops = FailingHardlinkOps()
    alias_root = ascii_tmp / "aliases"
    source = ascii_tmp / "中文" / "模型_v2.safetensors"
    source.parent.mkdir()
    source.write_bytes(b"data!")

    copied = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert copied.kind == "file-copy" and copied.aliased is True and copied.reused is False
    assert copied.path.isascii()
    assert Path(copied.path).read_bytes() == b"data!"
    assert os.path.samefile(copied.path, source) is False
    assert os.stat(source).st_nlink == 1

    again = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert again.kind == "file-copy" and again.reused is True and again.path == copied.path

    too_large = to_ascii_path_info(
        source, is_dir=False, alias_root=alias_root, ops=ops, max_copy_bytes=2
    )
    # Existing cached copy is still reusable even if the limit is lower now.
    assert too_large.kind == "file-copy" and too_large.aliased is True

    source2 = ascii_tmp / "中文" / "另一支.safetensors"
    source2.write_bytes(b"12345")
    large = to_ascii_path_info(source2, is_dir=False, alias_root=alias_root, ops=ops, max_copy_bytes=2)
    assert large.kind == "fallback" and large.aliased is False and large.path == str(source2)
    assert large.reason == "hardlink_failed_copy_too_large"


def test_windows_alias_fallbacks_are_structured(ascii_tmp, monkeypatch):
    monkeypatch.delenv("TELA_PATH_ALIAS_ROOT", raising=False)
    monkeypatch.delenv("TELA_DATA_ROOT", raising=False)
    ops = FakeWinOps()
    source = ascii_tmp / "中文" / "模型.safetensors"
    source.parent.mkdir()
    source.write_bytes(b"x")

    missing_source = to_ascii_path_info(
        ascii_tmp / "中文" / "不存在.safetensors",
        is_dir=False,
        alias_root=ascii_tmp / "aliases",
        ops=ops,
    )
    assert missing_source.kind == "fallback" and missing_source.reason == "source_missing"
    assert missing_source.path == str(ascii_tmp / "中文" / "不存在.safetensors")

    no_root = to_ascii_path_info(source, is_dir=False, ops=ops)
    assert no_root.kind == "fallback" and no_root.reason == "alias_root_missing"

    forbidden = to_ascii_path_info(
        source, is_dir=False, alias_root="C:/ProgramData/tela/aliases", ops=ops
    )
    assert forbidden.kind == "fallback" and forbidden.reason == "alias_root_forbidden"
    assert paths._is_forbidden_alias_root("C:/ProgramData/x") is True
    assert paths._is_forbidden_alias_root("D:/TelaStudio/cache/path-aliases") is False

    failing_dir = FailingJunctionOps()
    directory = ascii_tmp / "中文目錄"
    directory.mkdir()
    junction_failed = to_ascii_path_info(
        directory, is_dir=True, alias_root=ascii_tmp / "aliases", ops=failing_dir
    )
    assert junction_failed.kind == "fallback" and junction_failed.path == str(directory)
    assert (junction_failed.reason or "").startswith("junction_failed:")

    created = ascii_tmp / "新目錄"
    ok = to_ascii_path_info(
        created, is_dir=True, alias_root=ascii_tmp / "aliases", ops=ops, create_missing=True
    )
    assert created.is_dir() and ok.kind == "dir-junction" and ok.aliased is True


def test_windows_unicode_alias_root_uses_ascii_anchor(ascii_tmp):
    ops = FakeWinOps()
    physical_root = ascii_tmp / "資料" / "path-aliases"
    anchor_parent = ascii_tmp / "anchors"
    source = ascii_tmp / "資料" / "模型_v3.safetensors"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"abc")

    info = to_ascii_path_info(
        source,
        is_dir=False,
        alias_root=physical_root,
        anchor_root=anchor_parent,
        ops=ops,
    )
    assert info.aliased is True and info.kind == "file-hardlink"
    assert info.path.isascii()
    assert Path(info.path).is_relative_to(anchor_parent)
    assert os.path.realpath(info.path).startswith(os.path.realpath(physical_root))
    assert Path(info.path).read_bytes() == b"abc"
    assert os.path.samefile(info.path, source)
    assert (physical_root / "files").is_dir()

    again = to_ascii_path_info(
        source,
        is_dir=False,
        alias_root=physical_root,
        anchor_root=anchor_parent,
        ops=ops,
    )
    assert again.reused is True and again.path == info.path

    anchor = os.path.join(
        str(anchor_parent), f"root-{paths._path_digest(ops.abspath(str(physical_root)), ops)}"
    )
    assert os.path.lexists(anchor)
    cleaned = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=ops)
    assert cleaned.removed is True and cleaned.anchor == anchor
    assert not os.path.lexists(anchor)
    assert physical_root.is_dir() and (physical_root / "files").is_dir()
    # Repeated cleanup and non-anchor paths are no-ops.
    repeated = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=ops)
    assert repeated.removed is False and repeated.reason == "anchor_missing"
    ascii_root = cleanup_anchor(ascii_tmp / "ascii-aliases", ops=ops)
    assert ascii_root.removed is False and ascii_root.reason == "alias_root_ascii"
    posix = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=posix_ops())
    assert posix.removed is False and posix.reason == "posix_noop"

    # A real directory at the anchor path is never deleted.
    os.makedirs(anchor)
    (Path(anchor) / "keep.txt").write_text("keep", encoding="utf-8")
    refused = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=ops)
    assert refused.removed is False and refused.reason == "anchor_not_reparse"
    assert (Path(anchor) / "keep.txt").read_text(encoding="utf-8") == "keep"

    # A replaced link with a different target is never deleted either.
    os.remove(Path(anchor) / "keep.txt")
    os.rmdir(anchor)
    other_target = ascii_tmp / "other-target"
    other_target.mkdir()
    os.symlink(other_target, anchor, target_is_directory=True)
    mismatch = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=ops)
    assert mismatch.removed is False and mismatch.reason == "anchor_target_mismatch"
    assert os.path.lexists(anchor)
    os.unlink(anchor)

    # A non-ASCII explicit anchor directory falls back with a clear reason.
    source2 = ascii_tmp / "資料" / "模型_v4.safetensors"
    source2.write_bytes(b"def")
    non_ascii_anchor = ascii_tmp / "資料" / "anchors"
    fallback = to_ascii_path_info(
        source2,
        is_dir=False,
        alias_root=physical_root,
        anchor_root=non_ascii_anchor,
        ops=ops,
    )
    assert fallback.kind == "fallback" and fallback.reason == "anchor_root_not_ascii"
    assert fallback.path == str(source2)


def test_windows_symlink_path_escape_is_refused(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    alias_root.mkdir()
    outside = ascii_tmp / "outside"
    outside.mkdir()
    (alias_root / "files").symlink_to(outside, target_is_directory=True)
    source = ascii_tmp / "中文" / "模型.safetensors"
    source.parent.mkdir()
    source.write_bytes(b"secret")

    info = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert info.kind == "fallback" and info.aliased is False
    assert info.reason == "path_escape"
    assert list(outside.iterdir()) == []

    link_root = ascii_tmp / "alias_link"
    link_root.symlink_to(outside, target_is_directory=True)
    unsafe = to_ascii_path_info(source, is_dir=False, alias_root=link_root, ops=ops)
    assert unsafe.kind == "fallback" and unsafe.reason == "unsafe_alias_root"
    assert list(outside.iterdir()) == []


def test_windows_alias_conflict_returns_fallback(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    source = ascii_tmp / "中文" / "模型.safetensors"
    source.parent.mkdir()
    source.write_bytes(b"abc")
    digest = paths._path_digest(ops.abspath(str(source)), ops)
    safe = _ascii_safe_name(source.name, key=ops.abspath(str(source)))
    dest_dir = alias_root / "files" / digest
    dest_dir.mkdir(parents=True)
    other = ascii_tmp / "other.txt"
    other.write_bytes(b"other")
    (dest_dir / safe).symlink_to(other)

    info = to_ascii_path_info(source, is_dir=False, alias_root=alias_root, ops=ops)
    assert info.kind == "fallback" and info.reason == "alias_conflict"


def test_cleanup_aliases_removes_only_links_and_hardlinks(tmp_path):
    root = tmp_path / "aliases"
    outside = tmp_path / "outside"
    outside.mkdir()
    files_dir = root / "files" / "d1"
    files_dir.mkdir(parents=True)

    real_file = files_dir / "real.txt"
    real_file.write_text("real", encoding="utf8")
    target = outside / "target.txt"
    target.write_bytes(b"data")
    hard_link = files_dir / "hard.txt"
    os.link(target, hard_link)
    orphan_target = outside / "orphan-target.txt"
    orphan_target.write_bytes(b"orphan")
    orphan = root / "orphan.txt"
    os.link(orphan_target, orphan)
    orphan_target.unlink()  # now orphan has nlink == 1: must stay

    file_link = root / "link.txt"
    file_link.symlink_to(target)
    outside_dir = outside / "dir"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("keep", encoding="utf8")
    dir_link = root / "dirs" / "j1"
    dir_link.parent.mkdir(parents=True)
    dir_link.symlink_to(outside_dir, target_is_directory=True)
    copy_file = files_dir / "copy.txt"
    copy_file.write_bytes(b"copy")

    report = cleanup_aliases(root)
    assert isinstance(report, CleanupReport)
    assert report.refused is None and report.errors == ()
    assert report.removed_links == 2
    assert report.removed_hardlinks == 1
    assert report.kept_files == 3  # real.txt, orphan.txt (nlink=1), copy.txt (default kept)
    assert real_file.exists() and orphan.exists() and copy_file.exists()
    assert not hard_link.exists() and os.path.lexists(file_link) is False
    assert os.path.lexists(dir_link) is False
    assert target.read_bytes() == b"data"
    assert (outside_dir / "keep.txt").read_text(encoding="utf8") == "keep"
    assert root.exists()


def test_cleanup_aliases_refuses_symlink_root_and_missing_root(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("keep", encoding="utf8")
    root_link = tmp_path / "alias_link"
    root_link.symlink_to(outside, target_is_directory=True)

    refused = cleanup_aliases(root_link)
    assert refused.refused == "unsafe_alias_root_symlink"
    assert keep.exists()

    missing = cleanup_aliases(tmp_path / "missing-root")
    assert missing.refused == "alias_root_missing"


def test_cleanup_include_copies_is_opt_in(tmp_path):
    root = tmp_path / "aliases"
    files_dir = root / "files" / "d1"
    files_dir.mkdir(parents=True)
    copy_alias = files_dir / "copy.txt"
    copy_alias.write_bytes(b"copy")
    outside_files = root / "keep-me.txt"
    outside_files.write_bytes(b"real")

    first = cleanup_aliases(root)
    assert first.removed_copies == 0 and copy_alias.exists()
    second = cleanup_aliases(root, include_copies=True)
    assert second.removed_copies == 1 and not copy_alias.exists()
    assert outside_files.exists()


def test_build_ascii_env_preserves_unrelated_and_aliases_paths(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    temp_dir = ascii_tmp / "暫存"
    cache_dir = ascii_tmp / "快取"
    models_dir = ascii_tmp / "模型"
    preset = ascii_tmp / "設定" / "preset.json"
    for directory in (temp_dir, cache_dir, models_dir, preset.parent):
        directory.mkdir(parents=True)
    preset.write_text("{}", encoding="utf8")

    env = {
        "TELA_CACHE": str(cache_dir),
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "UNRELATED": "keep-me",
        "PATH": "/usr/bin",
        "TELA_PRESET": str(preset),
    }
    original = dict(env)
    out = build_ascii_env(env, alias_root=alias_root, ops=ops)
    assert env == original
    assert out["UNRELATED"] == "keep-me" and out["PATH"] == "/usr/bin"
    assert out["TELA_CACHE"].isascii() and out["TELA_CACHE"] != str(cache_dir)
    assert out["TEMP"] == out["TMP"]
    assert out["TEMP"].isascii() and Path(out["TEMP"]).is_dir()
    assert out["TELA_PRESET"].isascii() and Path(out["TELA_PRESET"]).read_text(encoding="utf8") == "{}"

    out2 = build_ascii_env(
        {"UNRELATED": "x"},
        paths={"models_dir": str(models_dir), "preset": (str(preset), False)},
        alias_root=alias_root,
        ops=ops,
    )
    assert out2["UNRELATED"] == "x"
    assert out2["models_dir"].isascii() and Path(out2["models_dir"]).is_dir()
    assert out2["preset"].isascii() and Path(out2["preset"]).read_text(encoding="utf8") == "{}"

    out_posix = build_ascii_env(env, paths={"models_dir": str(models_dir)}, ops=posix_ops())
    assert out_posix["TELA_CACHE"] == str(cache_dir)
    assert out_posix["models_dir"] == str(models_dir)
    assert out_posix["UNRELATED"] == "keep-me"


def test_prepare_tela_paths_returns_env_and_paths(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    dirs = {
        "models_dir": ascii_tmp / "模型",
        "cache_dir": ascii_tmp / "快取",
        "output_dir": ascii_tmp / "輸出",
        "temp_dir": ascii_tmp / "暫存",
        "converted_dir": ascii_tmp / "轉檔",
    }
    for directory in dirs.values():
        directory.mkdir()
    preset = ascii_tmp / "設定" / "preset.json"
    preset.parent.mkdir()
    preset.write_text("{}", encoding="utf8")

    prepared = prepare_tela_paths(
        models_dir=dirs["models_dir"],
        cache_dir=dirs["cache_dir"],
        output_dir=dirs["output_dir"],
        temp_dir=dirs["temp_dir"],
        converted_dir=dirs["converted_dir"],
        preset=preset,
        env={"UNRELATED": "keep-me", "PATH": "/usr/bin"},
        alias_root=alias_root,
        ops=ops,
    )
    assert set(prepared.paths) == {"models_dir", "cache_dir", "output_dir", "temp_dir", "preset", "converted_dir"}
    assert all(value.isascii() for value in prepared.paths.values())
    assert Path(prepared.paths["models_dir"]).is_dir()
    assert prepared.env["UNRELATED"] == "keep-me" and prepared.env["PATH"] == "/usr/bin"
    assert prepared.env["TELA_CACHE"] == prepared.paths["cache_dir"]
    assert prepared.env["TELA_MODELS"] == prepared.paths["models_dir"]
    assert prepared.env["TELA_OUTPUT_DIR"] == prepared.paths["output_dir"]
    assert prepared.env["TEMP"] == prepared.env["TMP"] == prepared.env["TMPDIR"] == prepared.paths["temp_dir"]
    assert prepared.env["TELA_PRESET"] == prepared.paths["preset"]
    assert prepared.env["TELA_CONVERTED_DIR"] == prepared.paths["converted_dir"]
    assert prepared.results and all(isinstance(item, AliasResult) for item in prepared.results)
    as_dict = prepared.to_dict()
    assert as_dict["env"]["TELA_CACHE"] == prepared.paths["cache_dir"]
    assert len(as_dict["results"]) == len(prepared.results)
    env_unpacked, paths_unpacked = prepared
    assert env_unpacked is prepared.env and paths_unpacked is prepared.paths
    assert prepared["env"] is prepared.env and prepared["paths"] is prepared.paths
    with pytest.raises(KeyError):
        prepared["missing"]

    posix = prepare_tela_paths(
        models_dir=dirs["models_dir"],
        preset=preset,
        env={"UNRELATED": "x"},
        ops=posix_ops(),
    )
    assert posix.paths["models_dir"] == str(dirs["models_dir"])
    assert posix.paths["preset"] == str(preset)
    assert posix.env["TELA_MODELS"] == str(dirs["models_dir"])
    assert posix.env["UNRELATED"] == "x"


def test_ascii_lora_arg_windows_absolute_and_preserves_colon_suffix(ascii_tmp):
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    source = ascii_tmp / "模型" / "風格_v1.safetensors"
    source.parent.mkdir()
    source.write_bytes(b"lora")

    plain = ascii_lora_arg(source, alias_root=alias_root, ops=ops)
    assert plain.isascii() and os.path.isabs(plain)
    assert Path(plain).name.endswith(".safetensors") and "v1-" in Path(plain).name
    assert Path(plain).read_bytes() == b"lora"
    assert os.path.samefile(plain, source)

    with_suffix = ascii_lora_arg(f"{source}:0.8:fold", alias_root=alias_root, ops=ops)
    assert with_suffix == f"{plain}:0.8:fold"
    assert with_suffix.isascii()
    branch = ascii_lora_arg(f"{source}:1.25:branch", alias_root=alias_root, ops=ops)
    assert branch == f"{plain}:1.25:branch"
    with pytest.raises(ValueError):
        ascii_lora_arg("", ops=ops)


def test_codepage_diagnostics_posix_is_noop():
    ops = posix_ops()
    result = codepage_diagnostics(
        "error 1113: No mapping for the Unicode character exists",
        args=["tela", "serve", "--models", "D:/TelaStudio/模型"],
        ops=ops,
    )
    assert result["platform"] == "posix" and result["noop"] is True
    assert result["windows_build"] is None and result["acp"] is None and result["oemcp"] is None
    assert result["error_1113_detected"] is True
    assert len(result["non_ascii_args"]) == 1
    assert result["messages"] == []
    plain = codepage_diagnostics(ops=ops)
    assert plain["platform"] == "posix" and plain["noop"] is True


def test_codepage_diagnostics_windows_1113_build_acp_and_redaction():
    ops = DiagOps(build=17763, acp=936, oemcp=936)
    args = [
        "tela",
        "serve",
        "--models",
        "D:/TelaStudio/工作台/models/h3",
        "--api-key",
        "密碼金鑰",
        "--token=秘密",
        "--output",
        "D:/TelaStudio/輸出",
        "--preset",
        "D:/ok/preset.json",
    ]
    text = "error 1113: No mapping for the Unicode character exists in the target multi-byte code page"
    result = codepage_diagnostics(text, args, ops=ops)
    assert result["platform"] == "windows" and result["noop"] is False
    assert result["windows_build"] == 17763
    assert result["acp"] == 936 and result["oemcp"] == 936
    assert result["utf8_codepage_active"] is False
    assert result["error_1113_detected"] is True
    found = result["non_ascii_args"]
    assert len(found) == 4
    indices = [item["index"] for item in found]
    assert indices == [3, 5, 6, 8]
    flags = {item["index"]: item["flag"] for item in found}
    assert flags == {
        3: "--models",
        5: "--api-key",
        6: "--token",
        8: "--output",
    }
    rendered = str(result)
    assert "密碼金鑰" not in rendered and "秘密" not in rendered
    assert any("[redacted]" in item["value"] for item in found)
    joined = "\n".join(result["messages"])
    assert "1113" in joined and "18362" in joined and "936" in joined and "ASCII" in joined
    assert "非 ASCII" in joined


def test_codepage_diagnostics_windows_modern_utf8_and_plain_text():
    ops = DiagOps(build=22631, acp=65001, oemcp=65001)
    result = codepage_diagnostics(
        "error 1113: no mapping for the unicode character",
        args=["tela", "--models", "D:/TelaStudio/models"],
        ops=ops,
    )
    assert result["windows_build"] == 22631
    assert result["utf8_codepage_active"] is True
    joined = "\n".join(result["messages"])
    assert "65001" in joined
    assert "18362" not in joined

    clean = codepage_diagnostics("boom", args=["tela", "serve", "--models", "D:/ascii/models"], ops=ops)
    assert clean["error_1113_detected"] is False
    assert clean["non_ascii_args"] == []
    assert clean["messages"] and "未在錯誤文字中發現 1113" in clean["messages"][0]

    no_text = codepage_diagnostics(ops=ops)
    assert no_text["error_1113_detected"] is False
    assert no_text["messages"] == []
    assert codepage_diagnostics("11130 is not an error code", ops=ops)["error_1113_detected"] is False
    assert codepage_diagnostics("No mapping for the Unicode character", ops=ops)["error_1113_detected"] is True

    class NoProbeOps(FakeWinOps):
        def windows_build_number(self):
            return None

        def get_acp(self):
            return None

        def get_oemcp(self):
            return None

    fallback = codepage_diagnostics(
        "error 1113",
        args=["tela", "--models", "D:/TelaStudio/models"],
        ops=NoProbeOps(),
    )
    assert fallback["windows_build"] is None and fallback["acp"] is None
    assert fallback["messages"] and "1113" in fallback["messages"][0]


def test_codepage_diagnostics_redacts_sensitive_values_starting_with_dashes():
    ops = DiagOps(build=26200, acp=936, oemcp=936)
    result = codepage_diagnostics(
        "error 1113",
        args=[
            "--token",
            "--示例",
            "--api-key",
            "--秘密=值",
            "--preset",
            "D:/TelaStudio/工作台/preset.txt",
        ],
        ops=ops,
    )
    found = result["non_ascii_args"]
    assert [(item["index"], item["flag"], item["value"]) for item in found] == [
        (1, "--token", "[redacted]"),
        (3, "--api-key", "[redacted]"),
        (5, "--preset", "D:/TelaStudio/工作台/preset.txt"),
    ]
    rendered = str(result)
    assert "示例" not in rendered and "秘密" not in rendered


def test_default_alias_root_is_under_data_root():
    root = Path("/tmp/data")  # pure path computation, no I/O
    assert default_alias_root(root) == Path("/tmp/data/cache/path-aliases")
    assert default_alias_root(Path("D:/TelaStudio")) == Path("D:/TelaStudio/cache/path-aliases")


def test_windows_default_alias_root_under_data_root(ascii_tmp):
    ops = FakeWinOps()
    data_root = ascii_tmp / "data"
    source = data_root / "模型" / "lora_v1.safetensors"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"lora")

    info = to_ascii_path_info(source, is_dir=False, data_root=data_root, ops=ops)
    assert info.aliased is True and info.kind == "file-hardlink"
    assert info.path.isascii()
    expected_root = data_root / "cache" / "path-aliases"
    assert Path(info.path).is_relative_to(expected_root)
    assert Path(info.path).name == "lora_v1.safetensors"

    dir_source = data_root / "模型"
    dir_info = to_ascii_path_info(dir_source, is_dir=True, data_root=data_root, ops=ops)
    assert dir_info.kind == "dir-junction" and dir_info.path.isascii()
    assert Path(dir_info.path).is_relative_to(expected_root / "dirs")

    monkeypatch_path = ascii_tmp / "env-root"
    source2 = ascii_tmp / "其他" / "模型_v5.safetensors"
    source2.parent.mkdir(parents=True)
    source2.write_bytes(b"x")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("TELA_PATH_ALIAS_ROOT", str(monkeypatch_path))
    try:
        env_info = to_ascii_path_info(source2, is_dir=False, ops=ops)
    finally:
        monkeypatch.undo()
    assert env_info.aliased is True and Path(env_info.path).is_relative_to(monkeypatch_path)


@pytest.mark.skipif(sys.platform != "win32", reason="requires a real Windows machine for junction/hardlink APIs")
def test_windows_real_junction_and_hardlink_aliases(ascii_tmp):
    alias_root = ascii_tmp / "aliases"
    source_dir = ascii_tmp / "資料" / "模型"
    source_dir.mkdir(parents=True)
    (source_dir / "marker.txt").write_text("ok", encoding="utf8")

    dir_info = to_ascii_path_info(source_dir, is_dir=True, alias_root=alias_root)
    assert dir_info.kind == "dir-junction" and dir_info.aliased is True
    assert dir_info.path.isascii() and Path(dir_info.path).is_dir()
    assert (Path(dir_info.path) / "marker.txt").read_text(encoding="utf8") == "ok"
    assert os.path.isjunction(dir_info.path) if hasattr(os.path, "isjunction") else True
    reused = to_ascii_path_info(source_dir, is_dir=True, alias_root=alias_root)
    assert reused.reused is True and reused.path == dir_info.path

    source_file = ascii_tmp / "資料" / "模型_v2.safetensors"
    source_file.write_bytes(b"weights")
    file_info = to_ascii_path_info(source_file, is_dir=False, alias_root=alias_root)
    assert file_info.kind in ("file-hardlink", "file-copy") and file_info.path.isascii()
    assert Path(file_info.path).read_bytes() == b"weights"
    if file_info.kind == "file-hardlink":
        assert os.path.samefile(file_info.path, source_file)
    reused_file = to_ascii_path_info(source_file, is_dir=False, alias_root=alias_root)
    assert reused_file.reused is True and reused_file.path == file_info.path

    report = cleanup_aliases(alias_root)
    assert report.refused is None and report.removed_links >= 1
    assert source_dir.is_dir() and (source_dir / "marker.txt").exists()
    assert source_file.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="requires a real Windows machine for junction/hardlink APIs")
def test_windows_real_unicode_alias_root_anchor(ascii_tmp):
    alias_root = ascii_tmp / "資料" / "path-aliases"
    anchor_root = ascii_tmp / "anchor-ascii"
    source = ascii_tmp / "資料" / "模型_v9.safetensors"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"abc")
    info = to_ascii_path_info(
        source, is_dir=False, alias_root=alias_root, anchor_root=anchor_root
    )
    assert info.aliased is True and info.path.isascii()
    assert Path(info.path).is_relative_to(anchor_root)
    assert Path(info.path).read_bytes() == b"abc"
    cleaned = cleanup_anchor(alias_root, anchor_root=anchor_root)
    assert cleaned.removed is True and not os.path.lexists(cleaned.anchor or "")


def test_anchor_cleanup_helper_only_removes_links_targeting_test_root(tmp_path):
    from conftest import _cleanup_new_test_anchors, _snapshot_anchor_names

    anchor_parent = tmp_path / "shared-anchors"
    anchor_parent.mkdir()
    test_root = tmp_path / "test-tmp"
    inside = test_root / "aliases"
    inside.mkdir(parents=True)
    outside = tmp_path / "outside-target"
    outside.mkdir()
    before = _snapshot_anchor_names(anchor_parent)
    inside_link = anchor_parent / "root-inside"
    inside_link.symlink_to(inside, target_is_directory=True)
    outside_link = anchor_parent / "root-outside"
    outside_link.symlink_to(outside, target_is_directory=True)
    unrelated = anchor_parent / "unrelated"
    unrelated.symlink_to(outside, target_is_directory=True)
    real_dir = anchor_parent / "root-real"
    real_dir.mkdir()

    removed = _cleanup_new_test_anchors(anchor_parent, before, test_root)
    assert removed == 1
    assert not os.path.lexists(inside_link)
    # Links pointing outside this test's tmp_path (another pytest/serve) and
    # non-reparse entries must survive.
    assert os.path.lexists(outside_link)
    assert os.path.lexists(unrelated)
    assert real_dir.is_dir()
    # Enumeration failures skip cleanup instead of treating the baseline as empty.
    assert _snapshot_anchor_names(tmp_path / "missing") is None
    assert _cleanup_new_test_anchors(tmp_path / "missing", before, test_root) == 0
    assert _cleanup_new_test_anchors(anchor_parent, None, test_root) == 0


def test_anchor_cleanup_relative_targets_resolve_against_link_directory(
    tmp_path, monkeypatch
):
    from conftest import _cleanup_new_test_anchors, _snapshot_anchor_names

    test_root = tmp_path / "test"
    inside = test_root / "aliases"
    inside.mkdir(parents=True)
    shared = tmp_path / "shared"
    (shared / "aliases").mkdir(parents=True)
    before = _snapshot_anchor_names(shared)
    # Relative target "aliases" really points to shared/aliases (outside the
    # test tmp_path), even when CWD is test_root/aliases would match by name.
    relative_anchor = shared / "root-relative"
    relative_anchor.symlink_to("aliases", target_is_directory=True)
    inside_anchor = shared / "root-inside"
    inside_anchor.symlink_to(inside, target_is_directory=True)
    monkeypatch.chdir(test_root)

    removed = _cleanup_new_test_anchors(shared, before, test_root)
    assert removed == 1
    assert os.path.lexists(relative_anchor)
    assert not os.path.lexists(inside_anchor)


def test_cleanup_anchor_rejects_relative_link_with_different_target(
    ascii_tmp, monkeypatch
):
    ops = FakeWinOps()
    base = ascii_tmp / "base"
    physical_root = base / "目录"
    physical_root.mkdir(parents=True)
    anchor_parent = ascii_tmp / "anchors"
    anchor_parent.mkdir()
    (anchor_parent / "目录").mkdir()
    anchor = anchor_parent / f"root-{paths._path_digest(ops.abspath(str(physical_root)), ops)}"
    # The relative target "目录" resolves to anchors/目录, not base/目录 (or CWD).
    os.symlink("目录", anchor, target_is_directory=True)
    monkeypatch.chdir(base)
    assert not ops.same_target(anchor, physical_root)
    report = cleanup_anchor(physical_root, anchor_root=anchor_parent, ops=ops)
    assert report.removed is False and report.reason == "anchor_target_mismatch"
    assert os.path.lexists(anchor)
