"""Tests for long-video window planning and prompt splitting (P1-2)."""

from __future__ import annotations

import re

import pytest

from app.pipeline.models import Beat
from app.pipeline.windowing import (
    DEFAULT_OVERLAP_FRAMES,
    H3_SCHEMA,
    PIPELINE_SCHEMA,
    WINDOW_PRESETS,
    PromptFormatError,
    SectionSpec,
    build_window_rewrite_template,
    continuation_line,
    contract_checks,
    is_valid_frame_count,
    join_prompt_segments,
    merge_keeps_plan,
    parse_prompt_sections,
    parse_shots,
    plan_windows,
    split_prompt_segments,
    split_prompt_windows,
    split_storyboard_windows,
    storyboard_prompt,
    validate_segments_count,
)

H3_PROMPT = """subject_definitions:
- 小葉：短髮少女，紅色外套。
- 阿海：漁夫，藍色上衣。

summary:
小葉在黃昏沙灘撿到一隻貝殼，阿海走過來搭話。

retention_analysis:
小葉與阿海的外觀、服裝與場景光線保持一致。

detailed_description:
[Shot 1] 0.00–3.00 秒
小葉走進沙灘，低頭尋找貝殼。<d>[Chinese] 今天的風真舒服。</d>
[Shot 2] 3.00–4.50 秒
小葉蹲下撿起貝殼，鏡頭推近。<d>[Chinese] 這隻貝殼好漂亮。</d>
[Shot 3] At 00:09.500
阿海從畫面右側走來，揮手打招呼。<d>[Chinese] 你在找什麼？</d>
[Shot 4] At 00:11.000
阿海指著遠方燈塔，小葉抬頭。<d>[Chinese] 那邊有船。</d>
[Shot 5]
鏡頭拉遠，兩人並肩看海。<d>[Chinese] 明天再來。</d>

overall_soundscape:
海浪聲與腳步聲，角色對話清楚。

non_diegetic_music:
輕柔吉他配樂，音量低於對白。
"""

PIPELINE_PROMPT = """integrated_multimodal_description:
3dsrx, 小葉在沙灘走動。
[Shot 1] 0.00–4.00 秒
小葉看向遠方，鏡頭緩慢橫移。
[Shot 2] 12.00–20.00 秒
小葉撿起貝殼。<d>Look at this shell!</d>

overall_soundscape: waves and footsteps.

non_diegetic_music: soft guitar.
"""


def _plans_600():
    return plan_windows(600, 243, DEFAULT_OVERLAP_FRAMES, fps=24)


def _segments_600():
    return split_prompt_windows(H3_PROMPT, 600, 243, fps=24)


def _shot_section(segment):
    parsed = parse_prompt_sections(segment)
    return parsed.body("detailed_description")


def _insert_before_overall(segment, text):
    return segment.replace("\n\noverall_soundscape:", f"\n{text}\n\noverall_soundscape:", 1)


# ---------------------------------------------------------------------------
# Window geometry
# ---------------------------------------------------------------------------


def test_valid_frame_counts_and_presets():
    for preset in WINDOW_PRESETS:
        assert is_valid_frame_count(preset)
        assert (preset - 5) % 17 == 0
    assert is_valid_frame_count(DEFAULT_OVERLAP_FRAMES)
    assert not is_valid_frame_count(240)
    assert not is_valid_frame_count(21)
    assert not is_valid_frame_count(5)
    assert not is_valid_frame_count(True)
    assert not is_valid_frame_count(243.0)


def test_plan_windows_step_last_flush_and_effective_ranges():
    plans = _plans_600()
    assert [p.start_frame for p in plans] == [0, 204, 357]
    assert [p.end_frame for p in plans] == [243, 447, 600]
    assert [p.frames for p in plans] == [243, 243, 243]
    # Effective (new content) ranges tile [0, total_frames) exactly.
    assert [(p.effective_start_frame, p.effective_end_frame) for p in plans] == [
        (0, 243),
        (243, 447),
        (447, 600),
    ]
    assert [p.effective_frames for p in plans] == [243, 204, 153]
    assert sum(p.effective_frames for p in plans) == 600
    # Last window is flushed to the end rather than starting at 408.
    assert plans[-1].end_frame == 600
    assert plans[-1].start_frame == 600 - 243
    # Continuation head equals overlap for regular windows.
    assert plans[0].continuation_head_frames == 0
    assert plans[1].continuation_head_frames == 39
    assert plans[2].continuation_head_frames == 447 - 357
    assert plans[1].effective_start_sec == pytest.approx(243 / 24)
    assert plans[1].effective_end_sec == pytest.approx(447 / 24)
    assert plans[0].to_dict()["frames"] == 243
    assert plans[0].to_dict()["effective_frames"] == 243


