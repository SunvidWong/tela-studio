"""Tests for app.engine.tela_rules (option rules, auto-corrections, downgrade hints).

Pure unit tests: no engine, no filesystem, no GPU. Facts follow
``scripts/windows/TELA-0.5.20-PROBE.md`` and ``REPORT.md`` P1-3/P1-6.
"""
from __future__ import annotations

import copy
import json

import pytest

from app.engine.tela_rules import (
    ACTION_DEFER,
    ACTION_DROP,
    ACTION_REWRITE,
    LITECA_SAMPLERS,
    OPTION_RULES,
    SPECTRAL_SAMPLERS,
    STEP_CACHE_RULE,
    CorrectionLogEntry,
    RuleContext,
    apply_option_rules,
    error_text_rules,
    find_relative_paths,
    is_absolute_path,
    normalize_absolute_path,
    normalize_option_paths,
    plan_chained_extras,
    suggest_retry_without,
    validate_option_conflicts,
)


def _rules(corrections, option=None):
    return [c.rule for c in corrections if option is None or c.option == option]


# ---------------------------------------------------------------------------
# Rule table facts (REPORT.md P1-3)
# ---------------------------------------------------------------------------
def test_rule_table_facts_match_reference():
    assert set(SPECTRAL_SAMPLERS) == {"lcm", "euler", "piflow", "res_multistep", "dpmpp_2m"}
    assert set(LITECA_SAMPLERS) == {"euler", "dpmpp_2m", "res_multistep", "piflow"}
    assert "lcm" not in LITECA_SAMPLERS
    names = [rule.name for rule in OPTION_RULES]
    assert names == ["spectral", "step_cache", "nvenc"]
    assert STEP_CACHE_RULE.option_keys() == ("step_cache", "liteca")
    assert all(rule.auto_drop for rule in OPTION_RULES if rule.name != "nvenc")
    assert all(rule.retry_without for rule in OPTION_RULES)
    assert OPTION_RULES[0].min_steps == 10


# ---------------------------------------------------------------------------
# Spectral / LiteCa whitelists
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("sampler", SPECTRAL_SAMPLERS)
@pytest.mark.parametrize("value", ["on", "speed", True])
def test_spectral_allowed_for_whitelisted_samplers(sampler, value):
    payload = {"prompt": "fox", "spectral": value}
    out, corrections, notes = apply_option_rules(payload, RuleContext(sampler=sampler, capabilities={"spectral": True}))
    assert out == payload
    assert corrections == ()
    assert any("spectral: allowed" in note for note in notes)


def test_spectral_dropped_for_non_whitelisted_sampler():
    payload = {"prompt": "fox", "spectral": "on", "sampler": "res_2s"}
    original = copy.deepcopy(payload)
    out, corrections, notes = apply_option_rules(payload, RuleContext(capabilities={"spectral": True}))
    assert "spectral" not in out
    assert payload == original  # input never mutated
    assert _rules(corrections) == ["spectral.sampler_not_allowed"]
    entry = corrections[0]
    assert entry.option == "spectral"
    assert entry.action == ACTION_DROP
    assert entry.severity == "warning"
    assert entry.before == "on"
    assert entry.after is None
    assert "not in the spectral whitelist" in entry.reason
    assert any("spectral: dropped" in note for note in notes)


def test_step_cache_sampler_whitelist_and_alias_key():
    payload = {"liteca": "liteca"}
    out, corrections, _ = apply_option_rules(payload, RuleContext(sampler="euler", capabilities={"liteca": True}))
    assert out["liteca"] == "liteca"
    assert corrections == ()

    out, corrections, _ = apply_option_rules(
        {"liteca": "liteca"},
        RuleContext(sampler="lcm", capabilities={"step_cache": True}),
    )
    assert "liteca" not in out
    assert _rules(corrections) == ["step_cache.sampler_not_allowed"]
    assert corrections[0].option == "step_cache"
    assert corrections[0].before == "liteca"


def test_step_cache_dropped_with_canonical_key():
    out, corrections, _ = apply_option_rules(
        {"step_cache": "on", "sampler": "dpmpp_2m_sde"},
        RuleContext(capabilities={"step_cache": True}),
    )
    assert out == {"sampler": "dpmpp_2m_sde"}
    assert _rules(corrections) == ["step_cache.sampler_not_allowed"]


