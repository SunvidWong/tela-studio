"""Integration tests: P0-3 guards hook, P1-1 RenderSpec helpers, P1-3/P1-4 hooks."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core import guards
from app.core.paths import PathOps
from app.engine.base import (
    AudioMode,
    CapabilityReport,
    RenderSpec,
    Tri,
)


class FakeWinOps(PathOps):
    """Windows alias decision flow on a POSIX host (junction -> POSIX symlink)."""

    def __init__(self) -> None:
        super().__init__(platform="win32", os_name="nt")

    def create_junction(self, source, dest):
        os.symlink(os.fspath(source), os.fspath(dest), target_is_directory=True)


# --------------------------------------------------------------------------- P0-3


def test_guards_ascii_paths_opt_in_platform_behavior_and_non_mutating(tmp_path):
    root = tmp_path / "工作台"
    root.mkdir()
    base = {"UNRELATED": "keep-me", "TMP": str(tmp_path / "暫存")}
    default_env = guards.build_env(root, dict(base))
    ascii_env = guards.build_env(root, dict(base), ascii_paths=True)
    assert default_env["TMP"] == str(root / "temp")
    if os.name == "nt" and not str(root).isascii():
        # Windows aliases the non-ASCII data root through an ASCII junction.
        assert ascii_env != default_env
        assert ascii_env["TMP"] != default_env["TMP"]
        assert ascii_env["TMP"].isascii()
        assert Path(ascii_env["TMP"]).is_dir()
        assert os.path.samefile(ascii_env["TMP"], root / "temp")
    else:
        assert ascii_env == default_env
    assert ascii_env["UNRELATED"] == "keep-me"

    original = {"TMP": str(tmp_path / "暫存"), "OTHER": "x"}
    snapshot = dict(original)
    result = guards.apply_ascii_path_env(original)
    assert result == snapshot
    assert result is not original
    assert original == snapshot


def test_guards_apply_ascii_path_env_uses_path_alias_layer(tmp_path):
    ops = FakeWinOps()
    alias_root = tmp_path / "aliases"
    work = tmp_path / "工作台"
    temp_dir = work / "暫存"
    cache_dir = work / "快取"
    for directory in (work, temp_dir, cache_dir):
        directory.mkdir(parents=True)
    env = {
        "TMP": str(temp_dir),
        "TEMP": str(temp_dir),
        "TELA_CACHE": str(cache_dir),
        "UNRELATED": "keep-me",
        "PATH": "/usr/bin",
    }
    original = dict(env)
    converted = guards.apply_ascii_path_env(
        env,
        data_root=tmp_path,
        alias_root=alias_root,
        force=True,
        ops=ops,
    )
    assert env == original  # input not mutated
    assert converted["UNRELATED"] == "keep-me"
    assert converted["PATH"] == "/usr/bin"
    assert converted["TMP"].isascii() and converted["TMP"] != str(temp_dir)
    assert converted["TEMP"] == converted["TMP"]
    assert converted["TELA_CACHE"].isascii()
    assert Path(converted["TMP"]).is_dir()
    assert Path(converted["TELA_CACHE"]).is_dir()


# --------------------------------------------------------------------------- P1-1


def test_render_spec_frame_validation_294_192_static_and_invalid():
    valid = RenderSpec(prompt="x", frames=294)
    assert valid.validate_video_frames()["valid_video_frames"] is True
    assert valid.validate_video_frames()["static_image"] is False
    assert valid.validate_video_frames()["problems"] == []
    assert valid.effective_frames() == 294
    assert valid.needs_windowed(10) is True  # 294 > 243
    assert valid.needs_windowed(30) is False  # 294 <= 651

    valid_192 = RenderSpec(prompt="x", frames=192)
    assert valid_192.validate_video_frames()["valid_video_frames"] is True
    assert valid_192.effective_frames() == 192

    static = RenderSpec(prompt="x", frames=1, audio=AudioMode.NONE)
    info = static.validate_video_frames()
    assert info["static_image"] is True
    assert info["valid_video_frames"] is False
    assert info["ok"] is True and info["problems"] == []
    assert static.is_static_image is True
    assert static.effective_frames() == 1
    assert static.needs_windowed(4) is False
    assert len(static.window_plan()) == 1
    assert static.window_plan()[0]["end_frame"] == 1

    invalid = RenderSpec(prompt="x", frames=288)
    info = invalid.validate_video_frames()
    assert info["valid_video_frames"] is False
    assert info["static_image"] is False
    assert info["problems"] == ["frames_not_17k_plus_5"]
    assert info["snapped_frames"] == 294
    assert invalid.effective_frames() == 294

    too_big = RenderSpec(prompt="x", frames=14405)
    info = too_big.validate_video_frames()
    assert "frames_exceed_max" in info["problems"]
    assert info["snapped_frames"] is None
    with pytest.raises(ValueError):
        too_big.window_plan()

    with pytest.raises(ValueError):
        RenderSpec(prompt="x", frames=0)
    with pytest.raises(ValueError):
        RenderSpec(prompt="x", frames=-5)


def test_render_spec_window_plan_and_option_validation_hooks():
    spec = RenderSpec(prompt="x", frames=600)
    plans = spec.window_plan(vram_gb=10)
    assert [plan["start_frame"] for plan in plans] == [0, 204, 357]
    assert all(plan["length"] == 243 for plan in plans)

    spectral = RenderSpec(
        prompt="x",
        frames=294,
        sampling={"cfg": 2.0, "sampler": "euler_ancestral", "steps": 20},
        extra={"spectral": "on"},
    )
    result = spectral.validate_options()
    assert result["ok"] is True
    assert "spectral" not in result["payload"]
    assert any(
        entry["option"] == "spectral" and entry["action"] == "drop"
        for entry in result["corrections"]
    )

    controlnet_windowed = RenderSpec(
        prompt="x",
        frames=294,
        extra={"controlnet": "D:/ref/cn.png", "window_frames": 141},
    )
    blocked = controlnet_windowed.validate_options()
    assert blocked["ok"] is False
    assert any(
        issue["code"] == "controlnet_windowed_conflict"
        for issue in blocked["errors"]
    )


# --------------------------------------------------------------------------- P1-4


def test_capability_report_merge_binary_probe_hints_never_downgrades():
    report = CapabilityReport(
        engine="tela",
        features={"spectral": Tri.YES, "step_cache": Tri.UNKNOWN},
        notes=("existing note",),
        doctor={"doctor": True},
    )
    hints = {
        "engine": "tela",
        "source": "binary_probe",
        "scheme_version": 1,
        "binary_path": "D:/tela/tela.exe",
        "cuda_version": "12",
        "features": {
            "spectral": "no",
            "step_cache": "yes",
            "controlnet": "yes",
            "windowed": "unknown",
        },
        "notes": ["scanned 1 file", "existing note"],
        "cached": False,
    }
    merged = report.merge_capability_hints(hints)
    assert merged.features["spectral"] is Tri.YES  # known value wins
    assert merged.features["step_cache"] is Tri.YES  # unknown upgraded
    assert merged.features["controlnet"] is Tri.YES
    assert merged.features["windowed"] is Tri.UNKNOWN
    assert merged.notes == ("existing note", "scanned 1 file")
    assert merged.doctor["doctor"] is True
    assert merged.doctor["binary_probe"]["cuda_version"] == "12"
    # Original report is untouched (frozen dataclass replace).
    assert report.features["step_cache"] is Tri.UNKNOWN
    assert "controlnet" not in report.features