def test_plan_windows_step_is_multiple_of_17():
    # Both window and overlap are 17n+5, so (window - overlap) is always a
    # multiple of 17 and the step equals window - overlap.
    plans = plan_windows(400, 141, 39, fps=24)
    assert plans[1].start_frame - plans[0].start_frame == 102
    assert plans[1].start_frame % 17 == 0
    assert plan_windows(1000, 362, 39)[1].start_frame == 323
    plans = plan_windows(2000, 481, 39, fps=24)
    assert plans[1].start_frame == 442
    assert 442 == (481 - 39) and 442 % 17 == 0


def test_plan_windows_single_window_when_total_within_window():
    plans = plan_windows(200, 243, 39, fps=24)
    assert len(plans) == 1
    assert plans[0].start_frame == 0
    assert plans[0].end_frame == 200
    assert plans[0].effective_frames == 200
    exact = plan_windows(243, 243, 39, fps=24)
    assert len(exact) == 1 and exact[0].frames == 243


def test_plan_windows_invalid_inputs():
    with pytest.raises(ValueError):
        plan_windows(0, 243)
    with pytest.raises(ValueError):
        plan_windows(600, 240)
    with pytest.raises(ValueError):
        plan_windows(600, 243, overlap=40)
    with pytest.raises(ValueError):
        plan_windows(600, 39, overlap=39)
    with pytest.raises(ValueError):
        plan_windows(600, 243, fps=0)


# ---------------------------------------------------------------------------
# Shot parsing (three time spellings)
# ---------------------------------------------------------------------------


def test_parse_shots_accepts_range_clock_and_even_distribution():
    body = """開場說明
[Shot 1] 3.00–4.50 秒
小葉走進沙灘。
[Shot 2] At 00:04.200
阿海揮手。
[Shot 3]
兩人一起看海。
"""
    intro, shots = parse_shots(body, 240, 24)
    assert intro == "開場說明"
    assert [s.index for s in shots] == [1, 2, 3]
    assert shots[0].start_sec == pytest.approx(3.0)
    assert shots[0].end_sec == pytest.approx(4.5)
    assert (shots[0].start_frame, shots[0].end_frame) == (72, 108)
    assert shots[1].start_sec == pytest.approx(4.2)
    # Clock-only shot ends at the next shot's (evenly spaced) start.
    assert shots[1].end_sec == pytest.approx(20 / 3, abs=1e-3)
    assert shots[2].start_sec == pytest.approx(20 / 3, abs=1e-3)
    assert shots[2].end_sec == pytest.approx(10.0)
    assert shots[0].body == "小葉走進沙灘。"


def test_parse_shots_supports_hyphen_and_seconds_suffixes():
    _intro, shots = parse_shots("[Shot 1] 0-4s first\n[Shot 2] 4.0 to 8.5 seconds second\n", 240, 24)
    assert [s.index for s in shots] == [1, 2]
    assert shots[0].start_sec == 0 and shots[0].end_sec == 4
    assert shots[1].start_sec == 4 and shots[1].end_sec == 8.5
    assert shots[0].body == "first"
    assert shots[1].body == "second"


def test_parse_shots_without_any_time_splits_evenly():
    body = "[Shot 1] one\n[Shot 2] two\n[Shot 3] three\n[Shot 4] four\n"
    _intro, shots = parse_shots(body, 480, 24)  # 20 s
    starts = [s.start_sec for s in shots]
    ends = [s.end_sec for s in shots]
    assert starts == pytest.approx([0.0, 5.0, 10.0, 15.0])
    assert ends == pytest.approx([5.0, 10.0, 15.0, 20.0])


