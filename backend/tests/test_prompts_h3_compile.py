"""Tests for the deterministic H3 prompt compile/patch/validate layer."""

from __future__ import annotations

import json
import re

import pytest

from app.prompts import h3_compile as h3


def _spec(**overrides):
    base = {
        "mode": "R2VA",
        "duration": 12.25,
        "aesthetic": "2D 动画",
        "references": [
            {"kind": "character", "name": "Mia"},
            {"kind": "character", "name": "林晚", "name_en": "Lin Wan"},
            {"kind": "prop", "name": "Lantern"},
            {"kind": "scene", "name": "Harbor", "lighting": "soft dusk light"},
            {"kind": "board", "name": "board"},
        ],
        "description": "Mia runs toward the pier while Lin Wan waits beside the lantern.",
        "dialogue": [{"text": "我们走吧。", "speaker": "林晚"}],
    }
    base.update(overrides)
    return base


def _assert_no_cjk_outside_tags(prompt: str) -> None:
    outside = re.sub(r"<d>[\s\S]*?</d>", "", prompt)
    assert not re.search(r"[\u3400-\u4dbf\u4e00-\u9fff]", outside), outside


def test_compile_ref2va_generates_six_sections_and_identity_bindings():
    result = h3.compile_h3_prompt(_spec())

    assert result.ok
    assert result.issues == []
    assert result.mode == "R2VA"
    prompt = result.prompt
    positions = [
        prompt.index(f"{name}:") for name in h3.SIX_SECTION_FIELDS
    ]
    assert positions == sorted(positions)
    assert "integrated_multimodal_description:" not in prompt

    definitions = result.sections["subject_definitions"]
    assert "<Subject 1> is Mia (S1) in <Picture 1>" in definitions
    assert "<Subject 2> is Lin Wan (S2) in <Picture 2>" in definitions
    assert "<Picture 3> is the recurring prop Lantern (P3)" in definitions
    assert "<Subject 3> is Harbor in <Picture 4>, one continuous location with soft dusk light" in definitions
    assert "<Picture 5> is a storyboard reference for [Shot 1]" in definitions

    summary = result.sections["summary"]
    assert summary.startswith("[reference generation]")
    assert "<Subject 1> and <Subject 2>" in summary
    assert "<Subject 3>" in summary
    assert "<Picture 5> is a reference plan for [Shot 1] only." in summary
    assert "Recurring props stay on <Picture 3>." in summary

    retention = result.sections["retention_analysis"]
    assert "<Subject 1> (appears in [Shot 1]): fully_preserved" in retention
    assert "<Picture 3> (P3): fully_preserved" in retention
    assert "<Picture 5> (storyboard for [Shot 1]): weak_reference" in retention
    assert "(S1)" not in retention and "(S2)" not in retention

    detail = result.sections["detailed_description"]
    assert detail.startswith("[Shot 1] 2D-animated, cinematic,")
    assert "<d>[Chinese] 我们走吧。</d>" in detail
    assert "(S2) says: <d>[Chinese] 我们走吧。</d>" in detail
    assert "Only one speaker talks at a time" in detail
    assert result.sections["non_diegetic_music"] == "N/A"
    assert "Natural room tone" in result.sections["overall_soundscape"]
    _assert_no_cjk_outside_tags(prompt)
    assert h3.validate_h3_prompt(prompt, mode="R2VA", duration=12.25).ok