# ---------------------------------------------------------------------------
# Incompatible modes for both speed options
# ---------------------------------------------------------------------------
def _speed_cases():
    return [
        ("windowed_ctx", {"spectral": "on"}, RuleContext(windowed=True, sampler="euler"), "windowed"),
        ("windowed_payload", {"spectral": "on", "window_frames": 141}, RuleContext(sampler="euler"), "windowed"),
        (
            "windowed_features",
            {"spectral": "on"},
            RuleContext(features={"windowed": True}, sampler="euler"),
            "windowed",
        ),
        ("extend_mode", {"spectral": "on"}, RuleContext(mode="extend", sampler="euler"), "extend"),
        ("extend_payload", {"spectral": "on", "extend": True}, RuleContext(sampler="euler"), "extend"),
        ("extend_feature", {"spectral": "on"}, RuleContext(features={"extend": True}, sampler="euler"), "extend"),
        ("dub_mode", {"spectral": "on"}, RuleContext(mode="dub", sampler="euler"), "dub"),
        ("dub_payload", {"spectral": "on", "dub": "D:/a.mp4"}, RuleContext(sampler="euler"), "dub"),
        ("remake_mode", {"spectral": "on"}, RuleContext(mode="remake", sampler="euler"), "remake"),
        ("remake_payload", {"spectral": "on", "remake": "on"}, RuleContext(sampler="euler"), "remake"),
        ("guidance", {"spectral": "on", "guidance": 1.5, "cfg": 2}, RuleContext(sampler="euler"), "guidance"),
        ("slg", {"spectral": "on", "slg": "on", "cfg": 2}, RuleContext(sampler="euler"), "slg"),
        ("facefix_payload", {"spectral": "on", "facefix": True}, RuleContext(sampler="euler"), "facefix"),
        ("facefix_mode", {"spectral": "on"}, RuleContext(mode="facefix", sampler="euler"), "facefix"),
        ("local_redraw_mask", {"spectral": "on", "mask": "/abs/m.png"}, RuleContext(sampler="euler"), "local_redraw"),
        ("local_redraw_mode", {"spectral": "on"}, RuleContext(mode="inpaint", sampler="euler"), "local_redraw"),
        ("controlnet", {"spectral": "on", "controlnet": "/abs/cn.safetensors"}, RuleContext(sampler="euler"), "controlnet"),
        (
            "latent_second_pass",
            {"spectral": "on", "latent_upscaler": "on"},
            RuleContext(sampler="euler"),
            "latent_second_pass",
        ),
        (
            "latent_feature",
            {"spectral": "on"},
            RuleContext(features={"latent_second_pass": True}, sampler="euler"),
            "latent_second_pass",
        ),
        ("steps_payload", {"spectral": "on", "steps": 8}, RuleContext(sampler="euler"), "steps_below_min"),
        ("steps_context", {"spectral": "on"}, RuleContext(sampler="euler", steps=9), "steps_below_min"),
    ]


@pytest.mark.parametrize("name,payload,context,expected_code", _speed_cases())
def test_spectral_dropped_on_incompatible_modes(name, payload, context, expected_code):
    original = copy.deepcopy(payload)
    out, corrections, _ = apply_option_rules(payload, context)
    assert "spectral" not in out, name
    assert payload == original
    spectral = [c for c in corrections if c.option == "spectral"]
    assert len(spectral) == 1, name
    assert spectral[0].rule == f"spectral.{expected_code}", name
    assert spectral[0].action == ACTION_DROP
    assert spectral[0].severity == "warning"
    assert spectral[0].reason


@pytest.mark.parametrize("name,payload,context,expected_code", _speed_cases())
def test_step_cache_dropped_on_incompatible_modes(name, payload, context, expected_code):
    payload = dict(payload)
    payload.pop("spectral", None)
    payload["step_cache"] = "liteca"
    context = RuleContext(
        mode=context.mode,
        features=context.features,
        capabilities=context.capabilities,
        windowed=context.windowed,
        cfg=context.cfg,
        sampler=context.sampler,
        window_cfg=context.window_cfg,
        params=context.params,
        steps=context.steps,
        chain=context.chain,
        task_kind=context.task_kind,
    )
    out, corrections, _ = apply_option_rules(payload, context)
    assert "step_cache" not in out, name
    entries = [c for c in corrections if c.option == "step_cache"]
    assert len(entries) == 1, name
    assert entries[0].rule == f"step_cache.{expected_code}", name


