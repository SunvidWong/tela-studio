"""Tests for app.engine.tela_frames (P1-1 frame/size/VRAM/window math)."""
from __future__ import annotations

import math

import pytest

from app.engine import tela_frames as tf
from app.engine.tela_frames import (
    DEFAULT_WINDOW_FRAMES,
    FPS,
    MAX_FRAMES,
    MAX_SECONDS,
    MIN_FRAMES,
    SIZE_MULTIPLE,
    WINDOW_OVERLAP,
    WINDOW_PRESETS,
    WindowPlan,
    auto_vram_budget_mb,
    is_32_multiple,
    is_valid_frames,
    needs_windowed,
    plan_windows,
    single_max_frames,
    snap_dim,
    snap_frames,
    snap_seconds_to_frames,
    snap_size,
    trim_extra_frames,
    trim_tail_info,
    valid_frames,
    validate_windows,
)


def test_constants_match_report_facts():
    assert FPS == 24
    assert MAX_SECONDS == 600 and tf.MAX_SEC == 600
    assert MIN_FRAMES == 22
    assert MAX_FRAMES == 14404
    assert WINDOW_OVERLAP == 39
    assert WINDOW_PRESETS == (141, 243, 362, 481)
    assert DEFAULT_WINDOW_FRAMES == 481
    assert SIZE_MULTIPLE == 32
    assert (tf.MIN_SIDE, tf.MAX_SIDE) == (256, 4096)
    assert all(is_valid_frames(value) for value in WINDOW_PRESETS)
    assert all(is_valid_frames(value) for value in (141, 243, 362, 481, 651, 14404))
    assert is_valid_frames(WINDOW_OVERLAP)


def test_is_valid_frames_boundaries():
    for value in (22, 39, 56, 73, 141, 192, 243, 294, 362, 481, 651, 14387, 14404):
        assert is_valid_frames(value), value
        assert (value - 5) % 17 == 0
    for value in (0, 5, 6, 21, 23, 38, 40, 57, 14405, -22, True, False, 22.0, "22"):
        assert is_valid_frames(value) is False, value


def test_valid_frames_sequence_and_bounds():
    frames = valid_frames()
    assert frames[0] == 22 and frames[-1] == 14404 and len(frames) == 847
    assert list(frames) == list(range(22, 14405, 17))
    assert all(is_valid_frames(f) for f in frames)
    assert all((f - 5) % 17 == 0 for f in frames)
    assert valid_frames(600) == frames
    assert valid_frames(8)[-1] == 192
    assert valid_frames(12.25)[-1] == 294
    assert valid_frames(10)[-1] == 243
    assert valid_frames(0.5)[-1] == 22
    assert valid_frames(8)[0] == 22
    with pytest.raises(ValueError):
        valid_frames(0)
    with pytest.raises(ValueError):
        valid_frames(-1)
    with pytest.raises(ValueError):
        valid_frames(601)
    with pytest.raises(ValueError):
        valid_frames(float("nan"))


def test_snap_frames_rounds_up_to_17k_plus_5():
    cases = {
        1: 22,
        21: 22,
        22: 22,
        23: 39,
        39: 39,
        40: 56,
        56: 56,
        168: 175,
        288: 294,
        294: 294,
        295: 311,
        650: 651,
        651: 651,
        652: 668,
        14400: 14404,
        14404: 14404,
    }
    for raw, expected in cases.items():
        assert snap_frames(raw) == expected, raw
        assert is_valid_frames(snap_frames(raw))
        assert snap_frames(raw) >= raw
    for value in (0, -1, -17, 14405, True, 294.0, "294"):
        with pytest.raises(ValueError):
            snap_frames(value)