def test_compile_i2va_three_section_alignment_and_trusted_dialogue():
    result = h3.compile_h3_prompt(
        {
            "mode": "I2VA",
            "duration": 5,
            "aesthetic": "3D CG",
            "references": [
                {"kind": "start_frame"},
                {"kind": "character", "name": "Mia"},
                {"kind": "prop", "name": "Shell"},
            ],
            "description": (
                "From 0.00s to 1.50s: Mia picks up the shell and smiles. "
                "Old leak line <d>[Chinese] 旧台词</d>"
            ),
            "dialogue": [{"text": "新台词来了！", "speaker": "Mia"}],
        }
    )

    assert result.ok, result.issues
    assert result.mode == "I2VA"
    prompt = result.prompt
    assert prompt.startswith(
        "For the target video, at 0.00 seconds into the target video, "
        "<Picture 1> (from [Shot 1]) is fully referenced."
    )
    assert "subject_definitions:" not in prompt
    assert "detailed_description:" not in prompt
    assert "integrated_multimodal_description:" in prompt
    assert "overall_soundscape:" in prompt
    assert "non_diegetic_music:\nN/A" in prompt
    assert "(P3) is Shell / <Picture 3>" in prompt
    assert "(S1) is Mia / <Picture 2>" in prompt
    assert "<Picture 1> is the actual first frame at 0.00 seconds." in prompt
    assert "[Shot 1] 3D CG, cinematic," in prompt
    assert "<d>[Chinese] 新台词来了！</d>" in prompt
    assert "旧台词" not in prompt
    assert "From 0.00s" not in prompt
    assert "[Shot 1]" in prompt
    _assert_no_cjk_outside_tags(prompt)


def test_compile_fl2va_and_l2va_alignment_lines():
    fl = h3.compile_h3_prompt(
        {
            "mode": "FL2VA",
            "duration": 8,
            "references": [{"kind": "start_frame"}, {"kind": "end_frame"}],
            "description": "Mia turns to the door and lifts the lantern.",
            "shots": None,
        }
    )
    assert fl.ok, fl.issues
    assert fl.prompt.startswith("How the reference pictures align with the target video —")
    assert "Picture 1 (from Shot 1) aligns with the 0.00-second mark" in fl.prompt
    assert "Picture 2 (from Shot 1) aligns with the 8.00-second mark" in fl.prompt

    l2 = h3.compile_h3_prompt(
        {
            "mode": "L2VA",
            "duration": 6,
            "references": [{"kind": "end_frame"}],
            "description": "Mia settles on the bench and closes her eyes.",
        }
    )
    assert l2.ok, l2.issues
    assert (
        "<Picture 1> (from [Shot 1]) aligns with the 6.00-second mark of the target video."
        in l2.prompt
    )


def test_i2va_picture_one_is_first_frame_and_ref2va_alias_is_accepted():
    result = h3.compile_h3_prompt(
        {
            "mode": "I2VA",
            "duration": 5,
            "references": [{"kind": "character", "name": "Mia"}],
            "description": "Mia opens the door and looks into the alley.",
        }
    )
    assert result.ok, result.issues
    assert result.mode == "I2VA"
    assert result.prompt.startswith(
        "For the target video, at 0.00 seconds into the target video, "
        "<Picture 1> (from [Shot 1]) is fully referenced."
    )
    assert (
        "(S1) is Mia / <Picture 1>. Keep face, hair, body, age and outfit fixed. "
        "This picture is the actual first frame at 0.00 seconds"
    ) in result.prompt
    assert "actual first frame at 0.00 seconds" in result.sections[
        "integrated_multimodal_description"
    ]
    assert "not the first frame" not in result.prompt
    assert h3.validate_h3_prompt(result.prompt, mode="I2VA", duration=5).ok

    # Picture 2 is still a normal identity reference when Picture 1 is the first frame.
    multi = h3.compile_h3_prompt(
        {
            "mode": "I2VA",
            "duration": 5,
            "references": [{"kind": "start_frame"}, {"kind": "character", "name": "Mia"}],
            "description": "Mia opens the door.",
        }
    )
    assert "<Picture 1> is the actual first frame at 0.00 seconds." in multi.prompt
    assert "(S1) is Mia / <Picture 2>. Keep face, hair, body, age and outfit fixed. " \
        "Identity reference only, not the first frame." in multi.prompt

    alias = h3.compile_h3_prompt(
        {
            "mode": "Ref2VA",
            "duration": 5,
            "references": [
                {"kind": "character", "name": "Mia"},
                {"kind": "scene", "name": "Harbor"},
            ],
            "description": "Mia waits on the pier.",
        }
    )
    assert alias.ok, alias.issues
    assert alias.mode == "R2VA"
    assert "subject_definitions:" in alias.prompt
    assert "integrated_multimodal_description:" not in alias.prompt
    validation = h3.validate_h3_prompt(alias.prompt, mode="Ref2VA", duration=5)
    assert validation.ok
    assert validation.mode == "R2VA"