def test_extract_dialogue_formats():
    body = """[Shot 1] 0.00–2.00 秒
小葉說。<d>[Chinese] 你好嗎？</d>
[Shot 2] 2.00–4.00 秒
阿海 says "I am fine!"
[Shot 3] 4.00–6.00 秒
她低聲說「快走」，又用“別回頭”提醒。
"""
    _intro, shots = parse_shots(body, 144, 24)
    assert shots[0].dialogues == ("[Chinese] 你好嗎？",)
    assert shots[1].dialogues == ("I am fine!",)
    assert shots[2].dialogues == ("快走", "別回頭")


def test_parse_shots_errors():
    with pytest.raises(PromptFormatError) as exc:
        parse_shots("[Shot 0] continuation\n", 240, 24)
    assert exc.value.code == "reserved_shot_zero"
    with pytest.raises(PromptFormatError) as exc:
        parse_shots("[Shot 1] 0–2 秒 a\n[Shot 1] 2–4 秒 b\n", 240, 24)
    assert exc.value.code == "duplicate_shot"
    with pytest.raises(PromptFormatError) as exc:
        parse_shots("[Shot 1] 50.00–55.00 秒 a\n", 240, 24)
    assert exc.value.code in {"shot_start_out_of_range", "shot_end_out_of_range"}
    with pytest.raises(PromptFormatError) as exc:
        parse_shots("[Shot 1] 2.00–1.00 秒 a\n", 240, 24)
    assert exc.value.code == "invalid_shot_range"
    with pytest.raises(PromptFormatError) as exc:
        parse_shots("[Shot 1] 0–12 秒 a\n", 240, 24)
    assert exc.value.code == "shot_end_out_of_range"


# ---------------------------------------------------------------------------
# Prompt splitting
# ---------------------------------------------------------------------------


def test_split_prompt_six_sections_assigns_shots_by_start_time():
    segments = _segments_600()
    plans = _plans_600()
    assert len(segments) == len(plans) == 3
    parsed = [parse_prompt_sections(seg) for seg in segments]
    for item in parsed:
        assert item.schema.name == H3_SCHEMA.name
        assert [section.name for section in item.sections] == list(H3_SCHEMA.section_names)
        assert all(section.body.strip() for section in item.sections)

    # Window 1 owns shots 1-3 (0s, 3s, 9.5s); window 2 shots 4 (11s);
    # window 3 shot 5 (evenly distributed fallback: 20s).
    bodies = [item.body("detailed_description") for item in parsed]
    assert "[Shot 1]" in bodies[0] and "[Shot 2]" in bodies[0] and "[Shot 3]" in bodies[0]
    assert "[Shot 4]" not in bodies[0] and "[Shot 5]" not in bodies[0]
    assert "[Shot 4]" in bodies[1]
    assert "[Shot 1]" not in bodies[1] and "[Shot 3]" not in bodies[1] and "[Shot 5]" not in bodies[1]
    assert "[Shot 5]" in bodies[2]
    assert "[Shot 4]" not in bodies[2]

    # Local window time for shot 4: (264 - 204) / 24 = 2.50 s.
    assert re.search(r"\[Shot 4\] 2\.50–", bodies[1])
    # Local window time for shot 5: (480 - 357) / 24 = 5.125 s.
    assert re.search(r"\[Shot 5\] 5\.1[23]–", bodies[2])


def test_split_rewrites_local_times_within_window_duration():
    segments = _segments_600()
    plans = _plans_600()
    for segment, plan in zip(segments, plans, strict=True):
        body = _shot_section(segment)
        for match in re.finditer(r"\[Shot (\d+)\] (\d+\.\d+)–(\d+\.\d+) 秒", body):
            index = int(match.group(1))
            start, end = float(match.group(2)), float(match.group(3))
            assert start < end
            assert start >= 0
            assert end <= plan.duration_sec + 0.011, (index, end, plan.duration_sec)