def test_snap_seconds_to_frames_examples_and_invalid():
    assert snap_seconds_to_frames(8) == 192
    assert snap_seconds_to_frames(8.0) == 192
    assert snap_seconds_to_frames(12.25) == 294
    assert snap_seconds_to_frames(600) == 14404
    assert snap_seconds_to_frames(1) == 39  # 24 raw -> next legal 39
    assert snap_seconds_to_frames(2) == 56  # 48 raw -> 56
    assert snap_seconds_to_frames(3) == 73  # 72 raw -> 73
    assert snap_seconds_to_frames(7) == 175  # 168 raw -> 175
    assert snap_seconds_to_frames(8.01) == 209  # 192.24 -> 193 raw -> 209
    for bad in (0, -1, -0.5, float("nan"), float("inf"), 601, True, "8"):
        with pytest.raises(ValueError):
            snap_seconds_to_frames(bad)
    with pytest.raises(ValueError):
        snap_seconds_to_frames(8, fps=0)
    with pytest.raises(ValueError):
        snap_seconds_to_frames(8, max_seconds=4)

    for seconds in (0.1, 0.5, 1, 2.5, 5, 8, 12.25, 27.125, 100, 600):
        frames = snap_seconds_to_frames(seconds)
        assert is_valid_frames(frames)
        assert frames >= seconds * FPS - 1e-9
        assert frames / FPS >= seconds - 1e-9
        assert snap_frames(math.ceil(seconds * FPS - 1e-9)) == frames


def test_is_32_multiple_and_snap_dim_rules():
    for value in (256, 288, 704, 1248, 1280, 1920, 4096):
        assert is_32_multiple(value)
        assert is_32_multiple(value, 32)
    for value in (0, 16, 31, 720, 1240, 1241, -32, 32.0, True, False, "32"):
        assert is_32_multiple(value) is False, value
    assert is_32_multiple(85, multiple=17) is True
    with pytest.raises(ValueError):
        is_32_multiple(64, multiple=0)
    with pytest.raises(ValueError):
        is_32_multiple(64, multiple=3.5)

    assert snap_dim(720) == 704  # tie (704 vs 736) goes down
    assert snap_dim(721) == 736
    assert snap_dim(1280) == 1280
    assert snap_dim(1248) == 1248
    assert snap_dim(704) == 704
    assert snap_dim(256) == 256
    assert snap_dim(255) == 256  # clamped to min
    assert snap_dim(100) == 256
    assert snap_dim(4096) == 4096
    assert snap_dim(4097) == 4096
    assert snap_dim(5000) == 4096
    assert snap_dim(721, mode="floor") == 704
    assert snap_dim(721, mode="ceil") == 736
    assert snap_dim(720, mode="floor") == 704
    assert snap_dim(720, mode="ceil") == 736
    assert snap_dim(720, mode="nearest") == 704
    assert snap_dim(1280, mode="floor") == 1280
    assert snap_dim(1280, mode="ceil") == 1280
    assert snap_dim(300, multiple=64, min_side=64, max_side=512) == 320
    assert snap_dim(300, multiple=32, min_side=64, max_side=512) == 288
    assert snap_dim(10, min_side=64, max_side=512) == 64
    assert snap_dim(1000, min_side=64, max_side=512) == 512

    for bad in (0, -32, float("nan"), float("inf"), True, "720"):
        with pytest.raises(ValueError):
            snap_dim(bad)
    with pytest.raises(ValueError):
        snap_dim(720, mode="round")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        snap_dim(720, multiple=0)
    with pytest.raises(ValueError):
        snap_dim(720, multiple=31)
    with pytest.raises(ValueError):
        snap_dim(720, min_side=0)
    with pytest.raises(ValueError):
        snap_dim(720, min_side=1024, max_side=512)
    with pytest.raises(ValueError):
        snap_dim(720, min_side=513, max_side=543)  # no multiple of 32 inside


def test_snap_size_examples_and_invariants():
    assert snap_size(1280, 720) == (1280, 704)
    assert snap_size(1248, 704) == (1248, 704)
    assert snap_size(1080, 1920) == (1088, 1920)  # non-16:9 supported
    assert snap_size(100, 5000) == (256, 4096)
    assert snap_size(736, 704, mode="floor") == (736, 704)
    assert snap_size(720, 721, mode="ceil") == (736, 736)

    for width in (240, 256, 300, 480, 544, 640, 736, 864, 1088, 1248, 1280, 1920, 2048, 4096, 5000):
        for height in (240, 300, 544, 720, 704, 1088, 4096, 5000):
            w, h = snap_size(width, height)
            assert (w, h) == snap_size(width, height)
            for side in (w, h):
                assert side % 32 == 0
                assert 256 <= side <= 4096
                assert is_32_multiple(side)
            wf, hf = snap_size(width, height, mode="floor")
            wc, hc = snap_size(width, height, mode="ceil")
            assert wf <= w <= wc and hf <= h <= hc
            assert wf % 32 == hf % 32 == wc % 32 == hc % 32 == 0