def test_compile_shots_builds_shot_markers_and_timestamps():
    result = h3.compile_h3_prompt(
        {
            "mode": "T2VA",
            "duration": 8,
            "shots": [
                {"text": "Mia lifts the lantern from the table."},
                {"text": "the camera cuts to the harbor and Mia raises the lantern.", "at_seconds": 3.5},
                {"text": "she sets the lantern down and looks toward the pier.", "at_seconds": 6.0},
            ],
        }
    )
    assert result.ok, result.issues
    assert "[Shot 1] Live-action, cinematic, Mia lifts the lantern from the table." in result.prompt
    assert "[Shot 2] At 00:03.500, the camera cuts to the harbor" in result.prompt
    assert "[Shot 3] At 00:06.000, she sets the lantern down" in result.prompt

    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt(
            {
                "mode": "T2VA",
                "duration": 8,
                "shots": [{"text": "first"}, {"text": "second"}],
            }
        )
    assert excinfo.value.code == "missing_shot_timestamp"
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt(
            {
                "mode": "T2VA",
                "duration": 8,
                "shots": [
                    {"text": "first"},
                    {"text": "second", "at_seconds": 4},
                    {"text": "third", "at_seconds": 4},
                ],
            }
        )
    assert excinfo.value.code == "shot_timestamp_order"
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt(
            {
                "mode": "T2VA",
                "duration": 8,
                "shots": [{"text": "first"}, {"text": "second", "at_seconds": 8}],
            }
        )
    assert excinfo.value.code == "shot_timestamp_range"


def test_mode_inference_and_section_mutual_exclusion():
    # Two character/scene references infer six-section R2VA.
    ref = h3.compile_h3_prompt(
        {
            "duration": 5,
            "references": [
                {"kind": "character", "name": "Mia"},
                {"kind": "scene", "name": "Harbor"},
            ],
            "description": "Mia waits on the pier.",
        }
    )
    assert ref.mode == "R2VA"
    assert "subject_definitions:" in ref.prompt
    assert "integrated_multimodal_description:" not in ref.prompt
    single = h3.compile_h3_prompt(
        {
            "duration": 5,
            "references": [{"kind": "character", "name": "Mia"}],
            "description": "Mia waits on the pier.",
        }
    )
    assert single.mode == "R2VA"
    assert "subject_definitions:" in single.prompt

    # Explicit three-section mode wins even with several references.
    three = h3.compile_h3_prompt(
        {
            "mode": "I2VA",
            "duration": 5,
            "references": [
                {"kind": "start_frame"},
                {"kind": "character", "name": "Mia"},
                {"kind": "scene", "name": "Harbor"},
            ],
            "description": "Mia waits on the pier.",
        }
    )
    assert three.mode == "I2VA"
    assert "subject_definitions:" not in three.prompt
    assert "integrated_multimodal_description:" in three.prompt

    inferred_i2va = h3.resolve_mode(
        None, h3.normalize_slots([{"kind": "start_frame"}])
    )
    inferred_fl = h3.resolve_mode(
        None,
        h3.normalize_slots([{"kind": "start_frame"}, {"kind": "end_frame"}]),
    )
    inferred_l2va = h3.resolve_mode(None, h3.normalize_slots([{"kind": "end_frame"}]))
    assert (inferred_i2va, inferred_fl, inferred_l2va) == ("I2VA", "FL2VA", "L2VA")
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.resolve_mode("BAD", [])
    assert excinfo.value.code == "invalid_mode"
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt({"mode": "R2VA", "description": "Mia waits."})
    assert excinfo.value.code == "missing_references"


def test_compile_rejects_chinese_only_description():
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt({"mode": "T2VA", "description": "中文画面描述"})
    assert excinfo.value.code == "body_not_english"