def test_steps_exactly_ten_is_allowed():
    payload = {"spectral": "speed", "steps": 10}
    out, corrections, _ = apply_option_rules(payload, RuleContext(sampler="euler", capabilities={"spectral": True}))
    assert out == payload
    assert corrections == ()


def test_unknown_steps_or_sampler_do_not_drop_speed_option():
    payload = {"spectral": "on"}
    out, corrections, notes = apply_option_rules(payload, RuleContext())
    assert out["spectral"] == "on"
    assert corrections == ()
    assert any("capability is unknown" in note for note in notes)
    assert any("sampler is unknown" in note for note in notes)


# ---------------------------------------------------------------------------
# Capability gating (from tela_caps evidence)
# ---------------------------------------------------------------------------
def test_speed_option_dropped_when_capability_explicitly_false():
    out, corrections, _ = apply_option_rules(
        {"spectral": "on"},
        RuleContext(sampler="euler", capabilities={"spectral": False}),
    )
    assert "spectral" not in out
    assert _rules(corrections) == ["spectral.capability_unavailable"]


def test_speed_option_kept_when_capability_unknown_string():
    out, corrections, notes = apply_option_rules(
        {"spectral": "on"},
        RuleContext(sampler="euler", capabilities={"spectral": "unknown"}),
    )
    assert out["spectral"] == "on"
    assert corrections == ()
    assert any("capability is unknown" in note for note in notes)


def test_step_cache_dropped_when_any_alias_capability_false():
    out, corrections, _ = apply_option_rules(
        {"liteca": "liteca", "sampler": "euler"},
        RuleContext(capabilities={"step_cache": False, "liteca": False}),
    )
    assert out == {"sampler": "euler"}
    assert _rules(corrections) == ["step_cache.capability_unavailable"]


# ---------------------------------------------------------------------------
# nvenc fallback
# ---------------------------------------------------------------------------
def test_nvenc_non_trim_falls_back_to_auto_and_p4():
    payload = {"video_codec": "nvenc", "video_preset": "p1"}
    original = copy.deepcopy(payload)
    out, corrections, notes = apply_option_rules(payload, RuleContext())
    assert out["video_codec"] == "auto"
    assert out["video_preset"] == "p4"
    assert payload == original
    assert [c.option for c in corrections] == ["video_codec", "video_preset"]
    assert {c.rule for c in corrections} == {"nvenc_fallback.non_trim_task"}
    assert all(c.action == ACTION_REWRITE for c in corrections)
    assert corrections[0].before == "nvenc"
    assert corrections[0].after == "auto"
    assert "libx264" in corrections[0].reason
    assert any("nvenc: fell back" in note for note in notes)


def test_nvenc_non_trim_sets_preset_when_absent():
    out, corrections, _ = apply_option_rules({"video_codec": "h264_nvenc"}, RuleContext())
    assert out["video_codec"] == "auto"
    assert out["video_preset"] == "p4"
    assert len(corrections) == 2
    assert corrections[1].before is None


def test_nvenc_kept_for_trim_task_and_trim_only_param():
    out, corrections, _ = apply_option_rules({"video_codec": "nvenc"}, RuleContext(task_kind="trim_tail"))
    assert out == {"video_codec": "nvenc"}
    assert corrections == ()

    out, corrections, _ = apply_option_rules(
        {"video_codec": "nvenc"},
        RuleContext(params={"trim_only": True}),
    )
    assert out == {"video_codec": "nvenc"}
    assert corrections == ()


def test_nvenc_capability_false_forces_fallback_even_on_trim():
    out, corrections, _ = apply_option_rules(
        {"video_codec": "nvenc", "video_preset": "p4"},
        RuleContext(task_kind="trim", capabilities={"nvenc": False}),
    )
    assert out["video_codec"] == "auto"
    assert out["video_preset"] == "p4"
    assert len(corrections) == 1  # preset already p4
    assert corrections[0].rule == "nvenc_fallback.capability_unavailable"


def test_nvenc_other_codec_untouched():
    payload = {"video_codec": "libx264", "video_preset": "p2"}
    out, corrections, _ = apply_option_rules(payload, RuleContext())
    assert out == payload
    assert corrections == ()