def test_single_max_frames_boundaries_and_needs_windowed():
    assert single_max_frames(30) == 651
    assert single_max_frames(83.6) == 651
    assert single_max_frames(29.99) == 481
    assert single_max_frames(22) == 481
    assert single_max_frames(21.99) == 362
    assert single_max_frames(14) == 362
    assert single_max_frames(13.99) == 243
    assert single_max_frames(10) == 243
    assert single_max_frames(9.99) == 141
    assert single_max_frames(9.9) == 141
    assert single_max_frames(1) == 141
    for vram in (1, 9.9, 10, 14, 22, 30, 83.6):
        assert is_valid_frames(single_max_frames(vram))
    for bad in (0, -1, float("nan"), float("inf"), True, None, "24"):
        with pytest.raises(ValueError):
            single_max_frames(bad)  # type: ignore[arg-type]

    assert needs_windowed(651, 30) is False
    assert needs_windowed(651, 24) is True
    assert needs_windowed(294, 24) is False
    assert needs_windowed(294, 10) is True
    assert needs_windowed(243, 10) is False
    assert needs_windowed(141, 9.9) is False
    assert needs_windowed(142, 9.9) is True
    for bad in (0, -1, True, 294.0):
        with pytest.raises(ValueError):
            needs_windowed(bad, 24)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        needs_windowed(294, 0)