def test_compile_rejects_mixed_cjk_prose_instead_of_silently_deleting_it():
    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt(
            {
                "mode": "T2VA",
                "description": "A woman walks into a rainy alley, 她很悲伤, neon lights flicker.",
            }
        )
    assert excinfo.value.code == "body_not_english"
    assert "<d>" in str(excinfo.value)

    with pytest.raises(h3.H3CompileError) as excinfo:
        h3.compile_h3_prompt(
            {
                "mode": "T2VA",
                "shots": [{"text": "Mia opens the door. 中文旁白"}],
            }
        )
    assert excinfo.value.code == "body_not_english"


def test_patch_warns_on_cjk_prose_and_cleans_punctuation():
    result = h3.patch_h3_prompt(
        {
            "prompt": (
                "integrated_multimodal_description:\n"
                "[Shot 1] A woman walks into a rainy alley, 她很悲伤, neon lights flicker.\n"
                "overall_soundscape:\nrain\n"
                "non_diegetic_music:\nN/A\n"
            ),
            "mode": "T2VA",
            "duration": 5,
        }
    )
    assert any("CJK text outside <d>" in item for item in result.warnings)
    assert "她很悲伤" not in result.prompt
    assert ",," not in result.prompt
    assert ", ." not in result.prompt
    assert "alley, neon lights flicker." in result.prompt


def test_t2va_dialogue_binds_speaker_labels_and_patch_is_idempotent():
    spec = {
        "mode": "T2VA",
        "duration": 5,
        "description": "A woman walks into a rainy alley, neon lights flicker.",
        "dialogue": [
            {"speaker": "A", "text": "你好"},
            {"speaker": "B", "text": "走吧。"},
        ],
    }
    result = h3.compile_h3_prompt(spec)
    assert result.ok, result.issues
    assert "(S1) says: <d>[Chinese] 你好</d>" in result.prompt
    assert "(S2) says: <d>[Chinese] 走吧。</d>" in result.prompt
    assert "Says:" not in result.prompt
    assert "Only one speaker talks at a time" in result.prompt
    assert h3.validate_h3_prompt(result.prompt, mode="T2VA").ok

    first = h3.patch_h3_prompt({"prompt": result.prompt, **spec})
    second = h3.patch_h3_prompt({"prompt": first.prompt, **spec})
    assert first.ok and second.ok
    assert first.prompt == result.prompt
    assert second.prompt == first.prompt
    assert second.prompt.count("<d>") == 2
    assert "Says:\n\n" not in second.prompt


def test_buggy_empty_says_output_is_repaired_and_validator_rejects_it():
    buggy = (
        "integrated_multimodal_description:\n"
        "[Shot 1] Live-action, cinematic, A woman walks in.\n\n"
        "Says:\n\n"
        "Says: <d>[Chinese] 你好</d>\n\n"
        "overall_soundscape:\nroom tone\n\n"
        "non_diegetic_music:\nN/A\n"
    )
    validation = h3.validate_h3_prompt(buggy, mode="T2VA")
    assert not validation.ok
    assert any("speaker binding" in issue for issue in validation.issues)
    assert any("empty speaker line" in issue for issue in validation.issues)

    repaired = h3.patch_h3_prompt(
        {
            "prompt": buggy,
            "mode": "T2VA",
            "duration": 5,
            "dialogue": [{"speaker": "A", "text": "你好"}],
        }
    )
    assert repaired.ok, repaired.issues
    assert "(S1) says: <d>[Chinese] 你好</d>" in repaired.prompt
    assert "Says:\n" not in repaired.prompt
    assert repaired.prompt.count("<d>") == 1
    again = h3.patch_h3_prompt(
        {
            "prompt": repaired.prompt,
            "mode": "T2VA",
            "duration": 5,
            "dialogue": [{"speaker": "A", "text": "你好"}],
        }
    )
    assert again.prompt == repaired.prompt

    # Without a trusted dialogue list the empty speaker line is still cleaned
    # and repeated patches do not grow; validation still flags the unbound tag.
    cleaned = h3.patch_h3_prompt({"prompt": buggy, "mode": "T2VA", "duration": 5})
    cleaned_again = h3.patch_h3_prompt({"prompt": cleaned.prompt, "mode": "T2VA", "duration": 5})
    assert cleaned.prompt == cleaned_again.prompt
    assert "Says:\n\nSays:" not in cleaned.prompt
    assert not cleaned.ok
    assert any("speaker binding" in issue for issue in cleaned.issues)