# ---------------------------------------------------------------------------
# Windowed CFG=1 / prompt_neg and CFG<=1 guidance/SLG
# ---------------------------------------------------------------------------
def test_windowed_forces_cfg_one_and_drops_prompt_neg():
    payload = {
        "prompt": "fox",
        "cfg": 2.5,
        "prompt_neg": "blurry, watermark",
        "guidance": 1.5,
        "slg": "on",
        "window_frames": 141,
    }
    original = copy.deepcopy(payload)
    out, corrections, notes = apply_option_rules(payload, RuleContext(windowed=True))
    assert payload == original
    assert out["cfg"] == 1
    assert "prompt_neg" not in out
    assert "guidance" not in out
    assert "slg" not in out
    rules = _rules(corrections)
    assert "windowed.cfg_forced" in rules
    assert "windowed.prompt_neg_dropped" in rules
    assert "cfg_le_one.guidance_dropped" in rules
    assert "cfg_le_one.slg_dropped" in rules
    cfg_entry = next(c for c in corrections if c.rule == "windowed.cfg_forced")
    assert cfg_entry.before == 2.5
    assert cfg_entry.after == 1
    neg_entry = next(c for c in corrections if c.rule == "windowed.prompt_neg_dropped")
    assert neg_entry.before == "blurry, watermark"
    assert any("windowed: cfg forced to 1" in n for n in notes)


def test_windowed_cfg_from_context_when_payload_has_no_cfg():
    out, corrections, _ = apply_option_rules(
        {"prompt": "fox", "prompt_neg": "bad"},
        RuleContext(windowed=True, cfg=1.5),
    )
    assert out["cfg"] == 1
    assert "prompt_neg" not in out
    cfg_entry = next(c for c in corrections if c.rule == "windowed.cfg_forced")
    assert cfg_entry.before == 1.5
    assert cfg_entry.after == 1


def test_windowed_cfg_already_one_has_no_cfg_correction():
    out, corrections, notes = apply_option_rules(
        {"cfg": 1, "prompt_neg": "bad"},
        RuleContext(windowed=True),
    )
    assert out["cfg"] == 1
    assert "prompt_neg" not in out
    assert _rules(corrections) == ["windowed.prompt_neg_dropped"]
    assert any("windowed: cfg already 1" in n for n in notes)


def test_windowed_no_cfg_anywhere_enforces_explicit_one():
    out, corrections, _ = apply_option_rules({}, RuleContext(windowed=True))
    assert out == {"cfg": 1}
    assert _rules(corrections) == ["windowed.cfg_forced"]
    assert corrections[0].before is None


def test_windowed_keeps_empty_prompt_neg_untouched():
    out, corrections, _ = apply_option_rules({"cfg": 1, "prompt_neg": ""}, RuleContext(windowed=True))
    assert out["cfg"] == 1
    assert corrections == ()


def test_cfg_le_one_removes_guidance_and_slg():
    payload = {"cfg": 0.8, "guidance": 1.5, "slg": "on"}
    out, corrections, _ = apply_option_rules(payload, RuleContext())
    assert out == {"cfg": 0.8}
    assert _rules(corrections) == ["cfg_le_one.guidance_dropped", "cfg_le_one.slg_dropped"]


def test_cfg_le_one_via_context_only():
    out, corrections, _ = apply_option_rules(
        {"guidance": 1.2, "slg": 0.4},
        RuleContext(cfg=1),
    )
    assert out == {}
    assert [c.option for c in corrections] == ["guidance", "slg"]


def test_cfg_above_one_keeps_guidance_and_slg():
    payload = {"cfg": 1.5, "guidance": 1.2, "slg": "on"}
    out, corrections, _ = apply_option_rules(payload, RuleContext())
    assert out == payload
    assert corrections == ()


def test_cfg_unknown_keeps_guidance_and_slg():
    payload = {"guidance": 1.2, "slg": "on"}
    out, corrections, _ = apply_option_rules(payload, RuleContext())
    assert out == payload
    assert corrections == ()


# ---------------------------------------------------------------------------
# Error text rules & retry suggestions
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("spectral acceleration failed", ["spectral"]),
        ("Spectral is incompatible with windowed mode", ["spectral"]),
        ("step.cache mismatch", ["step_cache"]),
        ("step cache init failed", ["step_cache"]),
        ("step-cache invalid", ["step_cache"]),
        ("LiteCa not supported", ["step_cache"]),
        ("h264_nvenc encoder init failed", ["video_codec", "video_preset"]),
        ("nvenc unavailable", ["video_codec", "video_preset"]),
        ("unsupported video_codec value", ["video_codec"]),
        ("video_preset p4 rejected", ["video_preset"]),
        ("video_codec=nvenc failed", ["video_codec", "video_preset"]),
        ("CUDA out of memory", []),
        ("", []),
    ],
)
def test_error_text_rules(text, expected):
    assert error_text_rules(text) == expected


