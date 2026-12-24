"""Configuration-level diagnosis tests (app.qa.config_diagnosis + APIs)."""

from __future__ import annotations

import json

import pytest
from test_generation_support import env  # noqa: F401 (fixture)

from app.qa.cli import build_parser
from app.qa.config_diagnosis import (
    DEFAULT_STOP_AFTER_FAILURES,
    DEFAULT_TRIGGER_TOKEN,
    diagnose_attempts,
    diagnose_config,
    is_legal_frame_count,
    load_preset,
    normalize_lora_entries,
    parse_preset_text,
    snap_frame_count,
)
from app.qa.models import CheckResult, ExpectedSpec, QAStatus, Thresholds
from app.qa.pipeline import QARun
from app.qa.report import build_report_dict, render_html_report, render_text_summary

BASE_URL = "/api/v1"


def _check(cid, status="fail", *, layer="L1", hard_fail=True, message="", details=None, actual=None, expected=None):
    return {
        "id": cid,
        "layer": layer,
        "status": status,
        "hard_fail": hard_fail if status == "fail" else False,
        "message": message or cid,
        "details": details or {},
        "actual": actual,
        "expected": expected,
    }


def _qa(*checks, measurements=None, thresholds=None):
    return {
        "status": "fail",
        "checks": list(checks),
        "measurements": measurements or {},
        "thresholds": thresholds or {},
    }


def _codes(result):
    return [item["code"] for item in result["config_suspicion"]]


def _item(result, code):
    return next(item for item in result["config_suspicion"] if item["code"] == code)


GOOD_DATA_URI = "data:image/png;base64," + ("A" * 4000)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_frame_rule_and_snap_helpers():
    for legal in (22, 39, 56, 73, 192, 294, 124):
        assert is_legal_frame_count(legal), legal
    for illegal in (0, 1, 48, 168, 216, 240, 288):
        assert not is_legal_frame_count(illegal), illegal
    assert snap_frame_count(288) == 294
    assert snap_frame_count(240) == 243
    assert snap_frame_count(294) == 294


def test_preset_parser_and_lora_normalisation():
    preset = parse_preset_text(
        "# comment\n"
        "checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "lora=3dsrx_3d_animation_style_h3.safetensors:1\n"
        "knots=1.0,0.8,0.5,0.2,0.0\n"
        "sampler=euler\n"
        "shift=12/3\n"
        "spark=on\n",
        name="m0.txt",
    )
    assert preset["checkpoint"] == "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
    assert preset["lora"] == [{"name": "3dsrx_3d_animation_style_h3.safetensors", "weight": 1.0, "mode": None}]
    assert preset["steps"] == 4  # knots points - 1
    assert preset["sampler"] == "euler" and preset["shift"] == "12/3" and preset["spark"] is True
    # Windows absolute LoRA paths keep their drive colon.
    entries = normalize_lora_entries(r"D:\TelaStudio\models\3dsrx.safetensors:0.75:fold")
    assert entries == [{"name": r"D:\TelaStudio\models\3dsrx.safetensors", "weight": 0.75, "mode": "fold"}]
    assert normalize_lora_entries("none") == []
    assert normalize_lora_entries(None) is None
    loaded = load_preset({"checkpoint": "x.safetensors", "lora": "a.safetensors:1", "steps": 8})
    assert loaded["steps"] == 8 and loaded["lora"][0]["weight"] == 1.0


# ---------------------------------------------------------------------------
# a) LoRA
# ---------------------------------------------------------------------------


def test_lora_not_loaded_trigger_weight_and_family_mismatch():
    qa = _qa(_check("lora_like_failure"))
    sidecar = {
        "engine": {"id": "tela"},
        "checkpoint": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "lora": [],
        "attribution_source": {"lora": "request"},
    }
    preset = (
        "checkpoint=minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "lora=3dsrx_3d_animation_style_h3.safetensors:0.5\n"
        "steps=8\n"
    )
    result = diagnose_config(
        qa,
        sidecar=sidecar,
        preset=preset,
        request={"engine": "tela", "frames": 192, "fps": 24, "size": "1248x704"},
        prompt="integrated_multimodal_description: [Shot 1] a fox runs through snow, no trigger here.",
        config_context={"available_loras": ["pika_h3_flex_ref2va_v1_bf16.safetensors"]},
    )
    codes = _codes(result)
    assert "lora_not_loaded" in codes
    assert "lora_trigger_word_missing" in codes
    assert "lora_checkpoint_family_mismatch" in codes
    assert "lora_weight_not_recommended" in codes
    assert "lora_file_missing" in codes
    assert _item(result, "lora_trigger_word_missing")["evidence"]["trigger_word"] == DEFAULT_TRIGGER_TOKEN
    assert _item(result, "lora_trigger_word_missing")["area"] == "lora"
    assert _item(result, "lora_trigger_word_missing")["suggested_fix"]


def test_lora_sidecar_observed_missing_entry_and_trim_checkpoint():
    qa = _qa(_check("frame_count"))
    result = diagnose_config(
        qa,
        sidecar={
            "engine": {"id": "tela"},
            "checkpoint": "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
            "lora": [{"name": "pika_h3_flex_ref2va_v1_bf16.safetensors", "weight": 1.0}],
        },
        preset={"lora": "3dsrx_3d_animation_style_h3.safetensors:1", "steps": 8},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"},
        prompt="3dsrx, integrated_multimodal_description: [Shot 1] ok",
    )
    codes = _codes(result)
    assert "lora_not_loaded" in codes
    assert "checkpoint_trim_unsupported" in codes
    missing = _item(result, "lora_not_loaded")
    assert "3dsrx_3d_animation_style_h3.safetensors" in missing["evidence"]["missing"]
    # trigger present but too late to be leading -> position warning
    late = diagnose_config(
        _qa(_check("x")),
        preset={"lora": "3dsrx_3d_animation_style_h3.safetensors:1"},
        prompt=("integrated_multimodal_description: [Shot 1] " + "word " * 80 + "3dsrx"),
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1248x704"},
    )
    assert "lora_trigger_word_position" in _codes(late)


# ---------------------------------------------------------------------------
# b) sampling / acceleration
# ---------------------------------------------------------------------------


def test_preset_steps_mismatch_and_defaulted():
    qa = _qa(_check("loudness_lufs"))
    sidecar = {"engine": {"id": "tela"}, "sampling": {"steps": 6, "sampler": "euler"}}
    result = diagnose_config(
        qa,
        sidecar=sidecar,
        preset={"steps": 8, "sampler": "euler", "spark": True, "shift": "12/3", "cfg": 1.0},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"steps": 6}},
    )
    item = _item(result, "preset_steps_not_applied")
    assert item["severity"] == "error"
    assert item["evidence"]["preset_steps"] == 8 and item["evidence"]["actual_steps"] == 6
    # preset with no steps/knots while name implies 8-step -> defaulted to 6
    defaulted = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}, "sampling": {"steps": 6}},
        preset={"name": "m0-fasth3-8step-3dsrx.txt"},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"},
    )
    assert "preset_steps_defaulted" in _codes(defaulted)
    # request overriding preset steps is a separate warning
    override = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}, "sampling": {"steps": 6}},
        preset={"steps": 8},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"steps": 6}},
    )
    assert "request_overrides_preset_steps" in _codes(override)