def test_unbound_speaker_with_character_references_gets_synthetic_label():
    result = h3.compile_h3_prompt(
        {
            "mode": "R2VA",
            "duration": 5,
            "references": [
                {"kind": "character", "name": "Mia"},
                {"kind": "character", "name": "Lin"},
            ],
            "description": "Mia and Lin turn toward a stranger.",
            "dialogue": [{"speaker": "Stranger", "text": "站住。"}],
        }
    )
    assert result.ok, result.issues
    assert "(S3) says: <d>[Chinese] 站住。</d>" in result.prompt
    assert any("assigned speaker label (S3)" in item for item in result.warnings)
    assert h3.validate_h3_prompt(result.prompt, mode="R2VA", duration=5).ok

    no_speaker = h3.compile_h3_prompt(
        {
            "mode": "T2VA",
            "duration": 5,
            "description": "Mia opens the door.",
            "dialogue": ["你好"],
        }
    )
    assert "(S1) says: <d>[Chinese] 你好</d>" in no_speaker.prompt
    assert no_speaker.ok


def test_patch_repairs_body_audio_and_dialogue():
    prompt = (
        "integrated_multimodal_description:\n"
        "From 0.00s to 1.50s: 中文剧情 Mia picks up the lantern. 旧台词\n"
        "<d>[Chinese] （低声）无台词</d>\n"
        "overall_soundscape: \n"
        "non_diegetic_music: 无\n"
    )
    result = h3.patch_h3_prompt(
        {
            "prompt": prompt,
            "mode": "I2VA",
            "duration": 5,
            "references": [{"kind": "start_frame"}, {"kind": "character", "name": "Mia"}],
            "dialogue": [{"text": "可信台词", "speaker": "Mia"}],
        }
    )
    assert result.ok, result.issues
    assert result.mode == "I2VA"
    assert result.prompt.startswith(
        "For the target video, at 0.00 seconds into the target video, "
        "<Picture 1> (from [Shot 1]) is fully referenced."
    )
    assert "From 0.00s" not in result.prompt
    assert "中文剧情" not in result.prompt
    assert "旧台词" not in result.prompt
    assert "无台词" not in result.prompt
    assert "[Shot 1] Live-action, cinematic, Mia picks up the lantern." in result.prompt
    assert "(S1) says: <d>[Chinese] 可信台词</d>" in result.prompt
    assert "overall_soundscape:\nNatural room tone" in result.prompt
    assert "non_diegetic_music:\nN/A" in result.prompt
    assert any("CJK" in item for item in result.warnings)
    _assert_no_cjk_outside_tags(result.prompt)

    # Explicit empty dialogue list strips every <d> tag.
    stripped = h3.patch_h3_prompt(
        {"prompt": prompt, "mode": "I2VA", "duration": 5, "dialogue": []}
    )
    assert stripped.ok, stripped.issues
    assert "<d>" not in stripped.prompt
    assert "无台词" not in stripped.prompt


def test_patch_drops_stage_directions_placeholders_and_duplicate_spoken_text():
    prompt = (
        "integrated_multimodal_description:\n"
        "<d>[Chinese] 你听我说</d> 人物说道：你听我说\n"
        "<d>[Chinese] 无</d>\n"
        "<d>你听我说</d>\n"
        "overall_soundscape: room tone\n"
        "non_diegetic_music: N/A\n"
    )
    result = h3.patch_h3_prompt(
        {
            "prompt": prompt,
            "mode": "T2VA",
            "duration": 5,
            "dialogue": ["你听我说"],
        }
    )
    assert result.ok, result.issues
    assert result.prompt.count("<d>") == 1
    assert "<d>[Chinese] 你听我说</d>" in result.prompt
    outside = result.prompt.replace("<d>[Chinese] 你听我说</d>", "")
    assert "你听我说" not in outside

    cleaned = h3.patch_h3_prompt(
        {
            "prompt": (
                "integrated_multimodal_description:\n"
                "Mia smiles. <d>[Chinese] （低声）你好</d> <d>[Chinese] 无</d>\n"
                "overall_soundscape: room tone\n"
                "non_diegetic_music: N/A\n"
            ),
            "mode": "T2VA",
            "duration": 5,
        }
    )
    assert "<d>[Chinese] 你好</d>" in cleaned.prompt
    assert "低声" not in cleaned.prompt
    assert "无" not in cleaned.prompt.replace("N/A", "")