def test_error_text_rules_non_string_input():
    assert error_text_rules(None) == []  # type: ignore[arg-type]


def test_suggest_retry_without_spectral():
    payload = {"prompt": "fox", "spectral": "on"}
    original = copy.deepcopy(payload)
    suggestion = suggest_retry_without("spectral kernel error", payload)
    assert suggestion is not None
    assert suggestion.drop_options == ("spectral",)
    assert suggestion.rule == "spectral"
    assert suggestion.matched_rules == ("spectral",)
    assert suggestion.retry_once is True
    assert "Spectral" in suggestion.reason
    assert payload == original
    assert suggestion.to_dict()["drop_options"] == ["spectral"]


def test_suggest_retry_without_liteca_alias():
    suggestion = suggest_retry_without("LiteCa step cache warmup failed", {"liteca": "liteca"})
    assert suggestion is not None
    assert suggestion.drop_options == ("liteca",)
    assert "step_cache" in suggestion.matched_rules


def test_suggest_retry_without_nvenc_drops_codec_and_preset():
    payload = {"video_codec": "nvenc", "video_preset": "p4", "prompt": "fox"}
    suggestion = suggest_retry_without("nvenc encode failed", payload)
    assert suggestion is not None
    assert suggestion.drop_options == ("video_codec", "video_preset")
    assert suggestion.rule == "nvenc"


def test_suggest_retry_without_chain_first_frame():
    payload = {"first_frame": "/abs/frame.png", "prompt": "fox"}
    suggestion = suggest_retry_without("chain job failed: first frame could not be loaded", payload)
    assert suggestion is not None
    assert suggestion.drop_options == ("first_frame",)
    assert suggestion.rule == "chain_first_frame"
    assert "first_frame" in suggestion.reason


def test_suggest_retry_without_chain_without_first_frame_is_none():
    assert suggest_retry_without("chain failed", {"prompt": "fox"}) is None


def test_suggest_retry_without_context_chain_drops_first_frame():
    payload = {"first_frame": "/abs/frame.png", "prompt": "fox"}
    ctx = RuleContext(chain=True)
    suggestion = suggest_retry_without("render failed", payload, context=ctx)
    assert suggestion is not None
    assert suggestion.drop_options == ("first_frame",)
    assert suggestion.rule == "chain_first_frame"
    assert "chain job" in suggestion.reason
    # Without chain context a generic error must not suggest dropping first_frame.
    assert suggest_retry_without("render failed", payload) is None


def test_suggest_retry_without_chain_context_prefers_explicit_non_first_frame_rule():
    payload = {"first_frame": "/abs/frame.png", "spectral": "on", "prompt": "fox"}
    ctx = RuleContext(chain=True)
    suggestion = suggest_retry_without(
        "spectral is incompatible with cfg>1", payload, context=ctx
    )
    assert suggestion is not None
    assert suggestion.drop_options == ("spectral",)
    assert suggestion.rule == "spectral"
    assert suggestion.matched_rules == ("spectral",)
    assert "first_frame" not in suggestion.drop_options

    nvenc = suggest_retry_without(
        "nvenc encoder init failed",
        {"first_frame": "/abs/frame.png", "video_codec": "nvenc"},
        context=ctx,
    )
    assert nvenc is not None
    assert nvenc.drop_options == ("video_codec",)
    assert nvenc.rule == "nvenc"


def test_suggest_retry_without_explicit_text_rule_beats_first_frame_mention():
    payload = {
        "first_frame": "/abs/frame.png",
        "spectral": "on",
        "prompt": "fox",
    }
    suggestion = suggest_retry_without(
        "spectral failed on the first frame path", payload
    )
    assert suggestion is not None
    assert suggestion.drop_options == ("spectral",)
    assert suggestion.rule == "spectral"
    assert "first_frame" not in suggestion.drop_options


def test_suggest_retry_without_none_when_matched_option_absent():
    assert suggest_retry_without("spectral failed", {"prompt": "fox"}) is None