def test_sampling_switches_cfg_and_scheduler_checks():
    qa = _qa(_check("quality"))
    result = diagnose_config(
        qa,
        sidecar={
            "engine": {"id": "tela"},
            "sampling": {"steps": 8, "sampler": "euler", "spark": False, "spectral": True, "cfg": 1.0},
            "option_corrections": [{"option": "spectral", "action": "drop", "rule": "spectral.sampler_not_allowed"}],
        },
        preset={"steps": 8, "sampler": "euler", "spark": True, "spectral": True, "scheduler": "beta", "cfg": 1.0, "shift": "12/3"},
        request={
            "engine": "tela",
            "frames": 294,
            "fps": 24,
            "size": "1376x768",
            "sampling": {
                "prompt_neg": "blurry",
                "guidance": 2.0,
                "sampler": "euler",
                "shift": "12/3",
                "cfg": 1.0,
                "spark": False,
            },
        },
    )
    codes = _codes(result)
    for expected_code in (
        "spark_mismatch",
        "scheduler_not_supported",
        "cfg_le_one_negative_prompt_ineffective",
        "cfg_le_one_guidance_dropped",
        "spectral_config_incompatible",
        "engine_option_corrections",
    ):
        assert expected_code in codes, codes
    # sampler/shift/cfg mismatches when actual differs
    mismatch = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}, "sampling": {"steps": 8, "sampler": "lcm", "shift": "3/1", "cfg": 2.0}},
        preset={"steps": 8, "sampler": "euler", "shift": "12/3", "cfg": 1.0},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"},
    )
    mismatch_codes = _codes(mismatch)
    assert {"sampler_mismatch", "shift_mismatch", "cfg_mismatch"} <= set(mismatch_codes)


def test_dmad_acceleration_requires_lora_renoise_and_cfg_one():
    qa = _qa(_check("quality"))
    base = {
        "qa_report": qa,
        "sidecar": {"engine": {"id": "tela"}},
        "preset": {"name": "dmad-4step-fl2va.txt", "steps": 4, "cfg": 1.0, "lora": []},
        "request": {"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"steps": 4}},
    }
    result = diagnose_config(**base)
    codes = _codes(result)
    assert "acceleration_lora_missing" in codes
    assert "acceleration_renoise_missing" in codes
    # matching LoRA + renoise solves those two; style-only LoRA + cfg>1 warns differently
    mismatch = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}},
        preset={"name": "dmad-4step.txt", "steps": 4, "cfg": 2.0, "lora": "3dsrx_3d_animation_style_h3.safetensors:1"},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"steps": 4, "renoise": 0.6}},
    )
    codes2 = _codes(mismatch)
    assert "acceleration_lora_mismatch" in codes2
    assert "acceleration_renoise_missing" not in codes2
    assert "acceleration_cfg_incompatible" in codes2
    ok = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}},
        preset={"name": "dmad-4step.txt", "steps": 4, "cfg": 1.0, "lora": "dmad_h3_4step.safetensors:1"},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"steps": 4, "renoise": 0.6}},
    )
    assert not {"acceleration_lora_missing", "acceleration_lora_mismatch", "acceleration_renoise_missing", "acceleration_cfg_incompatible"} & set(_codes(ok))


def test_step_cache_incompatible():
    result = diagnose_config(
        _qa(_check("quality")),
        sidecar={"engine": {"id": "tela"}, "sampling": {"steps": 8, "sampler": "lcm", "step_cache": True}},
        preset={"steps": 8, "sampler": "lcm", "step_cache": "liteca"},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"},
    )
    assert "step_cache_config_incompatible" in _codes(result)


# ---------------------------------------------------------------------------
# c) frames / resolution / fps
# ---------------------------------------------------------------------------


def test_geometry_checks_and_non_tela_gate():
    qa = _qa(_check("frame_count"), _check("duration"))
    result = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}},
        request={"engine": "tela", "frames": 288, "fps": 30, "size": "1360x768"},
    )
    codes = _codes(result)
    assert "frames_not_17k_plus_5" in codes
    assert "resolution_not_multiple_of_32" in codes
    assert "fps_not_24" in codes
    frames_item = _item(result, "frames_not_17k_plus_5")
    assert frames_item["evidence"]["frames"] == 288
    assert frames_item["evidence"]["snap_up"] == 294
    assert "17k+5" in frames_item["message"]
    # legal config produces no geometry suspicion
    legal = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"},
    )
    assert not {"frames_not_17k_plus_5", "resolution_not_multiple_of_32", "fps_not_24"} & set(_codes(legal))
    # non-tela engine skips tela-specific geometry checks
    mock = diagnose_config(
        qa,
        request={"engine": "mock", "frames": 48, "fps": 30, "size": "320x180"},
    )
    assert not {"frames_not_17k_plus_5", "resolution_not_multiple_of_32", "fps_not_24"} & set(_codes(mock))


# ---------------------------------------------------------------------------
# d) first frame / refs
# ---------------------------------------------------------------------------


def test_first_frame_checks_missing_path_data_uri_stale_persona():
    prompt = (
        "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n"
        "integrated_multimodal_description: [Shot 1] Ollie waves. overall_soundscape: waves. non_diegetic_music: soft music."
    )
    request = {"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"}
    missing = diagnose_config(_qa(_check("x")), prompt=prompt, sidecar={"engine": {"id": "tela"}}, request=request)
    assert "first_frame_missing" in _codes(missing)

    path = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}},
        request={**request, "sampling": {"first_frame": "/tmp/ref_stella.png"}},
    )
    codes = _codes(path)
    assert "first_frame_not_data_uri" in codes
    assert "first_frame_persona_mismatch" in codes

    invalid = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}},
        request={**request, "sampling": {"first_frame": "data:image/png;base64,@@not-base64@@"}},
    )
    assert "first_frame_data_uri_invalid" in _codes(invalid)

    stale = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}, "first_frame_sha256": "b" * 64},
        request={**request, "sampling": {"first_frame": GOOD_DATA_URI}, "first_frame_sha256": "a" * 64},
    )
    assert "first_frame_stale" in _codes(stale)
    assert _item(stale, "first_frame_stale")["evidence"]["hashes"]["request"] == "a" * 64

    # a valid data URI (even a small one only warns on size, never invalid)
    ok = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}},
        request={**request, "sampling": {"first_frame": GOOD_DATA_URI}},
    )
    assert not {"first_frame_missing", "first_frame_data_uri_invalid", "first_frame_not_data_uri"} & set(_codes(ok))