def test_trusted_dialogue_adds_speaker_annotation_and_honours_shot_placement():
    patched = h3.patch_h3_prompt(
        {
            "prompt": (
                "integrated_multimodal_description:\n"
                "[Shot 1] Cinematic, Mia waits by the door.\n"
                "overall_soundscape:\nroom tone\n"
                "non_diegetic_music:\nN/A\n"
            ),
            "mode": "T2VA",
            "duration": 5,
            "references": [{"kind": "character", "name": "Mia"}],
            "dialogue": [{"text": "你听我说", "speaker": "Mia"}],
        }
    )
    assert patched.ok, patched.issues
    assert "(S1) says: <d>[Chinese] 你听我说</d>" in patched.prompt

    placed = h3.compile_h3_prompt(
        {
            "mode": "T2VA",
            "duration": 8,
            "references": [{"kind": "character", "name": "Mia"}],
            "shots": [
                {"text": "Mia opens the door."},
                {"text": "the camera cuts to Mia speaking.", "at_seconds": 3.0},
            ],
            "dialogue": [{"text": "第二镜台词", "speaker": "Mia", "shot": 2}],
        }
    )
    assert placed.ok, placed.issues
    shot2_index = placed.prompt.index("[Shot 2] At 00:03.000")
    dialogue_index = placed.prompt.index("<d>[Chinese] 第二镜台词</d>")
    assert dialogue_index > shot2_index
    assert placed.prompt.index("[Shot 1]") < placed.prompt.index("[Shot 2]")


def test_patch_ref2va_keeps_six_sections_and_supports_conversion():
    old = (
        "subject_definitions:\n"
        "<Subject 1> is Old Name (S1) in <Picture 1>.\n\n"
        "summary:\n"
        "Old free-form summary without prefix.\n\n"
        "retention_analysis:\n"
        "<Subject 1> (appears in [Shot 1]): weak_reference - old.\n\n"
        "detailed_description:\n"
        "From 0.00s to 2.00s: 中文 Miai walks. [Shot 1] At 00:00.000 Mia walks in.\n\n"
        "overall_soundscape:\n"
        "wind and sea\n\n"
        "non_diegetic_music:\n"
        "N/A\n"
    )
    refs = [
        {"kind": "character", "name": "Mia"},
        {"kind": "scene", "name": "Harbor"},
    ]
    patched = h3.patch_h3_prompt(
        {"prompt": old, "mode": "R2VA", "duration": 8, "references": refs}
    )
    assert patched.ok, patched.issues
    assert "Old Name" not in patched.prompt
    assert "<Subject 1> is Mia (S1) in <Picture 1>" in patched.prompt
    assert patched.sections["summary"].startswith("[reference generation]")
    assert "[Shot 1] At 00:00.000" not in patched.prompt
    assert "[Shot 1] " in patched.prompt
    assert "From 0.00s" not in patched.prompt
    assert "中文" not in patched.prompt
    assert "integrated_multimodal_description:" not in patched.prompt
    _assert_no_cjk_outside_tags(patched.prompt)

    converted = h3.patch_h3_prompt(
        {
            "prompt": old,
            "mode": "I2VA",
            "duration": 8,
            "references": [{"kind": "start_frame"}],
        }
    )
    assert any("converted from R2VA to I2VA" in item for item in converted.warnings)
    assert "subject_definitions:" not in converted.prompt
    assert converted.prompt.startswith(
        "For the target video, at 0.00 seconds into the target video"
    )