def test_suggest_retry_without_honors_already_retried_and_context_flag():
    payload = {"spectral": "on"}
    assert suggest_retry_without("spectral failed", payload, already_retried=True) is None
    ctx = RuleContext(params={"retry_downgrade_used": True})
    assert suggest_retry_without("spectral failed", payload, context=ctx) is None
    assert suggest_retry_without("", payload) is None


def test_suggest_retry_without_combines_multiple_matches():
    payload = {"spectral": "on", "video_codec": "nvenc", "video_preset": "p4"}
    suggestion = suggest_retry_without("spectral + nvenc failure", payload)
    assert suggestion is not None
    assert suggestion.drop_options == ("spectral", "video_codec", "video_preset")
    assert set(suggestion.matched_rules) == {"spectral", "nvenc"}


# ---------------------------------------------------------------------------
# Chained extras: latent second pass + pixel upscale
# ---------------------------------------------------------------------------
def test_plan_chained_extras_defers_pixel_upscaler():
    payload = {"prompt": "fox", "latent_upscaler": "on", "upscaler": "realesrgan-x4"}
    original = copy.deepcopy(payload)
    plan = plan_chained_extras(payload)
    assert payload == original
    assert plan.payload["latent_upscaler"] == "on"
    assert "upscaler" not in plan.payload
    assert plan.follow_up is not None
    assert plan.follow_up.kind == "pixel_upscale"
    assert plan.follow_up.payload == {"upscaler": "realesrgan-x4"}
    assert plan.follow_up.depends_on == "primary_output"
    assert len(plan.corrections) == 1
    entry = plan.corrections[0]
    assert entry.option == "upscaler"
    assert entry.action == ACTION_DEFER
    assert entry.rule == "chained_extras.follow_up"
    assert entry.before == "realesrgan-x4"
    assert entry.severity == "warning"
    assert plan.to_dict()["follow_up"]["kind"] == "pixel_upscale"


def test_plan_chained_extras_handles_aliases_and_deep_copy():
    payload = {"latent_upscale": {"scale": 2}, "pixel_upscaler": "lanczos"}
    plan = plan_chained_extras(payload)
    assert plan.payload == {"latent_upscale": {"scale": 2}}
    assert plan.follow_up is not None
    assert plan.follow_up.payload == {"pixel_upscaler": "lanczos"}
    # Nested values are copied, not shared.
    assert plan.payload["latent_upscale"] is not payload["latent_upscale"]


def test_plan_chained_extras_only_one_or_none():
    latent_only = plan_chained_extras({"latent_upscaler": "on"})
    assert latent_only.follow_up is None
    assert latent_only.corrections == ()
    assert latent_only.payload == {"latent_upscaler": "on"}

    pixel_only = plan_chained_extras({"upscaler": "x4"})
    assert pixel_only.follow_up is None
    assert pixel_only.corrections == ()
    assert pixel_only.payload == {"upscaler": "x4"}

    empty = plan_chained_extras({})
    assert empty.follow_up is None
    assert empty.payload == {}


def test_plan_chained_extras_ignores_disabled_pixel_value():
    plan = plan_chained_extras({"latent_upscaler": "on", "upscaler": "off"})
    assert plan.follow_up is None
    assert plan.payload == {"latent_upscaler": "on", "upscaler": "off"}


# ---------------------------------------------------------------------------
# Paths: absolute requirements and normalisation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value,expected",
    [
        ("/abs/path.png", True),
        ("D:\\models\\lora.safetensors", True),
        ("C:/models/lora.safetensors", True),
        ("\\\\server\\share\\file.mp4", True),
        ("models/lora.safetensors", False),
        ("..\\models\\lora.safetensors", False),
        ("", False),
    ],
)
def test_is_absolute_path(value, expected):
    assert is_absolute_path(value) is expected


def test_normalize_absolute_path():
    assert normalize_absolute_path("D:\\models\\a\\..\\b.safetensors") == "D:\\models\\b.safetensors"
    assert normalize_absolute_path("  /a//b/../c.png ") == "/a/c.png"
    assert normalize_absolute_path("relative/a/../b.png") == "relative/a/../b.png"


def test_apply_normalizes_absolute_paths_with_log():
    payload = {
        "lora": ["D:\\models\\loras\\..\\style.safetensors:0.8:fold"],
        "refs": ["/clips/../clips/a.mp4:match"],
        "first_frame": "/frames//start.png",
    }
    out, corrections, _ = apply_option_rules(payload, RuleContext())
    assert out["lora"] == ["D:\\models\\style.safetensors:0.8:fold"]
    assert out["refs"] == ["/clips/a.mp4:match"]
    assert out["first_frame"] == "/frames/start.png"
    assert {c.rule for c in corrections} == {"paths.normalize"}
    assert {c.option for c in corrections} == {"lora", "refs", "first_frame"}
    assert all(c.action == ACTION_REWRITE for c in corrections)
    assert all(c.severity == "info" for c in corrections)