def test_reference_images_required_for_ref2va_prompt():
    prompt = (
        "integrated_multimodal_description: [Shot 1] <Picture 1> and <Subject 2> walk together. "
        "overall_soundscape: waves. non_diegetic_music: soft music."
    )
    result = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "sampling": {"first_frame": GOOD_DATA_URI}},
    )
    assert "reference_images_missing" in _codes(result)
    with_ref = diagnose_config(
        _qa(_check("x")),
        prompt=prompt,
        sidecar={"engine": {"id": "tela"}},
        request={
            "engine": "tela",
            "frames": 294,
            "fps": 24,
            "size": "1376x768",
            "sampling": {"first_frame": GOOD_DATA_URI},
            "refs": ["/tmp/ref.png"],
        },
    )
    assert "refs_not_data_uri" in _codes(with_ref)


# ---------------------------------------------------------------------------
# d) audio / silence
# ---------------------------------------------------------------------------


def test_audio_near_silent_silence_and_prompt_cues():
    loudness = _check(
        "loudness_lufs",
        actual={"integrated_lufs": -43.2},
        expected={"target_lufs": -16.0},
        message="integrated loudness -43.2 LUFS",
    )
    silence = _check(
        "silence",
        "warn",
        hard_fail=False,
        actual={"segments": [{"start_sec": 1.0, "end_sec": 1.6, "duration_sec": 0.6}], "total_duration_sec": 0.6},
    )
    qa = _qa(
        loudness,
        silence,
        measurements={"loudness": {"integrated_lufs": -43.2, "true_peak_db": -23.8}, "silence_total_s": 0.6},
        thresholds={"loudness_target_lufs": -16.0},
    )
    result = diagnose_config(
        qa,
        sidecar={"engine": {"id": "tela"}, "audio_mode": "generate", "audio_present": True},
        prompt="integrated_multimodal_description: [Shot 1] Della counts coins.",
        request={"engine": "tela", "frames": 73, "fps": 24, "size": "1632x928", "audio": "generate"},
    )
    codes = _codes(result)
    assert "audio_near_silent" in codes
    assert "audio_silence_gaps" in codes
    assert "audio_prompt_missing_cues" in codes
    item = _item(result, "audio_near_silent")
    assert item["severity"] == "error"
    assert item["evidence"]["integrated_lufs"] == -43.2
    assert "seed" in item["suggested_fix"]
    # audio disabled + missing stream
    disabled = diagnose_config(
        _qa(_check("audio_stream"), _check("loudness_lufs")),
        sidecar={"engine": {"id": "tela"}, "audio_mode": "none", "audio_present": False},
        request={"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768", "audio": "none"},
        expected={"video": {"has_audio": True}},
    )
    assert "audio_disabled" in _codes(disabled)
    assert "audio_stream_missing" in _codes(disabled)


# ---------------------------------------------------------------------------
# e) prompt lint
# ---------------------------------------------------------------------------


def test_prompt_lint_checks():
    qa = _qa(_check("x"))
    base_request = {"engine": "tela", "frames": 294, "fps": 24, "size": "1376x768"}
    result = diagnose_config(
        qa,
        prompt="[Shot 1] a duck walks; [Shot 2] it quacks. 12.25s",
        sidecar={"engine": {"id": "tela"}},
        request=base_request,
        expected={
            "duration_sec": 12.25,
            "shots": [{"id": "s1", "start_sec": 0, "end_sec": 12.25}],
            "dialogue": [{"start_sec": 0, "end_sec": 1, "text": "hello"}],
        },
        prompt_config={
            "trigger_token": "3dsrx",
            "required_phrases": ["There is only one of each character"],
            "banned_terms": ["duck"],
            "require_dialogue_tag": True,
        },
    )
    codes = _codes(result)
    for code in (
        "prompt_missing_field",
        "prompt_trigger_word_missing",
        "prompt_stable_phrase_missing",
        "prompt_banned_term",
        "prompt_missing_dialogue_tag",
        "prompt_unexpected_multiple_shots",
    ):
        assert code in codes, codes
    # timeline mismatch: prompt ends at 5s while spec expects 12.25s
    timeline = diagnose_config(
        qa,
        prompt=(
            "integrated_multimodal_description: [Shot 1] 3dsrx, ok at 5s. "
            "overall_soundscape: waves. non_diegetic_music: music."
        ),
        sidecar={"engine": {"id": "tela"}},
        request=base_request,
        expected={"duration_sec": 12.25, "shots": [{"start_sec": 0, "end_sec": 12.25}]},
        prompt_config={"trigger_token": "3dsrx"},
    )
    assert "prompt_timeline_mismatch" in _codes(timeline)
    # empty prompt
    empty = diagnose_config(qa, prompt="", sidecar={"engine": {"id": "tela"}}, request=base_request)
    assert "prompt_empty" in _codes(empty)
    # shot count mismatch when spec has 3 shots but prompt has 1
    shots = diagnose_config(
        qa,
        prompt="integrated_multimodal_description: [Shot 1] 3dsrx. overall_soundscape: waves. non_diegetic_music: music.",
        sidecar={"engine": {"id": "tela"}},
        request=base_request,
        expected={"shots": [{"start_sec": 0, "end_sec": 4}, {"start_sec": 4, "end_sec": 8}, {"start_sec": 8, "end_sec": 12}]},
        prompt_config={"trigger_token": "3dsrx"},
    )
    assert "prompt_shot_count_mismatch" in _codes(shots)


# ---------------------------------------------------------------------------
# retry policy (2 failures -> stop_retrying)
# ---------------------------------------------------------------------------