def test_second_segment_starts_with_continuation_shot_zero():
    segments = _segments_600()
    plans = _plans_600()
    first = _shot_section(segments[0])
    assert "[Shot 0]" not in first
    for segment, plan in zip(segments[1:], plans[1:], strict=True):
        body = _shot_section(segment)
        first_line = next(line for line in body.splitlines() if line.strip())
        assert first_line.startswith(f"[Shot 0] 0.00–{plan.duration_sec:.2f} 秒")
        assert continuation_line(plan.duration_sec) in body
        assert "承接上一段結尾的同一鏡頭" in body
        assert "不新增動作" in body
        assert "沒有人說話" in body


def test_dialogue_appears_exactly_once_across_segments():
    segments = _segments_600()
    combined = "\n".join(_shot_section(seg) for seg in segments)
    for line in [
        "[Chinese] 今天的風真舒服。",
        "[Chinese] 這隻貝殼好漂亮。",
        "[Chinese] 你在找什麼？",
        "[Chinese] 那邊有船。",
        "[Chinese] 明天再來。",
    ]:
        assert combined.count(line) == 1


def test_summary_annotation_and_static_sections_copied():
    segments = _segments_600()
    parsed = [parse_prompt_sections(seg) for seg in segments]
    summary1 = parsed[0].body("summary")
    assert "本段僅呈現鏡頭 Shot 1、Shot 2、Shot 3" in summary1
    assert "小葉在黃昏沙灘撿到一隻貝殼" in summary1
    summary2 = parsed[1].body("summary")
    assert "本段僅呈現鏡頭 Shot 4" in summary2
    assert "窗口 2/3" in summary2
    summary3 = parsed[2].body("summary")
    assert "本段僅呈現鏡頭 Shot 5" in summary3
    for item in parsed:
        assert item.body("subject_definitions") == parse_prompt_sections(H3_PROMPT).body(
            "subject_definitions"
        )
        assert item.body("retention_analysis") == parse_prompt_sections(H3_PROMPT).body(
            "retention_analysis"
        )
        assert item.body("overall_soundscape") == parse_prompt_sections(H3_PROMPT).body(
            "overall_soundscape"
        )
        assert item.body("non_diegetic_music") == parse_prompt_sections(H3_PROMPT).body(
            "non_diegetic_music"
        )


def test_shots_across_boundaries_use_start_time_only():
    prompt = """subject_definitions:
小葉。

summary:
邊界測試。

retention_analysis:
一致。

detailed_description:
[Shot 1] At 00:09.100
在重疊區開頭，但屬於第一窗。
[Shot 2] At 00:10.125
正好在第二窗新內容起點。
[Shot 3] At 00:16.900
第二窗。
[Shot 4] At 00:18.625
正好在第三窗新內容起點。

overall_soundscape:
海浪。

non_diegetic_music:
無。
"""
    segments = split_prompt_windows(prompt, 600, 243, fps=24)
    assert len(segments) == 3
    report = contract_checks(segments, plan_windows(600, 243), source_prompt=prompt, fps=24)
    assert report.ok, report.problems
    assert report.shot_segments == {1: [1], 2: [2], 3: [2], 4: [3]}
    # The overlap shot stays in segment 1 and is not repeated in segment 2.
    assert "[Shot 1]" in _shot_section(segments[0])
    assert "[Shot 1]" not in _shot_section(segments[1])
    assert "[Shot 2]" in _shot_section(segments[1])
    assert "[Shot 3]" in _shot_section(segments[1])
    assert "[Shot 4]" in _shot_section(segments[2])


def test_window_without_new_shots_gets_continuation_instruction():
    prompt = """subject_definitions:
小葉。

summary:
只有一個鏡頭。

retention_analysis:
一致。

detailed_description:
[Shot 1] 0.50–2.00 秒
小葉站在沙灘。<d>風好大。</d>

overall_soundscape:
海浪。

non_diegetic_music:
無。
"""
    segments = split_prompt_windows(prompt, 600, 243, fps=24)
    assert len(segments) == 3
    seg2_body = _shot_section(segments[1])
    seg3_body = _shot_section(segments[2])
    assert seg2_body.startswith("[Shot 0]")
    assert "本段沒有新鏡頭" in seg2_body
    assert "不要切換鏡頭" in seg2_body
    assert seg3_body.startswith("[Shot 0]")
    assert "本段沒有新鏡頭" in seg3_body
    summary2 = parse_prompt_sections(segments[1]).body("summary")
    assert "本段沒有新鏡頭" in summary2
    report = contract_checks(segments, plan_windows(600, 243), source_prompt=prompt, fps=24)
    assert report.ok, report.problems
    assert report.shot_segments == {1: [1]}
    assert _shot_section(segments[0]).count("風好大") == 1