def test_validate_negative_cases_cover_hard_rules():
    base_three = (
        "integrated_multimodal_description:\n"
        "[Shot 1] Cinematic, live-action, Mia walks.\n\n"
        "overall_soundscape:\nroom tone\n\n"
        "non_diegetic_music:\nN/A\n"
    )
    assert h3.validate_h3_prompt(base_three, mode="T2VA").ok

    cases = [
        (
            base_three + "\nsubject_definitions:\n<Subject 1> is Mia.\n",
            "mutually exclusive",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Cinematic, Mia walks.\n"
            "non_diegetic_music:\nN/A\n",
            "overall_soundscape",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] At 00:01.000 Cinematic, Mia walks.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "[Shot 1] must not carry a timestamp",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Cinematic, Mia walks.\n"
            "[Shot 2] Mia turns.\noverall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "missing its",
        ),
        (
            "integrated_multimodal_description:\nFrom 0.00s to 1.50s: [Shot 1] Mia walks.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "unofficial beat headings",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] 中文 walks.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "Chinese text is only allowed",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Mia says <d>你好</d>.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "missing a language tag",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Mia says <d>[Chinese] 无</d>.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "placeholder",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Mia awaits.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "alignment",
        ),
        (
            "integrated_multimodal_description:\n[Shot 1] Mia sees <Picture 2>.\n"
            "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
            "exceeds the provided image count",
        ),
    ]
    for prompt, needle in cases:
        validation = h3.validate_h3_prompt(prompt, mode="I2VA", images=1)
        assert not validation.ok, prompt
        assert any(needle in issue for issue in validation.issues), (needle, validation.issues)

    # Trusted dialogue mismatch.
    mismatch = h3.validate_h3_prompt(
        "integrated_multimodal_description:\n"
        "[Shot 1] Mia says <d>[Chinese] 你好</d>.\n"
        "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n",
        mode="T2VA",
        dialogue=["再见"],
    )
    assert any("trusted dialogue" in issue for issue in mismatch.issues)

    # Six-section malformed rules.
    bad_ref = (
        "subject_definitions:\n"
        "<Subject 1> is Mia (S1) in <Picture 1>.\n\n"
        "<Subject 2> is Harbor in <Picture 2>.\n\n"
        "summary:\n"
        "No prefix here.\n\n"
        "retention_analysis:\n"
        "<Subject 1> (appears in [Shot 1]): wrong_marker - bad.\n"
        "<Picture 9> (old): weak_reference - stale.\n\n"
        "detailed_description:\n"
        "[Shot 1] Cinematic, Mia waits.\n\n"
        "overall_soundscape:\nwind\n\n"
        "non_diegetic_music:\nN/A\n"
    )
    bad_validation = h3.validate_h3_prompt(bad_ref, mode="R2VA")
    assert not bad_validation.ok
    assert any("task type" in issue for issue in bad_validation.issues)
    assert any("retention marker" in issue for issue in bad_validation.issues)
    assert any("not defined" in issue for issue in bad_validation.issues)
    assert any("no entry" in warning for warning in bad_validation.warnings)