def test_two_consecutive_failures_stop_and_attach_suspicion():
    failed = _qa(_check("loudness_lufs", actual={"integrated_lufs": -43.2}, expected={"target_lufs": -16.0}))
    one = diagnose_config(failed, attempts=[failed])
    assert one["stop_retrying"] is False
    assert one["consecutive_failures"] == 1
    assert one["next_step"] == "retry_once_then_diagnose"
    # one failure still carries the config suspicion list
    assert "audio_near_silent" in _codes(one)

    two = diagnose_config(
        failed,
        attempts=[failed, failed],
        sidecar={"engine": {"id": "tela"}, "audio_mode": "generate"},
    )
    assert two["stop_retrying"] is True
    assert two["stop_reason"] == "consecutive_failures"
    assert two["consecutive_failures"] == 2
    assert two["repeat_threshold"] == DEFAULT_STOP_AFTER_FAILURES
    assert two["next_step"] == "fix_audio_or_prompt"
    assert two["suggested_next_steps"]
    assert two["schema"] == "tela.qa.config_diagnosis/1"

    # green latest attempt resets the stop gate
    green = _qa(_check("all_good", "pass", hard_fail=False))
    recovered = diagnose_config(green, attempts=[failed, failed, green])
    assert recovered["stop_retrying"] is False
    assert recovered["stop_reason"] == "green"
    assert recovered["next_step"] == "none"
    # different FAIL checks still count as two consecutive failed attempts
    other_fail = _qa(_check("silence"))  # FAIL (not warn)
    mixed = diagnose_config(other_fail, attempts=[failed, other_fail])
    assert mixed["stop_retrying"] is True and mixed["consecutive_failures"] == 2
    # WARN-only attempts never trigger the stop gate (only QA FAIL counts)
    warn_only = _qa(_check("silence", "warn", hard_fail=False))
    assert diagnose_config(warn_only, attempts=[warn_only, warn_only])["stop_retrying"] is False
    warned = diagnose_config(warn_only, attempts=[failed, warn_only])
    assert warned["stop_retrying"] is False
    assert warned["stop_reason"] == "warn_only_soft_metric"
    assert warned["next_step"] == "ignore_warn_only_soft_metric"
    assert warned["warn_only"] is True
    assert warned["warn_nonpass"] == ["L1/silence"]
    # reason string tokens: two FAIL signatures still stop, two WARN signatures do not
    assert diagnose_attempts(
        [
            {"tokens": ["fail:L1/loudness_lufs"], "green": False},
            {"tokens": ["fail:L1/loudness_lufs"], "green": False},
        ]
    )["stop_retrying"] is True
    warn_sig = diagnose_attempts(
        [
            {"tokens": ["warn:L1/silence"], "green": False},
            {"tokens": ["warn:L1/silence"], "green": False},
        ]
    )
    assert warn_sig["stop_retrying"] is False and warn_sig["stop_reason"] == "warn_only_soft_metric"


def test_ratio_soft_metric_does_not_trigger_hard_failure_stop():
    ratio_only = _qa(_check("lap_ref_ratio", hard_fail=True))
    result = diagnose_config(ratio_only, attempts=[ratio_only, ratio_only])
    assert result["stop_retrying"] is False
    assert result["stop_reason"] == "ratio_only_soft_metric"
    assert result["next_step"] == "ignore_ratio_soft_metric"
    assert result["soft_nonpass"] == ["L1/lap_ref_ratio"]
    assert result["hard_failure_count"] == 0
    # ratio metric plus a real failure still counts as a real failure
    mixed = _qa(_check("lap_ref_ratio", hard_fail=True), _check("loudness_lufs"))
    assert diagnose_attempts([mixed, mixed])["stop_retrying"] is True


def test_attempt_policy_accepts_signatures_and_validates_threshold():
    sig = {"digest": "sha256:deadbeef00000000", "tokens": ["fail:L1/loudness_lufs"], "green": False}
    decision = diagnose_attempts([sig, sig])
    assert decision["stop_retrying"] is True and decision["consecutive_failures"] == 2
    assert diagnose_attempts([sig, "green"])["stop_retrying"] is False
    assert diagnose_attempts([])["stop_reason"] == "no_attempts"
    # unknown/empty attempt structures never count as failures
    unknown = diagnose_attempts([{}, {}, None])
    assert unknown["stop_retrying"] is False
    assert unknown["consecutive_failures"] == 0
    assert unknown["stop_reason"] == "unknown_attempt"
    assert unknown["attempts"][-1]["unknown"] is True
    assert diagnose_attempts([sig, {}])["stop_retrying"] is False
    for bad in (1, 0, -3):
        with pytest.raises(ValueError):
            diagnose_attempts(["x"], repeat_threshold=bad)
        with pytest.raises(ValueError):
            diagnose_config(_qa(_check("x")), repeat_threshold=bad)


# ---------------------------------------------------------------------------
# QA report embedding
# ---------------------------------------------------------------------------


def test_qa_report_embeds_config_diagnosis_and_suspicion():
    failed = _qa(_check("loudness_lufs", actual={"integrated_lufs": -43.2}, expected={"target_lufs": -16.0}))
    checks = [
        CheckResult(
            id="loudness_lufs",
            layer="L1",
            name="Integrated loudness",
            status=QAStatus.FAIL,
            hard_fail=True,
            message="integrated loudness -43.2 LUFS",
            actual={"integrated_lufs": -43.2},
        )
    ]
    run = QARun(
        video_path="/tmp/fake.mp4",
        video_sha256="0" * 64,
        video_size_bytes=10,
        media=None,
        spec=ExpectedSpec(duration_sec=3.0417),
        spec_info={},
        thresholds=Thresholds(loudness_target_lufs=-16.0),
        checks=checks,
        generated_at="2026-12-24T00:00:00+00:00",
        config_context={
            "sidecar": {"engine": {"id": "tela"}, "audio_mode": "generate", "audio_present": True},
            "preset": {"name": "qfix-fl2va-s6.txt", "steps": 6, "sampler": "euler"},
            "request": {"engine": "tela", "frames": 73, "fps": 24, "size": "1632x928", "audio": "generate"},
            "attempts": [failed, failed],
        },
    )
    report = build_report_dict(run)
    assert report["config_diagnosis"]["stop_retrying"] is True
    assert report["stop_retrying"] is True
    codes = [item["code"] for item in report["config_suspicion"]]
    assert "audio_near_silent" in codes
    assert all({"code", "severity", "area", "message", "evidence", "suggested_fix"} <= set(item) for item in report["config_suspicion"])
    text = render_text_summary(report)
    assert "Configuration diagnosis:" in text
    assert "audio_near_silent" in text
    html = render_html_report(report)
    assert "Configuration diagnosis (config_suspicion)" in html
    assert "audio_near_silent" in html


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------


def _failed_report():
    return {
        "status": "fail",
        "checks": [
            {
                "id": "loudness_lufs",
                "layer": "L1",
                "status": "fail",
                "hard_fail": True,
                "message": "integrated loudness -43.2 LUFS",
                "actual": {"integrated_lufs": -43.2},
                "expected": {"target_lufs": -16.0},
            }
        ],
    }