def test_single_window_has_no_continuation_line():
    prompt = """subject_definitions:
小葉。

summary:
短片段。

retention_analysis:
一致。

detailed_description:
[Shot 1] 0.50–3.00 秒
小葉揮手。

overall_soundscape:
海浪。

non_diegetic_music:
無。
"""
    plans = plan_windows(200, 243, fps=24)
    assert len(plans) == 1
    segments = split_prompt_windows(prompt, 200, plans, fps=24)
    assert len(segments) == 1
    assert "[Shot 0]" not in segments[0]
    assert "[Shot 1]" in segments[0]
    report = contract_checks(segments, plans, source_prompt=prompt, total_frames=200, fps=24)
    assert report.ok, report.problems


def test_split_pipeline_three_field_prompt():
    segments = split_prompt_windows(PIPELINE_PROMPT, 600, 243, fps=24)
    assert len(segments) == 3
    parsed = [parse_prompt_sections(seg, PIPELINE_SCHEMA) for seg in segments]
    for item in parsed:
        assert [section.name for section in item.sections] == list(PIPELINE_SCHEMA.section_names)
        assert item.body("overall_soundscape") == "waves and footsteps."
        assert item.body("non_diegetic_music") == "soft guitar."
    assert "[Shot 1]" in parsed[0].body("integrated_multimodal_description")
    assert "[Shot 2]" in parsed[1].body("integrated_multimodal_description")
    assert parsed[1].body("integrated_multimodal_description").startswith("[Shot 0]")
    combined = "\n".join(seg for seg in segments)
    assert combined.count("Look at this shell!") == 1
    report = contract_checks(segments, plan_windows(600, 243), source_prompt=PIPELINE_PROMPT, fps=24)
    assert report.ok, report.problems


def test_split_custom_section_schema():
    specs = [
        SectionSpec("cast"),
        SectionSpec("summary"),
        SectionSpec("shots"),
        SectionSpec("audio"),
    ]
    prompt = """cast:
小葉。

summary:
自訂格式。

shots:
[Shot 1] 0.00–2.00 秒
走動。
[Shot 2] 12.00–14.00 秒
停下。

audio:
海浪聲。
"""
    segments = split_prompt_windows(prompt, 600, 243, fps=24, section_specs=specs)
    assert len(segments) == 3
    parsed = [parse_prompt_sections(seg, section_specs=specs) for seg in segments]
    for item in parsed:
        assert [section.name for section in item.sections] == [
            "cast",
            "summary",
            "shots",
            "audio",
        ]
    assert "[Shot 1]" in parsed[0].body("shots")
    assert "[Shot 2]" in parsed[1].body("shots")
    assert parsed[1].body("shots").startswith("[Shot 0]")
    report = contract_checks(segments, plan_windows(600, 243), section_specs=specs, source_prompt=prompt)
    assert report.ok, report.problems


def test_split_storyboard_beats_and_models():
    beats = [
        Beat(
            order=1,
            start_frame=0,
            end_frame=60,
            characters=["小葉"],
            action_camera_zh="小葉站在沙灘上。",
            dialogue_en="Hello, sea!",
            speaker="小葉",
            translation_zh="你好，大海！",
        ),
        {
            "order": 2,
            "start_frame": 300,
            "end_frame": 360,
            "characters": ["小葉", "阿海"],
            "action_camera_zh": "阿海走過來。",
            "dialogue_en": "Nice to meet you.",
            "speaker": "阿海",
        },
        {
            "order": 3,
            "start_frame": 500,
            "end_frame": 580,
            "characters": ["阿海"],
            "action_camera_zh": "兩人一起看海。",
        },
    ]
    prompt = storyboard_prompt(beats, 600, fps=24)
    assert "detailed_description:" in prompt
    assert "[Shot 1]" in prompt and "[Shot 2]" in prompt and "[Shot 3]" in prompt
    segments = split_storyboard_windows(beats, 243, total_frames=600)
    assert len(segments) == 3
    report = contract_checks(segments, plan_windows(600, 243), source_prompt=prompt, fps=24)
    assert report.ok, report.problems
    assert report.shot_segments == {1: [1], 2: [2], 3: [3]}
    combined = "\n".join(_shot_section(seg) for seg in segments)
    assert combined.count("Hello, sea!") == 1
    assert combined.count("Nice to meet you.") == 1
    assert _shot_section(segments[1]).startswith("[Shot 0]")
    # Model beats without explicit total_frames infer it from max end_frame.
    segments_auto = split_storyboard_windows(beats, 243)
    assert len(segments_auto) == 3


