"""Tests for the promptCoach format-anchor guard."""

from __future__ import annotations

import json

import pytest

from app.prompts import coach

ORIGINAL = (
    "subject_definitions:\n"
    "<Subject 1> is Mia (S1) in <Picture 1>.\n\n"
    "summary:\n"
    "[reference generation] The target video follows [Shot 1].\n\n"
    "detailed_description:\n"
    "[Shot 1] Cinematic, live-action, Mia opens the door. 图1= Mia\n"
    "0.00-2.00 她推开门，风吹进来。\n\n"
    "overall_soundscape:\nwind through the doorway\n\n"
    "non_diegetic_music:\nN/A\n"
)


def test_extract_format_anchors_finds_headings_shots_times_and_picture_refs():
    anchors = coach.extract_format_anchors(ORIGINAL)
    assert "subject_definitions:" in anchors
    assert "summary:" in anchors
    assert "detailed_description:" in anchors
    assert "overall_soundscape:" in anchors
    assert "non_diegetic_music:" in anchors
    assert "[Shot 1]" in anchors
    assert "0.00-2.00" in anchors
    assert "图1=" in anchors
    # Duplicates are removed case-insensitively.
    assert len([a for a in anchors if a == "subject_definitions:"]) == 1

    zh = coach.extract_format_anchors("画面：雨夜\n镜头：中景\n声音：雨声\n[Shot 1] 0.00 to 1.50\n图2 = 主角")
    assert "画面" in zh and "镜头" in zh and "声音" in zh
    assert "[Shot 1]" in zh
    assert "0.00 to 1.50" in zh
    assert "图2=" in zh


def test_guard_expansion_accepts_preserved_anchors_and_flags_missing():
    candidate = ORIGINAL.replace(
        "Mia opens the door.",
        "Mia hesitates, then pushes the heavy door open, hair lifting in the wind.",
    )
    check = coach.guard_expansion(ORIGINAL, candidate)
    assert check.ok
    assert check.missing == []
    assert check.needs_retry is False
    assert check.prompt == candidate.strip()

    broken = "画面：雨夜\n镜头：中景\nMia opens the door and looks outside.\n"
    check = coach.guard_expansion(ORIGINAL, broken)
    assert not check.ok
    assert check.needs_retry
    assert "[Shot 1]" in check.missing
    assert "subject_definitions:" in check.missing
    assert check.break_reason and "丢掉了原格式" in check.break_reason
    assert check.feedback and "必须保留原文" in check.feedback

    # Original has no headings but the expansion invents H3 fields -> rejected.
    plain = "一只橘猫趴在窗台上，阳光照在毛上。"
    switched = (
        "subject_definitions:\n<Subject 1> is a cat.\n\n"
        "detailed_description:\n[Shot 1] A cat naps on the windowsill in warm sunlight."
    )
    reason = coach.format_break_reason(plain, switched)
    assert reason == "扩写把原文改成了另一套分段格式"


def test_guard_detects_lost_duplicate_and_reordered_anchors():
    two_shots = (
        "detailed_description:\n"
        "[Shot 1] Cinematic, Mia opens the door.\n"
        "[Shot 2] At 00:03.000, the shot cuts to Mia looking outside.\n"
    )
    reordered = (
        "detailed_description:\n"
        "[Shot 2] At 00:03.000, the shot cuts to Mia looking outside.\n"
        "[Shot 1] Cinematic, Mia opens the door.\n"
    )
    check = coach.guard_expansion(two_shots, reordered)
    assert not check.ok
    assert check.needs_retry
    assert "顺序" in (check.break_reason or "")
    assert coach.missing_anchors(two_shots, reordered) == []

    duplicate_anchor = (
        "detailed_description:\n"
        "[Shot 1] Cinematic, Mia opens the door. [Shot 1] The camera holds.\n"
    )
    lost_duplicate = "detailed_description:\n[Shot 1] Cinematic, Mia opens the door.\n"
    check = coach.guard_expansion(duplicate_anchor, lost_duplicate)
    assert not check.ok
    assert "应出现 2 次，实际 1 次" in (check.break_reason or "")
    assert coach.missing_anchors(duplicate_anchor, lost_duplicate) == []

    # Extra anchors inserted between original anchors are fine.
    extra = (
        "detailed_description:\n"
        "[Shot 0] Inserted pickup.\n"
        "[Shot 1] Cinematic, Mia opens the door.\n"
        "[Shot 2] At 00:03.000, the shot cuts to Mia looking outside.\n"
    )
    assert coach.guard_expansion(two_shots, extra).ok