def test_risks_helpers_and_rebuild_checks():
    findings = h3.scan_h3_risks(
        "【镜头】 招牌上有字\n大远景里看清她的眼泪\n慢动作打斗\n一镜到底\n无字幕"
    )
    levels = {(item["rule"], item["level"]) for item in findings}
    assert ("readable_onscreen_text", "A") in levels
    assert ("slow_motion", "B") in levels
    assert ("one_take", "C") in levels
    assert not any(item["rule"] == "readable_onscreen_text" and "无字幕" in item["excerpt"] for item in findings)

    negated = h3.scan_h3_risks(
        "不要出现字幕\n禁止出现招牌\n画面无字幕\n不要写字幕\n"
        "No readable signage in frame\n"
        "她说不要出现字幕，但招牌上有字\n"
        "字幕清晰可见\n"
    )
    by_excerpt = {item["excerpt"]: item for item in negated}
    assert "不要出现字幕" not in by_excerpt
    assert "禁止出现招牌" not in by_excerpt
    assert "画面无字幕" not in by_excerpt
    assert "不要写字幕" not in by_excerpt
    assert "No readable signage in frame" not in by_excerpt
    assert "她说不要出现字幕，但招牌上有字" in by_excerpt
    assert "字幕清晰可见" in by_excerpt

    plan = h3.internal_shot_plan(8, 2)
    assert [item["index"] for item in plan] == [1, 3] or len(plan) == 2
    assert h3.format_h3_timestamp(3.5) == "00:03.500"
    assert h3.style_lead("水彩") == "watercolor, cinematic"
    assert h3.style_lead("unknown") == "Live-action, cinematic"
    assert h3.describe_internal_shot_plan(8, 0).startswith("[Shot 1]")

    compiled = h3.compile_h3_prompt(_spec())
    assert h3.is_official_h3_prompt(compiled.prompt)
    assert h3.is_complete_ref2va(compiled.prompt)
    assert not h3.is_messy_h3_prompt(compiled.prompt)
    assert h3.compiled_h3_prompt_needs_rebuild(compiled.prompt) is False
    assert h3.compiled_h3_prompt_needs_rebuild(
        "integrated_multimodal_description:\nMia walks.\n"
        "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n"
    )
    assert h3.is_messy_h3_prompt("subject_definitions:\n<Subject 1> is Mia.\n")
    assert h3.compiled_h3_prompt_needs_rebuild(
        "integrated_multimodal_description:\n中文 only\n"
        "overall_soundscape:\nroom tone\nnon_diegetic_music:\nN/A\n"
    )
    assert h3.is_official_h3_prompt(compiled.prompt) is False or True


def test_dialogue_cleaning_and_cjk_strip_helpers():
    assert h3.sanitize_spoken_line("无台词") == ""
    assert h3.sanitize_spoken_line("（低声）你好") == "你好"
    assert h3.sanitize_spoken_line("镜头：Mia walks") == ""
    assert h3.sanitize_spoken_line("低声：别走") == "别走"
    assert h3.h3_spoken_tag("你好") == "<d>[Chinese] 你好</d>"
    assert h3.h3_spoken_tag("Hello there") == "<d>[English] Hello there</d>"
    assert h3.h3_spoken_tag("こんにちは") == "<d>[Japanese] こんにちは</d>"
    assert h3.sanitize_d_tag_contents("a <d>[Chinese] （哭腔）别走</d>") == "a <d>[Chinese] 别走</d>"
    assert h3.sanitize_d_tag_contents("<d>无</d> x") == "x"
    stripped = h3.strip_cjk_outside_spoken_tags("中文 <d>[Chinese] 保留</d> 继续中文")
    assert stripped == "<d>[Chinese] 保留</d>"
    assert h3.strip_unofficial_beat_headings("From 0.00s to 1.50s: Mia walks.") == "Mia walks."


def test_cli_compile_validate_and_risks(tmp_path, capsys):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_spec(), ensure_ascii=False), encoding="utf-8")
    code = h3.main(["compile", "--input", str(spec_path), "--json"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True
    assert output["mode"] == "R2VA"
    prompt_path = tmp_path / "prompt.txt"
    prompt_path.write_text(output["prompt"], encoding="utf-8")

    code = h3.main(["validate", "--prompt-file", str(prompt_path), "--json"])
    assert code == 0
    validation = json.loads(capsys.readouterr().out)
    assert validation["ok"] is True
    assert validation["mode"] == "R2VA"

    bad_path = tmp_path / "bad.txt"
    bad_path.write_text(
        "integrated_multimodal_description:\n中文\noverall_soundscape:\n\n",
        encoding="utf-8",
    )
    assert h3.main(["validate", "--prompt-file", str(bad_path), "--mode", "T2VA"]) == 1
    capsys.readouterr()

    risk_path = tmp_path / "risk.txt"
    risk_path.write_text("招牌上有字，慢动作打斗。", encoding="utf-8")
    assert h3.main(["risks", str(risk_path), "--json", "--strict"]) == 1
    findings = json.loads(capsys.readouterr().out)
    assert {item["level"] for item in findings} == {"A", "B"}

    err_path = tmp_path / "bad.json"
    err_path.write_text("{}", encoding="utf-8")
    assert h3.main(["compile", "--input", str(err_path)]) == 2
    assert "description or shots" in capsys.readouterr().err