def test_post_qa_diagnose_endpoint(client):
    payload = {
        "qa_report": _failed_report(),
        "sidecar": {
            "engine": {"id": "tela"},
            "audio_mode": "generate",
            "audio_present": True,
            "sampling": {"steps": 6},
        },
        "preset": "checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors\nsteps=8\nspark=on\n",
        "request": {"engine": "tela", "frames": 73, "fps": 24, "size": "1632x928", "audio": "generate", "sampling": {"steps": 6}},
        "prompt": "integrated_multimodal_description: [Shot 1] Della counts coins. overall_soundscape: room tone. non_diegetic_music: N/A",
        "attempts": [_failed_report(), _failed_report()],
    }
    anonymous = client.post(
        f"{BASE_URL}/qa/diagnose", json=payload, headers={"Authorization": "Bearer invalid-token"}
    )
    assert anonymous.status_code == 401
    response = client.post(f"{BASE_URL}/qa/diagnose", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stop_retrying"] is True
    assert body["consecutive_failures"] == 2
    codes = [item["code"] for item in body["config_suspicion"]]
    assert "audio_near_silent" in codes
    assert "preset_steps_not_applied" in codes
    bad = client.post(f"{BASE_URL}/qa/diagnose", json={"repeat_threshold": 1})
    assert bad.status_code == 422


def test_get_job_diagnosis_endpoint_collects_sibling_attempts(env):
    video = {
        "type": "video",
        "prompt": "Della counts coins by the window",
        "seed": 44,
        "frames": 294,
        "fps": 24,
        "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "sampling": {"size": "1632x928"},
        "audio": "generate",
        "engine": "mock",
    }
    first = env.post("writer", "/shots/s/render", key="diag-1", json=video)
    assert first.status_code == 202, first.text
    second = env.post("writer", "/shots/s/render", key="diag-2", json={**video, "seed": 45})
    assert second.status_code == 202, second.text
    job_id = second.json()["job_id"]
    reports = [
        _failed_report(),
        {
            "status": "fail",
            "checks": [
                {
                    "id": "silence",
                    "layer": "L1",
                    "status": "warn",
                    "hard_fail": False,
                    "message": "1 silent segment(s) detected",
                    "actual": {"segments": [{"duration_sec": 0.6}], "total_duration_sec": 0.6},
                },
                {
                    "id": "loudness_lufs",
                    "layer": "L1",
                    "status": "fail",
                    "hard_fail": True,
                    "message": "integrated loudness -43.2 LUFS",
                    "actual": {"integrated_lufs": -43.2},
                    "expected": {"target_lufs": -16.0},
                },
            ],
        },
    ]
    for body, report in zip((first.json(), second.json()), reports, strict=True):
        render_id = body["render_id"]
        sidecar = {
            "schema": "tela.render.sidecar/1",
            "render_id": render_id,
            "job_id": body["job_id"],
            "status": "succeeded",
            "engine": {"id": "tela", "type": "tela"},
            "preset": "qfix-fl2va-s6.txt",
            "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
            "lora": [],
            "sampling": {"size": "1632x928"},
            "frames": 294,
            "fps": 24,
            "audio_mode": "generate",
            "audio_present": True,
            "qa_report": report,
        }
        path = env.runtime.output_dir / f"{render_id}.sidecar.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sidecar), encoding="utf8")

    anonymous = env.client.get(f"{BASE_URL}/jobs/{job_id}/diagnosis")
    assert anonymous.status_code == 401
    response = env.get("reader", f"/jobs/{job_id}/diagnosis")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job_id"] == job_id
    assert body["sidecar_found"] is True
    assert body["qa_report_found"] is True
    assert body["stop_retrying"] is True
    assert body["consecutive_failures"] == 2
    assert body["reported_attempts"] == 2
    assert body["next_step"] == "fix_audio_or_prompt"
    codes = [item["code"] for item in body["config_suspicion"]]
    assert "audio_near_silent" in codes
    # missing job -> 404
    assert env.get("reader", "/jobs/job_missing/diagnosis").status_code == 404

def test_cli_parser_accepts_config_context_flags():
    parser = build_parser()
    args = parser.parse_args(
        ["video.mp4", "--sidecar", "s.json", "--preset-config", "p.txt", "--prompt-file", "pr.txt"]
    )
    assert args.sidecar == "s.json"
    assert args.preset_config == "p.txt"
    assert args.prompt_file == "pr.txt"


def test_green_report_without_config_context_stays_quiet():
    run = QARun(
        video_path="/tmp/fake.mp4",
        video_sha256="0" * 64,
        video_size_bytes=10,
        media=None,
        spec=ExpectedSpec(duration_sec=2.0),
        spec_info={},
        thresholds=Thresholds(),
        checks=[
            CheckResult(
                id="duration",
                layer="L1",
                name="Duration",
                status=QAStatus.PASS,
                message="ok",
            )
        ],
        generated_at="2026-12-24T00:00:00+00:00",
    )
    report = build_report_dict(run)
    assert report["config_suspicion"] == []
    assert report["stop_retrying"] is False
    assert report["config_diagnosis"]["next_step"] == "none"
    assert "Configuration diagnosis:" not in render_text_summary(report)

def test_qa_report_survives_diagnosis_exception(monkeypatch):
    import app.qa.report as report_mod

    run = QARun(
        video_path="/tmp/fake.mp4",
        video_sha256="0" * 64,
        video_size_bytes=10,
        media=None,
        spec=ExpectedSpec(duration_sec=2.0),
        spec_info={},
        thresholds=Thresholds(),
        checks=[
            CheckResult(
                id="duration",
                layer="L1",
                name="Duration",
                status=QAStatus.PASS,
                message="ok",
            )
        ],
        generated_at="2026-12-24T00:00:00+00:00",
    )

    def boom(*args, **kwargs):
        raise RuntimeError("diagnosis exploded")

    monkeypatch.setattr(report_mod, "diagnose_config", boom)
    report = build_report_dict(run)
    assert report["status"] == "pass"
    assert report["config_diagnosis"]["error"].startswith("RuntimeError: diagnosis exploded")
    assert report["config_suspicion"] == [] and report["stop_retrying"] is False
    assert render_html_report(report)


def test_post_qa_diagnose_rejects_too_many_attempts(client):
    payload = {"qa_report": _failed_report(), "attempts": [{"green": False}] * 51}
    response = client.post(f"{BASE_URL}/qa/diagnose", json=payload)
    assert response.status_code == 422


def test_get_job_diagnosis_resets_on_config_change_and_filters_series(env):
    video_a = {
        "type": "video",
        "prompt": "Della counts coins by the window",
        "seed": 44,
        "frames": 294,
        "fps": 24,
        "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "sampling": {"size": "1632x928"},
        "audio": "generate",
        "engine": "mock",
    }
    video_b = {**video_a, "prompt": "Della opens the door slowly"}

    def write_sidecar(body, video, filename=None):
        render_id = body["render_id"]
        sidecar = {
            "schema": "tela.render.sidecar/1",
            "render_id": render_id,
            "job_id": body["job_id"],
            "status": "succeeded",
            "engine": {"id": "tela", "type": "tela"},
            "preset": "qfix-fl2va-s6.txt",
            "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
            "lora": [],
            "sampling": {"size": "1632x928"},
            "frames": 294,
            "fps": 24,
            "audio_mode": "generate",
            "audio_present": True,
            "qa_report": _failed_report(),
        }
        path = env.runtime.output_dir / (filename or f"{render_id}.sidecar.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sidecar), encoding="utf8")
        return path

    first = env.post("writer", "/shots/s/render", key="cfg-1", json=video_a)
    second = env.post("writer", "/shots/s/render", key="cfg-2", json={**video_a, "seed": 45})
    for response in (first, second):
        assert response.status_code == 202, response.text
        write_sidecar(response.json(), video_a)

    # Another series' older render on the same shot and config B must never be
    # read when diagnosing a series-a config-B render.
    other_sidecar = write_sidecar(
        {"render_id": "r_other_series", "job_id": "job_other"},
        video_b,
        filename="r_other_series.sidecar.json",
    )
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO gen_render(id,shot_id,series_id,type,version,job_id,prompt,seed,frames,fps,
                   engine,checkpoint,preset,sampling_json,refs_json,status,sidecar_path,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "r_other_series",
                "s",
                "b",
                "video",
                1,
                None,
                video_b["prompt"],
                47,
                294,
                24,
                "mock",
                video_b["checkpoint"],
                None,
                json.dumps({"size": "1632x928"}),
                "[]",
                "succeeded",
                str(other_sidecar),
                "2026-12-24T00:00:00+00:00",
                "2026-12-24T00:00:00+00:00",
            ),
        )

    third = env.post("writer", "/shots/s/render", key="cfg-3", json={**video_b, "seed": 46})
    assert third.status_code == 202, third.text
    write_sidecar(third.json(), video_b)

    same_config = env.get("reader", f"/jobs/{second.json()['job_id']}/diagnosis")
    assert same_config.status_code == 200, same_config.text
    same_body = same_config.json()
    assert same_body["stop_retrying"] is True
    assert same_body["consecutive_failures"] == 2
    assert same_body["reported_attempts"] == 2

    changed = env.get("reader", f"/jobs/{third.json()['job_id']}/diagnosis")
    assert changed.status_code == 200, changed.text
    changed_body = changed.json()
    assert changed_body["stop_retrying"] is False
    assert changed_body["consecutive_failures"] == 1
    assert changed_body["reported_attempts"] == 1


FIRST_FRAME_A = "data:image/png;base64," + ("A" * 400)
FIRST_FRAME_B = "data:image/png;base64," + ("B" * 400)


def _free_render_video(
    prompt,
    *,
    seed=42,
    first_frame=None,
):
    sampling = {"size": "1376x768"}
    if first_frame is not None:
        sampling["first_frame"] = first_frame
    return {
        "type": "video",
        "prompt": prompt,
        "seed": seed,
        "frames": 294,
        "fps": 24,
        "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "sampling": sampling,
        "audio": "generate",
        "engine": "mock",
    }


def _write_free_sidecar(env, body, *, report=None, preset="qfix-fl2va-s6.txt"):
    render_id = body["render_id"]
    sidecar = {
        "schema": "tela.render.sidecar/1",
        "render_id": render_id,
        "job_id": body["job_id"],
        "status": "succeeded",
        "engine": {"id": "tela", "type": "tela"},
        "preset": preset,
        "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "lora": [],
        "sampling": {"size": "1376x768"},
        "frames": 294,
        "fps": 24,
        "audio_mode": "generate",
        "audio_present": True,
        "output": str(env.runtime.output_dir / f"{render_id}.mp4"),
    }
    if report is not None:
        sidecar["qa_report"] = report
    path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sidecar), encoding="utf8")
    return path