def test_find_relative_paths_lora_refs_and_media():
    payload = {
        "lora": [
            "models/a.safetensors:0.8",
            {"path": "D:\\models\\b.safetensors", "weight": 1.0},
            ["clips/c.safetensors", 0.5],
        ],
        "refs": ["clips/a.mp4", "https://example.invalid/ref.png"],
        "first_frame": "frames/first.png",
        "controlnet": "D:/models/cn.safetensors:0.6",
        "audio": "generate",
        "refmod": "3dsrx",
    }
    findings = find_relative_paths(payload)
    paths = {(f.option, f.path) for f in findings}
    assert ("lora", "models/a.safetensors") in paths
    assert ("lora[2][0]", "clips/c.safetensors") in paths
    assert ("refs", "clips/a.mp4") in paths
    assert ("first_frame", "frames/first.png") in paths
    # Absolute paths and non-path option values are not reported.
    assert all("b.safetensors" not in path for _, path in paths)
    assert all("cn.safetensors" not in path for _, path in paths)
    assert all(option not in {"audio", "refmod"} for option, _ in paths)
    assert all("tela resolves" in f.message for f in findings)


def test_normalize_option_paths_returns_copy_and_findings():
    payload = {"ref": "clips/a.mp4", "mask": "/m/../m/mask.png"}
    out, corrections, findings = normalize_option_paths(payload)
    assert payload == {"ref": "clips/a.mp4", "mask": "/m/../m/mask.png"}
    assert out["ref"] == "clips/a.mp4"
    assert out["mask"] == "/m/mask.png"
    assert [c.option for c in corrections] == ["mask"]
    assert [f.option for f in findings] == ["ref"]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def test_validate_controlnet_windowed_is_structured_error():
    payload = {"controlnet": "/abs/cn.safetensors", "window_frames": 141, "prompt": "fox"}
    original = copy.deepcopy(payload)
    result = validate_option_conflicts(payload, RuleContext(windowed=True))
    assert result.ok is False
    assert payload == original
    codes = [e.code for e in result.errors]
    assert "controlnet_windowed_conflict" in codes
    err = next(e for e in result.errors if e.code == "controlnet_windowed_conflict")
    assert err.option == "controlnet"
    assert err.severity == "error"
    assert err.rule == "controlnet.windowed"
    data = result.to_dict()
    assert data["ok"] is False
    assert any(e["code"] == "controlnet_windowed_conflict" for e in data["errors"])
    json.dumps(data)  # JSON-serialisable for API responses / job events


@pytest.mark.parametrize("extra", [{"mask": "/abs/m.png"}, {"facefix": True}, {"local_redraw": True}])
def test_validate_controlnet_local_redraw_is_structured_error(extra):
    payload = {"controlnet": "/abs/cn.safetensors", **extra}
    result = validate_option_conflicts(payload, RuleContext())
    assert result.ok is False
    assert [e.code for e in result.errors] == ["controlnet_local_redraw_conflict"]
    assert result.errors[0].rule == "controlnet.local_redraw"


def test_validate_controlnet_local_redraw_via_context_features():
    payload = {"controlnet": "/abs/cn.safetensors"}
    result = validate_option_conflicts(payload, RuleContext(features={"facefix": True}))
    assert result.ok is False
    assert result.errors[0].code == "controlnet_local_redraw_conflict"


def test_validate_auto_correction_appears_in_corrections_and_warnings():
    payload = {"spectral": "on", "sampler": "res_2s", "video_codec": "nvenc"}
    result = validate_option_conflicts(payload, RuleContext())
    assert result.ok is True  # auto-fixed, not blocking
    assert "spectral" not in result.payload
    assert result.payload["video_codec"] == "auto"
    rules = [c.rule for c in result.corrections]
    assert "spectral.sampler_not_allowed" in rules
    assert "nvenc_fallback.non_trim_task" in rules
    warning_rules = [w.rule for w in result.warnings]
    assert "spectral.sampler_not_allowed" in warning_rules
    assert "nvenc_fallback.non_trim_task" in warning_rules
    assert all(w.severity == "warning" for w in result.warnings)
    assert any("validation: errors=0" in note for note in result.notes)