def test_split_invalid_prompt_inputs():
    with pytest.raises(PromptFormatError) as exc:
        split_prompt_windows("", 600, 243)
    assert exc.value.code == "empty_prompt"
    with pytest.raises(PromptFormatError) as exc:
        split_prompt_windows("沒有段名的文字。", 600, 243)
    assert exc.value.code == "unrecognized_prompt_format"
    missing = "subject_definitions:\n小葉\n\nsummary:\n測試\n"
    with pytest.raises(PromptFormatError) as exc:
        split_prompt_windows(missing, 600, 243)
    assert exc.value.code == "incomplete_prompt"
    no_shots = """subject_definitions:
小葉。

summary:
沒有鏡頭。

retention_analysis:
一致。

detailed_description:
只有文字，沒有鏡頭標記。

overall_soundscape:
海浪。

non_diegetic_music:
無。
"""
    with pytest.raises(PromptFormatError) as exc:
        split_prompt_windows(no_shots, 600, 243)
    assert exc.value.code == "no_shots"
    with pytest.raises(ValueError):
        split_prompt_windows(H3_PROMPT, 600, 240)
    with pytest.raises(ValueError):
        split_prompt_windows(H3_PROMPT, 720, plan_windows(600, 243))


# ---------------------------------------------------------------------------
# Contract checks
# ---------------------------------------------------------------------------


def test_contract_checks_valid_split_passes():
    segments = _segments_600()
    report = contract_checks(
        segments, plan_windows(600, 243), source_prompt=H3_PROMPT, fps=24
    )
    assert report.ok
    assert report.problems == []
    assert report.segment_count == 3
    assert report.window_count == 3
    assert report.shot_segments == {1: [1], 2: [1], 3: [1], 4: [2], 5: [3]}
    assert all(len(value) == 1 for value in report.dialogue_segments.values())
    assert report.to_dict()["ok"] is True


def test_contract_checks_detects_wrong_segment_count():
    segments = _segments_600()
    report = contract_checks(segments[:2], plan_windows(600, 243))
    assert not report.ok
    assert any("segment count 2 != window count 3" in problem for problem in report.problems)


def test_contract_checks_detects_duplicate_and_missing_shots():
    segments = _segments_600()
    plans = plan_windows(600, 243)
    duplicated = list(segments)
    duplicated[1] = _insert_before_overall(duplicated[1], "[Shot 3] 9.00–10.00 秒\n重播舊鏡頭。")
    report = contract_checks(duplicated, plans, source_prompt=H3_PROMPT, fps=24)
    assert not report.ok
    assert any("shot 3 appears in multiple segments" in problem for problem in report.problems)

    missing = list(segments)
    seg1 = missing[0]
    start = seg1.index("[Shot 3]")
    end = seg1.index("overall_soundscape:")
    missing[0] = seg1[:start] + seg1[end:]
    report_missing = contract_checks(missing, plans, source_prompt=H3_PROMPT, fps=24)
    assert not report_missing.ok
    assert any("missing shots from source: [3]" in problem for problem in report_missing.problems)
    assert any("source dialogue missing" in problem for problem in report_missing.problems)


def test_contract_checks_detects_duplicate_dialogue():
    segments = _segments_600()
    mutated = list(segments)
    mutated[1] = _insert_before_overall(
        mutated[1], "<d>[Chinese] 這隻貝殼好漂亮。</d>"
    )
    report = contract_checks(mutated, plan_windows(600, 243), source_prompt=H3_PROMPT, fps=24)
    assert not report.ok
    assert any("dialogue appears" in problem or "dialogue repeated" in problem for problem in report.problems)