def _warn_only_report():
    return {
        "status": "warn",
        "checks": [
            {
                "id": "silence",
                "layer": "L1",
                "status": "warn",
                "hard_fail": False,
                "message": "1 silent segment(s) detected",
                "actual": {"segments": [{"duration_sec": 0.6}], "total_duration_sec": 0.6},
            }
        ],
    }


def _ratio_only_report():
    return {
        "status": "fail",
        "checks": [
            {
                "id": "ref_ratio",
                "layer": "L1",
                "status": "fail",
                "hard_fail": True,
                "message": "reference ratio 0.42 below target",
                "details": {"metric_kind": "ratio"},
            }
        ],
    }


def test_get_job_diagnosis_groups_null_shot_sibling_attempts(env):
    video = _free_render_video("Della counts coins by the window", first_frame=FIRST_FRAME_A)
    first = env.post("writer", "/renders", key="free-diag-1", json=video)
    assert first.status_code == 202, first.text
    second = env.post("writer", "/renders", key="free-diag-2", json={**video, "seed": 43})
    assert second.status_code == 202, second.text

    rows = env.db_rows(
        "SELECT id, shot_id, series_id FROM gen_render WHERE id IN (?, ?)",
        (first.json()["render_id"], second.json()["render_id"]),
    )
    assert len(rows) == 2
    assert all(row["shot_id"] is None and row["series_id"] is None for row in rows)

    for response in (first, second):
        _write_free_sidecar(env, response.json(), report=_failed_report())

    diagnosis = env.get("models", f"/jobs/{second.json()['job_id']}/diagnosis")
    assert diagnosis.status_code == 200, diagnosis.text
    body = diagnosis.json()
    assert body["reported_attempts"] == 2
    assert body["attempts_evaluated"] == 2
    assert body["consecutive_failures"] == 2
    assert body["stop_retrying"] is True
    assert body["stop_reason"] == "consecutive_failures"
    assert body["qa_report_found"] is True


def test_get_job_diagnosis_null_shot_ratio_and_warn_only_do_not_stop(env):
    ratio_video = _free_render_video("Della opens the ratio gate", first_frame=FIRST_FRAME_A)
    ratio_first = env.post("writer", "/renders", key="free-ratio-1", json=ratio_video)
    ratio_second = env.post(
        "writer", "/renders", key="free-ratio-2", json={**ratio_video, "seed": 43}
    )
    for response in (ratio_first, ratio_second):
        assert response.status_code == 202, response.text
        _write_free_sidecar(env, response.json(), report=_ratio_only_report())

    ratio_body = env.get(
        "models", f"/jobs/{ratio_second.json()['job_id']}/diagnosis"
    ).json()
    assert ratio_body["reported_attempts"] == 2
    assert ratio_body["stop_retrying"] is False
    assert ratio_body["stop_reason"] == "ratio_only_soft_metric"
    assert ratio_body["consecutive_failures"] == 0

    warn_video = _free_render_video("Della walks quietly past the warn gate", first_frame=FIRST_FRAME_B)
    warn_first = env.post("writer", "/renders", key="free-warn-1", json=warn_video)
    warn_second = env.post(
        "writer", "/renders", key="free-warn-2", json={**warn_video, "seed": 43}
    )
    for response in (warn_first, warn_second):
        assert response.status_code == 202, response.text
        _write_free_sidecar(env, response.json(), report=_warn_only_report())

    warn_body = env.get(
        "models", f"/jobs/{warn_second.json()['job_id']}/diagnosis"
    ).json()
    assert warn_body["reported_attempts"] == 2
    assert warn_body["stop_retrying"] is False
    assert warn_body["stop_reason"] == "warn_only_soft_metric"
    assert warn_body["warn_only"] is True