def test_reasoning_dump_detection_and_parse_output():
    dump = (
        "需要判断用户当前提示词是六段格式，需要输出 JSON。系统规则要求只输出 JSON，"
        "我们应保留原有标题，因此我先分析再给出结果。"
    )
    assert coach.is_reasoning_dump(dump)
    assert not coach.is_reasoning_dump("Mia opens the door slowly and the wind lifts her hair.")
    assert not coach.is_reasoning_dump("需要判断")  # too short

    check = coach.guard_expansion(ORIGINAL, ORIGINAL + "\n" + dump)
    assert not check.ok
    assert check.reasoning_dump
    assert "分析过程" in (check.break_reason or "")

    parsed = coach.parse_expansion_output(
        json.dumps({"prompt": ORIGINAL, "note": "加厚了动作"}, ensure_ascii=False)
    )
    assert parsed == (ORIGINAL.strip(), "加厚了动作")
    assert coach.parse_expansion_output("```json\n{\"prompt\":\"short\"}\n```") is None
    raw = coach.parse_expansion_output("A much longer raw prompt body without JSON.")
    assert raw is not None and raw[0].startswith("A much longer")
    assert coach.parse_expansion_output(dump) is None


def test_optimize_with_guard_retries_once_and_returns_valid_result():
    calls = []
    good = ORIGINAL.replace("Mia opens the door.", "Mia slowly pushes the door open.")
    broken = "画面：雨夜\n镜头：中景\nMia opens the door.\n"

    def expander(messages):
        calls.append(messages)
        if len(calls) == 1:
            return json.dumps({"prompt": broken, "note": "first try"})
        return json.dumps({"prompt": good, "note": "second try"})

    result = coach.optimize_with_guard(ORIGINAL, expander, hint="更有画面感", duration=8)
    assert result.ok
    assert result.prompt == good.strip()
    assert result.note == "second try"
    assert result.attempts == 2
    assert len(calls) == 2
    assert "上次结果不合格" in calls[1][1]["content"]
    assert "丢掉了原格式" in calls[1][1]["content"]
    assert "原文必须保留" in calls[0][0]["content"]


def test_optimize_with_guard_rejects_second_broken_or_reasoning_dump():
    broken = "画面：雨夜\n镜头：中景\nMia opens the door.\n"
    with pytest.raises(coach.PromptCoachError) as excinfo:
        coach.optimize_with_guard(ORIGINAL, lambda messages: broken)
    assert excinfo.value.code == "format_broken"
    assert "原文格式必须保留" in str(excinfo.value)

    dump = (
        "需要判断用户当前提示词是六段格式，需要输出 JSON。系统规则要求只输出 JSON，"
        "我们应保留原有标题，因此我先分析再给出结果。"
    )
    with pytest.raises(coach.PromptCoachError) as excinfo:
        coach.optimize_with_guard(ORIGINAL, lambda messages: dump)
    assert excinfo.value.code == "reasoning_dump"
    assert "分析过程" in str(excinfo.value)

    with pytest.raises(coach.PromptCoachError) as excinfo:
        coach.optimize_with_guard("", lambda messages: ORIGINAL)
    assert excinfo.value.code == "empty_prompt"


def test_build_format_rules_and_messages_are_format_locked():
    rules = coach.build_format_rules(ORIGINAL, kind="video", duration=8)
    assert "subject_definitions:" in rules
    assert "[Shot 1]" in rules
    assert "0.00-2.00" in rules
    assert "图1=" in rules
    assert "JSON" in rules
    image_rules = coach.build_format_rules("画面：静物\n光线：暖光", kind="image")
    assert "静帧" in image_rules
    assert "画面" in image_rules
    messages = coach.build_expansion_messages(
        ORIGINAL, hint="更压抑", script="Mia's story", kind="video", duration=8
    )
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    assert "更压抑" in messages[1]["content"]
    assert "Mia's story" in messages[1]["content"]
    assert "当前提示词" in messages[1]["content"]


def test_cli_anchors_check_and_rules(tmp_path, capsys):
    original = tmp_path / "original.txt"
    original.write_text(ORIGINAL, encoding="utf-8")
    good = tmp_path / "good.txt"
    good.write_text(ORIGINAL.replace("Mia opens the door.", "Mia pushes the door."), encoding="utf-8")
    bad = tmp_path / "bad.txt"
    bad.write_text("画面：雨夜\n镜头：中景\nMia opens the door.\n", encoding="utf-8")

    assert coach.main(["anchors", str(original), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "subject_definitions:" in payload["anchors"]

    assert coach.main(["check", "--original", str(original), "--candidate", str(good), "--json"]) == 0
    check = json.loads(capsys.readouterr().out)
    assert check["ok"] is True

    assert coach.main(["check", "--original", str(original), "--candidate", str(bad), "--json"]) == 1
    check = json.loads(capsys.readouterr().out)
    assert check["ok"] is False
    assert check["needs_retry"] is True
    assert "[Shot 1]" in check["missing"]

    assert coach.main(["rules", "--original", str(original), "--duration", "6"]) == 0
    rules = capsys.readouterr().out
    assert "6 秒" in rules
    assert "格式铁律" in rules