def test_contract_checks_detects_continuation_and_summary_problems():
    segments = _segments_600()
    plans = plan_windows(600, 243)

    without_cont = list(segments)
    lines = [
        line
        for line in without_cont[1].splitlines()
        if not line.startswith("[Shot 0]")
    ]
    without_cont[1] = "\n".join(lines)
    report = contract_checks(without_cont, plans, source_prompt=H3_PROMPT, fps=24)
    assert not report.ok
    assert any("must open with [Shot 0]" in problem for problem in report.problems)

    seg1_with_zero = list(segments)
    seg1_with_zero[0] = seg1_with_zero[0].replace(
        "detailed_description:\n",
        "detailed_description:\n[Shot 0] 0.00–1.00 秒：假的延續。\n",
        1,
    )
    report_zero = contract_checks(seg1_with_zero, plans, source_prompt=H3_PROMPT, fps=24)
    assert not report_zero.ok
    assert any("segment 1: must not contain a [Shot 0]" in problem for problem in report_zero.problems)

    bad_summary = list(segments)
    bad_summary[0] = re.sub(
        r"本段僅呈現鏡頭[^\n]*",
        "摘要：這天很平靜。",
        bad_summary[0],
        count=1,
    )
    report_summary = contract_checks(bad_summary, plans, source_prompt=H3_PROMPT, fps=24)
    assert not report_summary.ok
    assert any("summary does not mention" in problem for problem in report_summary.problems)


def test_contract_checks_detects_missing_section_and_bad_times():
    segments = _segments_600()
    plans = plan_windows(600, 243)
    missing_section = list(segments)
    seg = missing_section[0]
    keep = []
    skip = False
    for line in seg.splitlines():
        if line.startswith("retention_analysis:"):
            skip = True
            continue
        if skip and line.strip().endswith(":") and line.split(":")[0].strip() in H3_SCHEMA.section_names:
            skip = False
        if skip:
            continue
        keep.append(line)
    missing_section[0] = "\n".join(keep)
    report = contract_checks(missing_section, plans)
    assert not report.ok
    assert any("missing required section: retention_analysis" in problem for problem in report.problems)

    bad_time = list(segments)
    bad_time[1] = re.sub(
        r"\[Shot 4\] \d+\.\d+–\d+\.\d+ 秒",
        "[Shot 4] 2.50–12.00 秒",
        bad_time[1],
        count=1,
    )
    report_time = contract_checks(bad_time, plans)
    assert not report_time.ok
    assert any("exceeds window duration" in problem for problem in report_time.problems)

    bad_marker = list(segments)
    bad_marker[2] = bad_marker[2].replace(
        "[Shot 5]", "[Shot 5] 沒有時間的描述\n[Shot 9]", 1
    )
    report_marker = contract_checks(bad_marker, plans)
    assert not report_marker.ok
    assert any("missing a local time range" in problem for problem in report_marker.problems)


def test_contract_checks_segment_string_and_validate_count():
    segments = _segments_600()
    blob = join_prompt_segments(segments)
    assert len(split_prompt_segments(blob)) == 3
    report = contract_checks(blob, plan_windows(600, 243), source_prompt=H3_PROMPT)
    assert report.ok, report.problems
    assert validate_segments_count(segments, _plans_600()) == []
    assert validate_segments_count(blob, 3) == []
    problems = validate_segments_count(segments[:2], plan_windows(600, 243))
    assert problems and "segment count 2 != window count 3" in problems[0]
    assert validate_segments_count(["a", "  "], 2)


# ---------------------------------------------------------------------------
# Rewrite template
# ---------------------------------------------------------------------------