def test_get_job_diagnosis_null_shot_does_not_merge_different_segments(env):
    prompt_a = _free_render_video("Della counts coins by the window", first_frame=FIRST_FRAME_A)
    prompt_b = _free_render_video("Della opens the door slowly", first_frame=FIRST_FRAME_A)
    first = env.post("writer", "/renders", key="free-seg-1", json=prompt_a)
    second = env.post("writer", "/renders", key="free-seg-2", json={**prompt_b, "seed": 43})
    for response in (first, second):
        assert response.status_code == 202, response.text
        _write_free_sidecar(env, response.json(), report=_failed_report())

    different_prompt = env.get(
        "models", f"/jobs/{second.json()['job_id']}/diagnosis"
    ).json()
    assert different_prompt["reported_attempts"] == 1
    assert different_prompt["consecutive_failures"] == 1
    assert different_prompt["stop_retrying"] is False

    ff_a = _free_render_video("Della waves with the same prompt", first_frame=FIRST_FRAME_A)
    ff_b = _free_render_video("Della waves with the same prompt", first_frame=FIRST_FRAME_B)
    third = env.post("writer", "/renders", key="free-ff-1", json=ff_a)
    fourth = env.post("writer", "/renders", key="free-ff-2", json={**ff_b, "seed": 43})
    for response in (third, fourth):
        assert response.status_code == 202, response.text
        _write_free_sidecar(env, response.json(), report=_failed_report())

    different_frame = env.get(
        "models", f"/jobs/{fourth.json()['job_id']}/diagnosis"
    ).json()
    assert different_frame["reported_attempts"] == 1
    assert different_frame["stop_retrying"] is False


def test_get_job_diagnosis_finds_runner_qa_reports_under_projects_qa(env):
    video = _free_render_video("Della counts coins in the runner layout", first_frame=FIRST_FRAME_A)
    first = env.post("writer", "/renders", key="free-ext-1", json=video)
    second = env.post("writer", "/renders", key="free-ext-2", json={**video, "seed": 43})
    for response in (first, second):
        assert response.status_code == 202, response.text
        _write_free_sidecar(env, response.json())

    data_root = env.runtime.settings.data_root
    qa_root = data_root / "projects" / "tela-output" / "qa" / "daily-english-runner"
    for response, seed_dir in ((first, "seed42"), (second, "seed43")):
        render_id = response.json()["render_id"]
        report = {
            **_failed_report(),
            "video": {"path": str(env.runtime.output_dir / f"{render_id}.mp4")},
        }
        report_path = qa_root / "EP094-s01" / seed_dir / "qa" / "qa_report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report), encoding="utf8")

    diagnosis = env.get("models", f"/jobs/{second.json()['job_id']}/diagnosis")
    assert diagnosis.status_code == 200, diagnosis.text
    body = diagnosis.json()
    assert body["qa_report_found"] is True
    assert body["reported_attempts"] == 2
    assert body["consecutive_failures"] == 2
    assert body["stop_retrying"] is True


def _silent_audio_report():
    return {
        "status": "fail",
        "checks": [
            {
                "id": "silence",
                "layer": "L1",
                "status": "warn",
                "hard_fail": False,
                "message": "2 silent segment(s) detected",
                "actual": {
                    "segments": [{"duration_sec": 0.9}, {"duration_sec": 1.0}],
                    "total_duration_sec": 1.9,
                },
            },
            {
                "id": "loudness_lufs",
                "layer": "L1",
                "status": "fail",
                "hard_fail": True,
                "message": "integrated loudness -37.4 LUFS",
                "actual": {"integrated_lufs": -37.4, "true_peak_db": -14.9},
                "expected": {"target_lufs": -16.0},
            },
        ],
        "measurements": {
            "loudness": {"integrated_lufs": -37.4, "true_peak_db": -14.9},
            "silence_segments": [{"duration_sec": 0.9}, {"duration_sec": 1.0}],
        },
    }


def _write_preset_file(data_root, name, text):
    path = data_root / "config" / "tela-presets" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8")
    return path


def _write_preset_sidecar(
    env,
    body,
    *,
    preset,
    attribution,
    report,
    lora=None,
    observed_lora=None,
):
    render_id = body["render_id"]
    sidecar = {
        "schema": "tela.render.sidecar/1",
        "render_id": render_id,
        "job_id": body["job_id"],
        "status": "succeeded",
        "engine": {"id": "tela", "type": "tela"},
        "preset": preset,
        "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "lora": lora,
        "observed_lora": observed_lora,
        "attribution_source": attribution,
        "sampling": {"size": "1376x768"},
        "frames": 294,
        "fps": 24,
        "audio_mode": "generate",
        "audio_present": True,
        "output": str(env.runtime.output_dir / f"{render_id}.mp4"),
        "qa_report": report,
    }
    path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sidecar), encoding="utf8")
    return path


def test_job_diagnosis_uses_job_preset_not_process_env(env, monkeypatch):
    data_root = env.runtime.settings.data_root
    preset_a = _write_preset_file(
        data_root,
        "m0-fasth3-8step-3dsrx.txt",
        "checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "lora=3dsrx_3d_animation_style_h3.safetensors:1\n"
        "steps=8\n",
    )
    _write_preset_file(
        data_root,
        "qfix-fl2va-s6.txt",
        "checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "lora=none\n"
        "steps=6\n",
    )
    # Simulate a backend process started with TELA_SERVE_PRESET pointing at
    # another preset than the historical job actually used.
    monkeypatch.setenv("TELA_SERVE_PRESET", str(preset_a))
    env.runtime.tela_serve_preset = str(preset_a)
    assert env.runtime.tela_serve_preset == str(preset_a)

    video = _free_render_video(
        "integrated_multimodal_description: [Shot 1] Della counts coins by the window. "
        "overall_soundscape: room tone. non_diegetic_music: quiet melody.",
        seed=47,
        first_frame=FIRST_FRAME_A,
    )
    first = env.post("writer", "/renders", key="preset-env-1", json=video)
    second = env.post(
        "writer", "/renders", key="preset-env-2", json={**video, "seed": 48}
    )
    for response in (first, second):
        assert response.status_code == 202, response.text
        _write_preset_sidecar(
            env,
            response.json(),
            preset="qfix-fl2va-s6.txt",
            attribution={
                "preset": "serve_preset",
                "checkpoint": "engine",
                "lora": "serve_preset",
            },
            report=_silent_audio_report(),
            lora=[],
            observed_lora=[],
        )

    diagnosis = env.get(
        "models", f"/jobs/{second.json()['job_id']}/diagnosis"
    )
    assert diagnosis.status_code == 200, diagnosis.text
    body = diagnosis.json()
    codes = [item["code"] for item in body["config_suspicion"]]
    assert "audio_near_silent" in codes
    assert "audio_silence_gaps" in codes
    # The env preset's 3dsrx LoRA / 8 steps must not leak into this job.
    assert "lora_not_loaded" not in codes
    assert "lora_trigger_word_missing" not in codes
    assert "preset_steps_not_applied" not in codes
    assert body["preset"] == "qfix-fl2va-s6.txt"
    assert body["preset_source"] == "sidecar:serve_preset"
    assert body["next_step"] == "fix_audio_or_prompt"
    assert body["stop_retrying"] is True
    assert body["reported_attempts"] == 2