def test_validate_relative_paths_warn_by_default_and_error_when_strict():
    payload = {"lora": ["models/a.safetensors:0.8"], "refs": ["/abs/clip.mp4"]}
    result = validate_option_conflicts(payload, RuleContext())
    assert result.ok is True
    relative = [w for w in result.warnings if w.code == "relative_path"]
    assert len(relative) == 1
    assert relative[0].option == "lora"
    assert relative[0].severity == "warning"

    strict = validate_option_conflicts(payload, RuleContext(params={"require_absolute_paths": True}))
    assert strict.ok is False
    assert [e.code for e in strict.errors] == ["relative_path"]
    assert strict.errors[0].severity == "error"


def test_validate_no_relative_path_warning_for_absolute_paths():
    payload = {"lora": ["D:\\models\\a.safetensors:0.8"], "refs": ["/abs/clip.mp4"]}
    result = validate_option_conflicts(payload, RuleContext())
    assert result.ok is True
    assert result.errors == ()
    assert [w for w in result.warnings if w.code == "relative_path"] == []


def test_validate_chained_extras_warning_keeps_payload_untouched():
    payload = {"latent_upscaler": "on", "upscaler": "x4"}
    result = validate_option_conflicts(payload, RuleContext())
    assert result.ok is True
    assert result.payload == payload
    assert [w.code for w in result.warnings] == ["chained_extras_split_required"]


def test_validate_accepts_none_payload_and_context():
    result = validate_option_conflicts(None, None)
    assert result.ok is True
    assert result.payload == {}
    assert result.corrections == ()


def test_apply_rejects_non_mapping():
    with pytest.raises(TypeError):
        apply_option_rules(["not", "a", "mapping"])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        validate_option_conflicts("nope")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        plan_chained_extras("nope")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Full combination, immutability and serialisation
# ---------------------------------------------------------------------------
def test_full_combination_apply_rules():
    payload = {
        "prompt": "fox",
        "mode": "video",
        "cfg": 2.0,
        "prompt_neg": "bad anatomy",
        "spectral": "on",
        "step_cache": "liteca",
        "steps": 6,
        "sampler": "lcm",
        "video_codec": "nvenc",
        "video_preset": "p2",
        "window_frames": 141,
        "lora": ["loras/a.safetensors:0.8", "D:\\models\\loras\\..\\b.safetensors:1.0"],
    }
    original = copy.deepcopy(payload)
    context = RuleContext(windowed=True, sampler="lcm")
    out, corrections, notes = apply_option_rules(payload, context)

    assert payload == original
    assert out["cfg"] == 1
    assert "prompt_neg" not in out
    assert "spectral" not in out
    assert "step_cache" not in out
    assert out["video_codec"] == "auto"
    assert out["video_preset"] == "p4"
    assert out["lora"] == ["loras/a.safetensors:0.8", "D:\\models\\b.safetensors:1.0"]

    rules = {c.rule for c in corrections}
    assert "windowed.cfg_forced" in rules
    assert "windowed.prompt_neg_dropped" in rules
    assert "spectral.windowed" in rules
    assert "step_cache.windowed" in rules
    assert "nvenc_fallback.non_trim_task" in rules
    assert "paths.normalize" in rules
    # Order: windowed cfg, prompt_neg, speed drops, nvenc, path normalisation.
    assert _rules(corrections)[:2] == ["windowed.cfg_forced", "windowed.prompt_neg_dropped"]
    assert notes
    # Every correction is JSON-serialisable for job events.
    json.dumps([entry.to_dict() for entry in corrections])


def test_correction_log_entry_to_dict_shape():
    entry = CorrectionLogEntry(
        option="spectral",
        action=ACTION_DROP,
        rule="spectral.windowed",
        reason="windowed mode",
        severity="warning",
        before="on",
        after=None,
    )
    data = entry.to_dict()
    assert set(data) == {"option", "action", "rule", "reason", "severity", "before", "after"}
    assert data["action"] == "drop"


def test_validate_result_ok_property_and_notes():
    result = validate_option_conflicts({"prompt": "fox"}, RuleContext())
    assert result.ok is True
    assert result.to_dict()["ok"] is True
    assert result.to_dict()["errors"] == []
    assert any("validation:" in note for note in result.notes)
