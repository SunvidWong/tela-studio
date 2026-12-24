"""Tests for backend.app.audio.dubbing (fit, limits, allocation, policy)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.audio.dubbing import (  # noqa: E402
    DubbingError,
    FitStatus,
    allocate_sentence_windows,
    check_clip_hard_limit,
    external_audio_arg,
    fit_dubbing_line,
    should_replace_audio,
)
from backend.app.audio.timeline import sentence_windows  # noqa: E402

# ---------------------------------------------------------------------------
# fit_dubbing_line: within window
# ---------------------------------------------------------------------------


def test_fit_within_window_uses_tts_directly():
    result = fit_dubbing_line("Hello, Ollie!", 3.0, 2.0)
    assert result.status is FitStatus.OK
    assert result.final_text == "Hello, Ollie!"
    assert result.final_duration_sec == pytest.approx(2.0)
    assert result.used_stretch is False
    assert result.used_stretch_ratio == 1.0
    assert result.used_llm is False
    assert result.requires_resynthesis is False
    assert result.never_exceeds_clip is True
    assert result.overflow_sec == 0.0
    # Required duration multiplier to exactly fill the window (3.0 / 2.0 > 1
    # means no shortening is needed; slow-down stretch is never applied).
    assert result.required_stretch_ratio == pytest.approx(1.5)
    assert result.to_dict()["status"] == "ok"


def test_fit_exact_window_is_ok():
    result = fit_dubbing_line("Exact", 2.0, 2.0)
    assert result.status is FitStatus.OK
    assert result.used_stretch is False
    assert result.never_exceeds_clip is True


# ---------------------------------------------------------------------------
# fit_dubbing_line: stretch within ±8%
# ---------------------------------------------------------------------------


def test_fit_within_stretch_budget_shortens_only():
    # 3.02s into 2.8s needs 0.927 stretch ratio (within 8%).
    result = fit_dubbing_line("Good morning, Ollie.", 2.8, 3.02)
    assert result.status is FitStatus.OK_STRETCH
    assert result.used_stretch is True
    assert result.used_llm is False
    assert result.used_stretch_ratio == pytest.approx(2.8 / 3.02)
    assert result.used_stretch_ratio < 1.0  # only shortens, never slows down
    assert result.final_duration_sec == pytest.approx(2.8)
    assert result.never_exceeds_clip is True
    assert result.stretch_speed_factor == pytest.approx(3.02 / 2.8)
    assert result.overflow_sec == 0.0


def test_fit_exact_eight_percent_boundary_fits_without_llm():
    # 3.1s * 0.92 = 2.852s exactly.
    tts = 3.1
    window = tts * 0.92
    called = []

    def llm(text, target):
        called.append((text, target))
        return "short"

    result = fit_dubbing_line("A slightly long line", window, tts, llm)
    assert result.status is FitStatus.OK_STRETCH
    assert result.used_stretch_ratio == pytest.approx(0.92)
    assert result.used_llm is False
    assert called == []
    assert result.never_exceeds_clip is True
    assert result.final_duration_sec <= window + 1e-9


def test_fit_custom_max_stretch():
    # 4.0s into 3.7s needs ratio 0.925; with max_stretch=0.05 it cannot fit.
    result = fit_dubbing_line("line", 3.7, 4.0, max_stretch=0.05)
    assert result.status is FitStatus.NEEDS_HUMAN
    assert result.used_stretch_ratio == pytest.approx(0.95)
    assert result.final_duration_sec == pytest.approx(3.8)
    assert result.never_exceeds_clip is False
    assert result.overflow_sec == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# fit_dubbing_line: LLM shorten -> human
# ---------------------------------------------------------------------------


def test_fit_beyond_stretch_calls_llm_shorten_and_fits():
    text = "Ollie really wants to explain every single detail of the picnic today."
    calls = []

    def llm_shorten(original, target_duration):
        calls.append((original, target_duration))
        return "Ollie explains the picnic."

    # tts 4.0s into 2.0s: max stretch gives 3.68s (still too long).
    result = fit_dubbing_line(text, 2.0, 4.0, llm_shorten)
    assert calls == [(text, 2.0)]
    assert result.status is FitStatus.OK_LLM_SHORTENED
    assert result.used_llm is True
    assert result.used_stretch is False
    assert result.used_stretch_ratio == 1.0
    assert result.final_text == "Ollie explains the picnic."
    # Estimated by character ratio (25 / 64 of 4.0s).
    assert result.requires_resynthesis is True
    assert result.final_duration_sec == pytest.approx(4.0 * len("Ollieexplainsthepicnic.") / len(text.replace(" ", "")))
    assert result.final_duration_sec <= 2.0
    assert result.never_exceeds_clip is True
    assert result.llm_target_duration_sec == 2.0
    assert result.overflow_sec == 0.0


def test_fit_llm_shortened_then_stretched():
    def llm_shorten(original, target):
        return ("Shorter line here", 2.2)  # slightly longer than 2.0 window

    result = fit_dubbing_line(
        "This is a much longer line that would never fit otherwise.", 2.0, 5.0, llm_shorten
    )
    # 2.2 * 0.92 = 2.024 > 2.0 -> wait: 2.2*0.92 = 2.024 > 2.0, so still too long.
    assert result.status is FitStatus.NEEDS_HUMAN

    def llm_shorten_fits(original, target):
        return ("Shorter line here", 2.1)  # 2.1 * 0.92 = 1.932 <= 2.0

    result2 = fit_dubbing_line(
        "This is a much longer line that would never fit otherwise.", 2.0, 5.0, llm_shorten_fits
    )
    assert result2.status is FitStatus.OK_LLM_SHORTENED
    assert result2.used_llm is True
    assert result2.used_stretch is True
    assert result2.used_stretch_ratio == pytest.approx(2.0 / 2.1)
    assert result2.final_duration_sec <= 2.0 + 1e-9
    assert result2.never_exceeds_clip is True
    assert result2.requires_resynthesis is True


def test_fit_llm_shorten_still_too_long_requires_human():
    def llm_shorten(original, target):
        return ("Still quite long", 4.0)  # 4.0*0.92=3.68 > 2.0

    result = fit_dubbing_line("Original long line", 2.0, 5.0, llm_shorten)
    assert result.status is FitStatus.NEEDS_HUMAN
    assert result.used_llm is True
    assert result.final_text == "Still quite long"
    assert result.never_exceeds_clip is False
    assert result.overflow_sec > 0
    assert result.final_duration_sec > 2.0


def test_fit_llm_returns_none_or_no_shortening_marks_human():
    calls: list[float] = []
    for retval in (None, "", "   ", "Same text unchanged"):
        calls.clear()

        def llm_shorten(original, target, _ret=retval):
            calls.append(target)
            return _ret

        text = "Same text unchanged"
        result = fit_dubbing_line(text, 2.0, 4.0, llm_shorten)
        assert calls == [2.0]
        assert result.status is FitStatus.NEEDS_HUMAN
        assert result.used_llm is False
        assert result.final_text == text
        assert result.used_stretch is True
        assert result.used_stretch_ratio == pytest.approx(0.92)
        assert result.final_duration_sec == pytest.approx(4.0 * 0.92)
        assert result.never_exceeds_clip is False
        assert result.overflow_sec == pytest.approx(4.0 * 0.92 - 2.0)


def test_fit_without_llm_marks_human():
    result = fit_dubbing_line("Too long for the window", 2.0, 4.0)
    assert result.status is FitStatus.NEEDS_HUMAN
    assert result.used_llm is False
    assert result.used_stretch is True
    assert result.used_stretch_ratio == pytest.approx(0.92)
    assert result.final_duration_sec == pytest.approx(3.68)
    assert result.never_exceeds_clip is False
    assert result.overflow_sec == pytest.approx(1.68)
    assert "llm_shorten_fn" in result.notes
    assert result.llm_target_duration_sec is None


def test_fit_llm_mapping_result_and_tuple_estimate():
    def llm_mapping(original, target):
        return {"text": "Short", "estimated_duration_sec": 1.5}

    result = fit_dubbing_line("A very long line of dialogue", 2.0, 4.5, llm_mapping)
    assert result.status is FitStatus.OK_LLM_SHORTENED
    assert result.final_text == "Short"
    assert result.final_duration_sec == pytest.approx(1.5)
    assert result.never_exceeds_clip is True


def test_fit_llm_bad_return_type_raises():
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 1.0, 3.0, lambda text, target: 42)


def test_fit_llm_exception_falls_back_to_human():
    def failing_llm(text, target):
        raise RuntimeError("provider timeout")

    result = fit_dubbing_line("A long line that cannot fit", 2.0, 4.0, failing_llm)
    assert result.status is FitStatus.NEEDS_HUMAN
    assert result.used_llm is False
    assert result.never_exceeds_clip is False
    assert "provider timeout" in result.notes
    # Positional max_stretch still works for API compatibility.
    positional = fit_dubbing_line("line", 3.7, 4.0, None, 0.05)
    assert positional.used_stretch_ratio == pytest.approx(0.95)


# ---------------------------------------------------------------------------
# fit_dubbing_line: 12.25s hard limit
# ---------------------------------------------------------------------------


def test_fit_clamps_window_to_12_25s_hard_limit():
    # A bad storyboard beat of 20s must still be capped at 12.25s.
    result = fit_dubbing_line("Twelve second line", 20.0, 12.0)
    assert result.window_clamped is True
    assert result.effective_window_sec == pytest.approx(12.25)
    assert result.image_window_sec == 20.0
    assert result.hard_limit_sec == 12.25
    assert result.status is FitStatus.OK
    assert result.final_duration_sec <= 12.25
    assert result.never_exceeds_clip is True
    assert "clamped" in result.notes


def test_fit_never_overflows_12_25s_even_when_window_is_larger():
    # 13.0s TTS into a 20s window -> effective window 12.25s -> stretch 12.25/13 = 0.9423.
    result = fit_dubbing_line("Long line", 20.0, 13.0)
    assert result.window_clamped is True
    assert result.status is FitStatus.OK_STRETCH
    assert result.used_stretch_ratio == pytest.approx(12.25 / 13.0)
    assert result.final_duration_sec <= 12.25 + 1e-9
    assert result.never_exceeds_clip is True


def test_fit_hard_limit_without_llm_reports_overflow():
    # 14s into 20s window -> 14*0.92 = 12.88 > 12.25 -> human.
    result = fit_dubbing_line("Very long line", 20.0, 14.0)
    assert result.window_clamped is True
    assert result.status is FitStatus.NEEDS_HUMAN
    assert result.never_exceeds_clip is False
    assert result.final_duration_sec == pytest.approx(12.88)
    assert result.overflow_sec == pytest.approx(0.63)


def test_fit_hard_limit_with_llm_fits():
    def llm_shorten(original, target):
        assert target == 12.25
        return ("Shorter text", 11.5)

    result = fit_dubbing_line("Very long line", 20.0, 14.0, llm_shorten)
    assert result.status is FitStatus.OK_LLM_SHORTENED
    assert result.final_duration_sec == pytest.approx(11.5)
    assert result.never_exceeds_clip is True
    assert result.llm_target_duration_sec == 12.25


def test_fit_custom_hard_limit_and_validation():
    result = fit_dubbing_line("line", 10.0, 3.0, hard_limit_sec=5.0)
    assert result.window_clamped is True
    assert result.final_duration_sec == pytest.approx(3.0)
    with pytest.raises(DubbingError):
        fit_dubbing_line("", 2.0, 2.0)
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 0.0, 2.0)
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 2.0, 0.0)
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 2.0, 2.0, max_stretch=-0.1)
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 2.0, 2.0, max_stretch=0.5)
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 2.0, 2.0, llm_shorten_fn="not callable")
    with pytest.raises(DubbingError):
        fit_dubbing_line("line", 2.0, 2.0, hard_limit_sec=0)


# ---------------------------------------------------------------------------
# Hard limit helper
# ---------------------------------------------------------------------------


def test_check_clip_hard_limit():
    ok = check_clip_hard_limit(12.25)
    assert ok.ok is True and ok.overflow_sec == 0.0
    ok2 = check_clip_hard_limit(12.0)
    assert ok2.ok is True
    over = check_clip_hard_limit(12.5)
    assert over.ok is False
    assert over.overflow_sec == pytest.approx(0.25)
    assert over.to_dict()["limit_sec"] == 12.25
    with pytest.raises(DubbingError):
        check_clip_hard_limit(-1.0)
    with pytest.raises(DubbingError):
        check_clip_hard_limit(1.0, limit_sec=0)


# ---------------------------------------------------------------------------
# Multi-line window allocation
# ---------------------------------------------------------------------------


def test_allocate_one_line_per_window_non_overlapping():
    windows = [(0.0, 2.0), (2.0, 4.0), (4.0, 6.0)]
    slots = allocate_sentence_windows([1.5, 2.0, 1.0], windows)
    assert len(slots) == 3
    for slot in slots:
        assert slot.fits_without_stretch is True
        assert slot.fits_with_stretch is True
        assert slot.overflow_sec == 0.0
        assert slot.needed_stretch_ratio == 1.0
    assert [slot.window_index for slot in slots] == [0, 1, 2]
    for previous, current in itertools.pairwise(slots):
        assert current.start_sec >= previous.end_sec - 1e-9
    assert slots[-1].end_sec <= 6.0 + 1e-9


def test_allocate_multiple_lines_in_one_window_fits_with_stretch():
    # Two lines (2.5s + 2.5s) inside one 5.0s window: total 5.0 -> both full.
    slots = allocate_sentence_windows([2.5, 2.5], [(0.0, 5.0)])
    assert len(slots) == 2
    assert slots[0].start_sec == pytest.approx(0.0)
    assert slots[0].end_sec == pytest.approx(2.5)
    assert slots[1].start_sec == pytest.approx(2.5)
    assert slots[1].end_sec == pytest.approx(5.0)
    assert all(slot.fits_without_stretch for slot in slots)

    # Two lines (3.0s + 3.0s) into 5.0s: mins 2.76 each = 5.52 > 5.0 -> proportionally
    # split 2.76/5.52 * 5 = 2.5 each -> still short of the 2.76 min -> overflow.
    tight = allocate_sentence_windows([3.0, 3.0], [(0.0, 5.0)])
    assert tight[0].allocated_duration_sec == pytest.approx(2.5)
    assert tight[0].fits_with_stretch is False
    assert tight[0].overflow_sec == pytest.approx(0.26)
    assert tight[0].needed_stretch_ratio == pytest.approx(2.5 / 3.0)

    # 2.7s + 2.8s into 5.0s: mins 2.484 + 2.576 = 5.06 > 5 -> slight overflow.
    # 2.5s + 2.6s into 5.0s: mins 2.3 + 2.392 = 4.692 <= 5 -> leftover fills.
    mixed = allocate_sentence_windows([2.5, 2.6], [(0.0, 5.0)])
    assert all(slot.fits_with_stretch for slot in mixed)
    assert mixed[0].start_sec == pytest.approx(0.0)
    assert mixed[1].start_sec == pytest.approx(mixed[0].end_sec)
    assert mixed[-1].end_sec <= 5.0 + 1e-9
    assert sum(slot.allocated_duration_sec for slot in mixed) == pytest.approx(5.0)
    # Leftover (0.308s) is shared in proportion to each line's remaining need.
    assert mixed[0].allocated_duration_sec == pytest.approx(2.3 + 0.308 * 0.2 / 0.408)
    assert mixed[1].allocated_duration_sec == pytest.approx(2.392 + 0.308 * 0.208 / 0.408)


def test_allocate_more_lines_than_windows_groups_in_order():
    windows = [(0.0, 4.0), (4.0, 10.0)]
    slots = allocate_sentence_windows([2.0, 2.0, 3.0], windows)
    assert len(slots) == 3
    # 3 lines -> 2 windows: window0 gets lines 0,1; window1 gets line 2.
    assert [slot.window_index for slot in slots] == [0, 0, 1]
    assert [slot.line_index for slot in slots] == [0, 1, 2]
    assert slots[0].start_sec == pytest.approx(0.0)
    assert slots[1].end_sec == pytest.approx(4.0)
    assert slots[2].start_sec == pytest.approx(4.0)
    assert slots[2].fits_without_stretch is True
    for prev, cur in itertools.pairwise(slots):
        assert cur.start_sec >= prev.end_sec - 1e-9


def test_allocate_windows_clipped_to_hard_limit_and_normalized():
    # Second window extends past 12.25s and overlaps; must be clipped.
    windows = [(10.0, 11.5), (11.0, 14.0)]
    slots = allocate_sentence_windows([1.0, 1.0], windows, hard_limit_sec=12.25)
    assert len(slots) == 2
    assert slots[0].end_sec <= 11.5 + 1e-9
    assert slots[1].start_sec >= slots[0].end_sec - 1e-9
    assert slots[1].end_sec <= 12.25 + 1e-9

    # Unsorted windows are sorted before allocation.
    slots_sorted = allocate_sentence_windows([1.0, 1.0], [(5.0, 6.0), (0.0, 2.0)])
    assert slots_sorted[0].start_sec == pytest.approx(0.0)
    assert slots_sorted[1].start_sec == pytest.approx(5.0)

    # SentenceWindow objects from sentence_windows work directly.
    windows_from_beats = sentence_windows(
        [
            {"start_frame": 0, "end_frame": 48, "lines": ["One", "Two"]},
            {"start_frame": 48, "end_frame": 96, "text": "Three"},
        ],
        fps=24.0,
    )
    assert len(windows_from_beats) == 3
    slots_from_beats = allocate_sentence_windows([0.8, 0.8, 1.5], windows_from_beats[:2])
    assert len(slots_from_beats) == 3
    assert slots_from_beats[-1].end_sec <= 4.0 + 1e-9


def test_allocate_validation_errors():
    assert allocate_sentence_windows([], [(0.0, 1.0)]) == []
    with pytest.raises(DubbingError):
        allocate_sentence_windows([1.0], [])
    with pytest.raises(DubbingError):
        allocate_sentence_windows([0.0], [(0.0, 1.0)])
    with pytest.raises(DubbingError):
        allocate_sentence_windows([1.0], [(2.0, 2.0)])
    with pytest.raises(DubbingError):
        allocate_sentence_windows([1.0], [(0.0, 1.0)], max_stretch=0.9)
    with pytest.raises(DubbingError):
        allocate_sentence_windows([1.0], [(0.0, 30.0)], hard_limit_sec=0)
    with pytest.raises(DubbingError):
        allocate_sentence_windows("nope", [(0.0, 1.0)])  # type: ignore[arg-type]
    with pytest.raises(DubbingError):
        allocate_sentence_windows([1.0], [("bad", "window")])  # type: ignore[list-item]


# ---------------------------------------------------------------------------
# Dialogue strategy: should_replace_audio
# ---------------------------------------------------------------------------


def test_should_replace_audio_native_first():
    # No Whisper issues -> never replace, even after many retries.
    assert should_replace_audio([], 5) is False
    assert should_replace_audio(None, 10) is False
    assert should_replace_audio({"ok": True}, 4) is False
    # Issues but fewer than 2 retries -> keep native, retry first.
    assert should_replace_audio(["missing line"], 0) is False
    assert should_replace_audio(["missing line"], 1) is False
    assert should_replace_audio({"ok": False}, 1) is False


def test_should_replace_audio_after_two_retries_with_issues():
    assert should_replace_audio(["missing line"], 2) is True
    assert should_replace_audio(["extra line"], 3) is True
    assert should_replace_audio(["wrong pronunciation"], 2) is True
    assert should_replace_audio({"ok": False, "issues": ["missing"]}, 2) is True
    assert should_replace_audio({"issues": [{"type": "repeat", "count": 2}]}, 2) is True
    assert should_replace_audio({"status": "mismatch"}, 2) is True
    assert should_replace_audio({"status": "fail"}, 2) is True
    assert should_replace_audio({"issues": []}, 2) is False
    assert should_replace_audio({"status": "pass"}, 2) is False
    assert should_replace_audio("missing sentence", 2) is True
    assert should_replace_audio("", 2) is False
    assert should_replace_audio(True, 2) is True
    assert should_replace_audio(False, 2) is False


def test_should_replace_audio_rejects_bad_retries():
    with pytest.raises(DubbingError):
        should_replace_audio([], True)  # type: ignore[arg-type]
    with pytest.raises(DubbingError):
        should_replace_audio([], "2")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# tela --audio argument mapping
# ---------------------------------------------------------------------------


def test_external_audio_arg_policy_mapping():
    assert external_audio_arg("native") == ["--audio", "generate"]
    assert external_audio_arg("native_music_off") == ["--audio", "generate"]
    assert external_audio_arg("NATIVE") == ["--audio", "generate"]
    # Explicit tela modes pass through for probing / special cases.
    assert external_audio_arg("generate") == ["--audio", "generate"]
    assert external_audio_arg("none") == ["--audio", "none"]
    assert external_audio_arg("forced") == ["--audio", "forced"]

    dub_path = r"D:\TelaStudio\projects\Ollie\audio\dub_ep01.wav"
    assert external_audio_arg("external_dub", dub_path) == ["--audio", dub_path]
    # Spaces, Chinese and shell characters stay a single argv token.
    tricky = r"D:\TelaStudio\projects\Ollie 系列\配音; rm -rf $(x).wav"
    assert external_audio_arg("external_dub", tricky) == ["--audio", tricky]


def test_external_audio_arg_errors():
    with pytest.raises(DubbingError):
        external_audio_arg("external_dub")
    with pytest.raises(DubbingError):
        external_audio_arg("external_dub", "")
    with pytest.raises(DubbingError):
        external_audio_arg("external_dub", "bad\npath.wav")
    with pytest.raises(DubbingError):
        external_audio_arg("external_dub", "-option.wav")
    with pytest.raises(DubbingError):
        external_audio_arg("dolby")
    with pytest.raises(DubbingError):
        external_audio_arg(123)  # type: ignore[arg-type]