def test_build_window_rewrite_template_contains_timetable_and_rules():
    template = build_window_rewrite_template(
        600, 243, source_prompt=H3_PROMPT, fps=24
    )
    assert "共 3 個生成窗口" in template
    assert "0–243" in template
    assert "204–447" in template
    assert "357–600" in template
    assert "新內容全局幀" in template
    assert "243–447" in template
    assert "447–600" in template
    # Required rule content (own wording).
    for needle in [
        "剛好 3 段",
        "||",
        "subject_definitions",
        "detailed_description",
        "non_diegetic_music",
        "[Shot 0]",
        "承接上一段結尾的同一鏡頭",
        "不得重播舊鏡頭",
        "台詞",
        "不足 2 秒",
        "summary",
        "本段僅呈現",
        "0.00",
        "沒有新鏡頭",
        "原始提示詞",
    ]:
        assert needle in template, needle
    # Per-window shot hints derived from the source prompt.
    window2_row = next(line for line in template.splitlines() if line.startswith("| 2 |"))
    window3_row = next(line for line in template.splitlines() if line.startswith("| 3 |"))
    assert "Shot 4" in window2_row
    assert "Shot 5" in window3_row
    assert "小葉走進沙灘" in template
    assert continuation_line(243 / 24) in template


def test_build_window_rewrite_template_custom_and_errors():
    template = build_window_rewrite_template(
        200, 243, schema="pipeline", fps=24
    )
    assert "共 1 個生成窗口" in template
    assert "integrated_multimodal_description" in template
    assert "剛好 1 段" in template
    with pytest.raises(ValueError):
        build_window_rewrite_template(600, 243, schema="no_such_schema")


# ---------------------------------------------------------------------------
# Merge keeps / audio hints
# ---------------------------------------------------------------------------


def test_merge_keeps_plan_basic_windows():
    plans = plan_windows(600, 243)
    merge = merge_keeps_plan(plans)
    assert merge.keeps == (243, 204, 153)
    assert merge.trim_heads == (0, 39, 90)
    assert merge.trim_tails == (0, 0, 0)
    assert merge.kept_frames == 600
    assert merge.padded_frames == 0
    assert merge.output_frames == 600
    assert merge.all_audio is True
    assert merge.include_audio is True
    assert merge.needs_silence_pad == (False, False, False)
    assert merge.windows[1].local_keep_start_frame == 39
    assert merge.windows[1].local_keep_end_frame == 243
    assert merge.to_dict()["kept_frames"] == 600


def test_merge_keeps_plan_trims_extra_tail_from_snapped_render():
    merge = merge_keeps_plan(plan_windows(600, 243), 600, target_frames_per_window=260)
    assert [item.rendered_frames for item in merge.windows] == [260, 260, 260]
    assert merge.keeps == (243, 204, 153)
    assert merge.trim_heads == (0, 39, 90)
    assert merge.trim_tails == (17, 17, 17)
    assert merge.padded_frames == 0
    assert sum(item.trim_head_frames + item.keep_frames + item.trim_tail_frames for item in merge.windows) == 780


def test_merge_keeps_plan_reports_padding_for_short_render():
    merge = merge_keeps_plan(
        plan_windows(600, 243), 600, target_frames_per_window=150
    )
    # window 1: keep 150, pad 93; window 2: head 39, available 111, keep 111, pad 93;
    # window 3: head 90, available 60, keep 60, pad 93.
    assert merge.keeps == (150, 111, 60)
    assert merge.padded_frames == 93 * 3
    assert merge.trim_tails == (0, 0, 0)
    assert merge.output_frames == 600


def test_merge_keeps_plan_audio_policies():
    plans = plan_windows(600, 243)
    mixed = merge_keeps_plan(plans, audio_present=[True, False, True])
    assert mixed.all_audio is False
    assert mixed.include_audio is False
    assert mixed.audio_present == (True, False, True)
    assert mixed.needs_silence_pad == (False, False, False)

    padded = merge_keeps_plan(
        plans, audio_present=[True, False, True], pad_missing_audio=True
    )
    assert padded.all_audio is False
    assert padded.include_audio is True
    assert padded.needs_silence_pad == (False, True, False)

    all_missing = merge_keeps_plan(
        plans, audio_present=[False, False, False], pad_missing_audio=True
    )
    assert all_missing.all_audio is False
    assert all_missing.include_audio is False
    assert all_missing.needs_silence_pad == (False, False, False)

    with pytest.raises(ValueError):
        merge_keeps_plan(plans, audio_present=[True])
    with pytest.raises(ValueError):
        merge_keeps_plan(plans, 600, target_frames_per_window=[243, 243])
    with pytest.raises(ValueError):
        merge_keeps_plan(243)