def test_auto_vram_budget_mb_formula():
    assert auto_vram_budget_mb(8192) == 7168  # <= 8 GB: reserve 1 GB
    assert auto_vram_budget_mb(8193) == 6656  # > 8 GB: reserve 1.5 GB, floor 256
    assert auto_vram_budget_mb(16384) == 14848
    assert auto_vram_budget_mb(10000) == 8448
    assert auto_vram_budget_mb(24575) == 22784  # < 24 GB: reserve 1.5 GB
    assert auto_vram_budget_mb(24576) == 22528  # >= 24 GB: reserve 2 GB
    assert auto_vram_budget_mb(85404) == 83200
    assert auto_vram_budget_mb(2048) == 3072  # minimum floor
    assert auto_vram_budget_mb(3072) == 3072
    assert auto_vram_budget_mb(4096) == 3072
    assert auto_vram_budget_mb(5120) == 4096
    assert auto_vram_budget_mb(16384, reserve_gb=0) == 16384
    assert auto_vram_budget_mb(16384, reserve_gb=4) == 12288
    assert auto_vram_budget_mb(16384, reserve_gb=1.25) == 15104
    for total in (4096, 5120, 8192, 10000, 16384, 24576, 85404):
        budget = auto_vram_budget_mb(total)
        assert budget % 256 == 0
        assert budget >= 3072
        assert budget <= total
    for bad in (0, -1, float("nan"), float("inf"), True, "8192"):
        with pytest.raises(ValueError):
            auto_vram_budget_mb(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        auto_vram_budget_mb(8192, reserve_gb=-1)
    with pytest.raises(ValueError):
        auto_vram_budget_mb(8192, reserve_gb=float("nan"))


def test_plan_windows_single_window_cases():
    single = plan_windows(294, window_frames=481)
    assert isinstance(single, list) and len(single) == 1
    window = single[0]
    assert isinstance(window, WindowPlan)
    assert (window.index, window.start_frame, window.end_frame) == (0, 0, 294)
    assert (window.effective_start, window.effective_end) == (0, 294)
    assert window.length == 294 and window.effective_length == 294
    assert window.overlap_prev == 0 and window.overlap_next == 0
    assert window.duration_seconds == pytest.approx(294 / 24)
    assert window.effective_duration_seconds == pytest.approx(294 / 24)
    assert window.to_dict()["effective_length"] == 294
    assert validate_windows(single, 294)

    for total in (22, 39, 141, 294, 481):
        plans = plan_windows(total)
        assert len(plans) == 1
        assert plans[0].start_frame == 0 and plans[0].end_frame == total
        assert plans[0].length == total and plans[0].effective_length == total
        assert validate_windows(plans, total)

    assert plan_windows(294, vram_gb=30)[0].length == 294
    assert plan_windows(651, vram_gb=30)[0].length == 651
    assert len(plan_windows(243, vram_gb=10)) == 1
    assert len(plan_windows(481, vram_gb=22)) == 1


def test_plan_windows_294_with_window_141_flush_last():
    plans = plan_windows(294, window_frames=141, overlap_frames=39)
    assert [w.start_frame for w in plans] == [0, 102, 153]
    assert [w.end_frame for w in plans] == [141, 243, 294]
    assert [w.length for w in plans] == [141, 141, 141]
    assert [w.effective_start for w in plans] == [0, 141, 243]
    assert [w.effective_end for w in plans] == [141, 243, 294]
    assert [w.effective_length for w in plans] == [141, 102, 51]
    assert [w.overlap_prev for w in plans] == [0, 39, 90]
    assert [w.overlap_next for w in plans] == [39, 90, 0]
    assert sum(w.effective_length for w in plans) == 294
    assert plans[-1].end_frame == 294
    assert validate_windows(plans, 294)


def test_plan_windows_651_and_14404_and_vram_windows():
    six = plan_windows(651, window_frames=141, overlap_frames=39)
    assert len(six) == 6
    assert [w.start_frame for w in six] == [0, 102, 204, 306, 408, 510]
    assert [w.end_frame for w in six] == [141, 243, 345, 447, 549, 651]
    assert six[-1].end_frame == 651
    assert all(w.length == 141 for w in six)
    assert all(w.effective_length == 141 for w in six[:1]) and all(
        w.effective_length == 102 for w in six[1:]
    )
    assert sum(w.effective_length for w in six) == 651
    assert validate_windows(six, 651)

    vram30 = plan_windows(14404, vram_gb=30, overlap_frames=39)
    assert len(vram30) == 24
    assert vram30[0].start_frame == 0 and vram30[-1].end_frame == 14404
    assert all(w.length == 651 for w in vram30)
    assert vram30[-1].start_frame == 14404 - 651
    assert vram30[-1].overlap_prev >= 39
    assert vram30[-1].overlap_prev == vram30[-2].end_frame - vram30[-1].start_frame
    assert sum(w.effective_length for w in vram30) == 14404
    assert validate_windows(vram30, 14404)
    intermediate_gaps = [
        vram30[i].start_frame - vram30[i - 1].start_frame for i in range(1, len(vram30) - 1)
    ]
    assert intermediate_gaps and all(gap == 612 for gap in intermediate_gaps)
    assert all(gap % 17 == 0 for gap in intermediate_gaps)
    last_gap = vram30[-1].start_frame - vram30[-2].start_frame
    assert last_gap > 0 and last_gap % 17 == 0 and last_gap <= 612

    ten_gb = plan_windows(651, vram_gb=10)
    assert len(ten_gb) == 3
    assert [w.start_frame for w in ten_gb] == [0, 204, 408]
    assert ten_gb[-1].end_frame == 651
    assert validate_windows(ten_gb, 651)

    twenty_two = plan_windows(651, vram_gb=22)
    assert len(twenty_two) == 2
    assert [w.start_frame for w in twenty_two] == [0, 170]
    assert [w.end_frame for w in twenty_two] == [481, 651]
    assert twenty_two[-1].overlap_prev == 311
    assert [w.effective_length for w in twenty_two] == [481, 170]
    assert validate_windows(twenty_two, 651)

    two = plan_windows(294, window_frames=243)
    assert [w.start_frame for w in two] == [0, 51]
    assert [w.end_frame for w in two] == [243, 294]
    assert two[-1].overlap_prev == 192
    assert [w.effective_length for w in two] == [243, 51]
    assert validate_windows(two, 294)


def test_plan_windows_property_invariants_over_matrix():
    totals = (22, 39, 141, 243, 294, 481, 651, 2011, 14404)
    windows = (141, 243, 362, 481, 651)
    for total in totals:
        for window in windows:
            if total <= window:
                plans = plan_windows(total, window_frames=window, overlap_frames=39)
                assert len(plans) == 1 and validate_windows(plans, total)
                continue
            plans = plan_windows(total, window_frames=window, overlap_frames=39)
            assert validate_windows(plans, total)
            assert plans[0].start_frame == 0
            assert plans[-1].end_frame == total
            assert all(w.length == window for w in plans)
            assert sum(w.effective_length for w in plans) == total
            assert all(w.effective_start == w.start_frame for w in plans[:1])
            for i, item in enumerate(plans):
                assert item.index == i
                assert 0 <= item.start_frame < item.end_frame <= total
                assert item.effective_start == item.start_frame if i == 0 else item.effective_start == plans[i - 1].end_frame
                assert item.effective_end == item.end_frame
                assert item.effective_length > 0
                if i:
                    assert item.start_frame > plans[i - 1].start_frame
                    assert item.start_frame <= plans[i - 1].end_frame
                    assert item.overlap_prev == plans[i - 1].end_frame - item.start_frame
                    assert item.overlap_prev >= 39
                    assert plans[i - 1].overlap_next == item.overlap_prev
                    assert (item.start_frame - plans[i - 1].start_frame) % 17 == 0
                else:
                    assert item.overlap_prev == 0
            assert plans[-1].overlap_next == 0


def test_plan_windows_invalid_inputs_raise():
    for bad_total in (0, -22, 5, 21, 23, 294.0, True, "294", 14405):
        with pytest.raises(ValueError):
            plan_windows(bad_total)  # type: ignore[arg-type]
    for bad_window in (0, 22 - 1, 23, 100, 40, 14405, 294.0, True):
        with pytest.raises(ValueError):
            plan_windows(294, window_frames=bad_window)  # type: ignore[arg-type]
    for bad_overlap in (0, 5, 23, 40, 100, 294.0, True):
        with pytest.raises(ValueError):
            plan_windows(294, window_frames=141, overlap_frames=bad_overlap)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        plan_windows(294, window_frames=141, overlap_frames=141)
    with pytest.raises(ValueError):
        plan_windows(294, window_frames=141, overlap_frames=158)
    with pytest.raises(ValueError):
        plan_windows(294, window_frames=22)  # default overlap 39 >= 22
    with pytest.raises(ValueError):
        plan_windows(651, window_frames=651, vram_gb=24)  # 481 max at 24 GB
    with pytest.raises(ValueError):
        plan_windows(294, vram_gb=0)
    with pytest.raises(ValueError):
        plan_windows(294, vram_gb=float("nan"))


def test_trim_extra_frames_and_tail_info():
    assert trim_extra_frames(294, 288) == 6
    assert trim_extra_frames(294, 294) == 0
    assert trim_extra_frames(192, 192) == 0
    assert trim_extra_frames(294, 293) == 1
    assert trim_extra_frames(14404, 14400) == 4
    assert trim_extra_frames(175, 168) == 7
    for bad in ((0, 1), (294, 0), (-294, 288), (294, 295), (294, 300), (294.0, 288), (294, True)):
        with pytest.raises(ValueError):
            trim_extra_frames(*bad)  # type: ignore[arg-type]

    info = trim_tail_info(294, 288)
    assert info.total_frames == 294 and info.target_frames == 288
    assert info.extra_frames == 6 and info.needs_trim is True
    assert info.generated_seconds == pytest.approx(12.25)
    assert info.target_seconds == pytest.approx(12.0)
    assert info.to_dict()["needs_trim"] is True
    same = trim_tail_info(294, 294)
    assert same.extra_frames == 0 and same.needs_trim is False
    assert same.target_seconds == pytest.approx(12.25)


def test_snap_up_then_trim_loop():
    for seconds in (1, 2, 3, 8, 7, 12.25, 27.5):
        frames = snap_seconds_to_frames(seconds)
        target = math.ceil(seconds * FPS - 1e-9)
        extra = trim_extra_frames(frames, target)
        assert frames - extra == target
        assert extra >= 0
        assert is_valid_frames(frames)

def test_plan_windows_other_valid_overlaps():
    for overlap in (22, 39, 73, 90):
        for total, window in ((294, 141), (651, 243), (2011, 481)):
            plans = plan_windows(total, window_frames=window, overlap_frames=overlap)
            assert validate_windows(plans, total)
            assert plans[0].start_frame == 0 and plans[-1].end_frame == total
            assert sum(w.effective_length for w in plans) == total
            assert all(w.overlap_prev >= overlap for w in plans[1:])
            for i in range(1, len(plans)):
                assert (plans[i].start_frame - plans[i - 1].start_frame) % 17 == 0