def test_job_diagnosis_preset_fallback_and_source_labels(env, monkeypatch):
    data_root = env.runtime.settings.data_root
    preset_a = _write_preset_file(
        data_root,
        "env-default-8step.txt",
        "checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "lora=3dsrx_3d_animation_style_h3.safetensors:1\n"
        "steps=8\n",
    )
    monkeypatch.setenv("TELA_SERVE_PRESET", str(preset_a))
    env.runtime.tela_serve_preset = str(preset_a)

    # 1) Job recorded no preset at all -> fall back to the runtime env preset.
    video_env = _free_render_video(
        "integrated_multimodal_description: [Shot 1] An empty room with no preset record. "
        "overall_soundscape: room tone. non_diegetic_music: quiet melody.",
        seed=42,
        first_frame=FIRST_FRAME_A,
    )
    env_job = env.post("writer", "/renders", key="preset-fallback-env", json=video_env)
    assert env_job.status_code == 202, env_job.text
    _write_preset_sidecar(
        env,
        env_job.json(),
        preset=None,
        attribution={"preset": "unknown", "checkpoint": "unknown", "lora": "unknown"},
        report=_failed_report(),
    )
    env_body = env.get("models", f"/jobs/{env_job.json()['job_id']}/diagnosis").json()
    assert env_body["preset_source"] == "runtime_env"
    assert env_body["preset"] == "env-default-8step.txt"

    # 2) Nothing recorded anywhere -> default (no preset), not a stale env leak.
    env.runtime.tela_serve_preset = None
    video_default = _free_render_video(
        "integrated_multimodal_description: [Shot 1] Another room without preset records. "
        "overall_soundscape: room tone. non_diegetic_music: quiet melody.",
        seed=42,
        first_frame=FIRST_FRAME_A,
    )
    default_job = env.post(
        "writer", "/renders", key="preset-fallback-default", json=video_default
    )
    assert default_job.status_code == 202, default_job.text
    _write_preset_sidecar(
        env,
        default_job.json(),
        preset=None,
        attribution={"preset": "unknown", "checkpoint": "unknown", "lora": "unknown"},
        report=_failed_report(),
    )
    default_body = env.get(
        "models", f"/jobs/{default_job.json()['job_id']}/diagnosis"
    ).json()
    assert default_body["preset_source"] == "default"
    assert default_body["preset"] is None

    # 3) Sidecar recorded no preset, but the render row recorded the request preset.
    env.runtime.tela_serve_preset = str(preset_a)
    video_render = _free_render_video(
        "integrated_multimodal_description: [Shot 1] A room that records a render preset. "
        "overall_soundscape: room tone. non_diegetic_music: quiet melody.",
        seed=42,
        first_frame=FIRST_FRAME_A,
    )
    video_render["preset"] = "render-recorded-s12.txt"
    render_job = env.post(
        "writer", "/renders", key="preset-fallback-render", json=video_render
    )
    assert render_job.status_code == 202, render_job.text
    _write_preset_sidecar(
        env,
        render_job.json(),
        preset=None,
        attribution={"preset": "unknown", "checkpoint": "unknown", "lora": "unknown"},
        report=_failed_report(),
    )
    render_body = env.get(
        "models", f"/jobs/{render_job.json()['job_id']}/diagnosis"
    ).json()
    assert render_body["preset_source"] == "render:preset"
    assert render_body["preset"] == "render-recorded-s12.txt"

    # 4) Explicit checkpoint-only serve_profile is a job record (no preset):
    #    the current env preset must not be substituted for it.
    video_profile = _free_render_video(
        "integrated_multimodal_description: [Shot 1] A room served by a checkpoint-only profile. "
        "overall_soundscape: room tone. non_diegetic_music: quiet melody.",
        seed=42,
        first_frame=FIRST_FRAME_A,
    )
    profile_job = env.post(
        "writer", "/renders", key="preset-fallback-profile", json=video_profile
    )
    assert profile_job.status_code == 202, profile_job.text
    _write_preset_sidecar(
        env,
        profile_job.json(),
        preset=None,
        attribution={
            "preset": "serve_profile",
            "checkpoint": "serve_profile",
            "lora": "serve_profile",
        },
        report=_failed_report(),
        lora=[],
        observed_lora=[],
    )
    profile_body = env.get(
        "models", f"/jobs/{profile_job.json()['job_id']}/diagnosis"
    ).json()
    assert profile_body["preset_source"] == "sidecar:serve_profile"
    assert profile_body["preset"] is None
    assert "lora_not_loaded" not in [
        item["code"] for item in profile_body["config_suspicion"]
    ]


def test_preset_for_job_never_substitutes_different_named_env_preset():
    from app.qa.router import _preset_for_job

    class _Runtime:
        settings = type("_S", (), {"data_root": "/tmp/tela-no-data-root"})()

        def __init__(self, active):
            self.tela_serve_preset = active

    runtime = _Runtime("/tmp/other/preset-a.txt")
    render = {"preset": None, "observed_preset": None}
    sidecar = {
        "preset": "preset-b.txt",
        "observed_preset": "preset-b.txt",
        "attribution_source": {"preset": "serve_preset"},
    }
    # Recorded preset file is missing; a differently named env preset must
    # never be used as a substitute.
    value, source = _preset_for_job(runtime, render, sidecar)
    assert value == "preset-b.txt"
    assert source == "sidecar:serve_preset"

    # Same basename may reuse the active path for file loading.
    class _RuntimeSame(_Runtime):
        def __init__(self):
            self.tela_serve_preset = __file__

    same_name = __import__("pathlib").Path(__file__).name
    value2, source2 = _preset_for_job(
        _RuntimeSame(),
        render,
        {
            "preset": same_name,
            "attribution_source": {"preset": "serve_preset"},
        },
    )
    assert value2 == __file__
    assert source2 == "sidecar:serve_preset"

    # Job result attribution is consulted when sidecar/render recorded nothing.
    value3, source3 = _preset_for_job(
        _Runtime(None),
        render,
        None,
        {
            "result": {
                "attribution": {
                    "preset": "result-preset.txt",
                    "source": {"preset": "serve_preset"},
                }
            }
        },
    )
    assert value3 == "result-preset.txt"
    assert source3 == "job_result:serve_preset"

    # No job record at all: runtime env is the fallback, then default.
    value4, source4 = _preset_for_job(
        _Runtime("/tmp/other/runtime-preset.txt"), render, None
    )
    assert value4 == "/tmp/other/runtime-preset.txt"
    assert source4 == "runtime_env"
    value5, source5 = _preset_for_job(_Runtime(None), render, None)
    assert value5 is None
    assert source5 == "default"
