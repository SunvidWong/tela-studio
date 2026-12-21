"""Delivery/export format templates: catalogue, filters, API, real ffmpeg."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    FakeFfmpegRunner,
    add_review,
    create_approved_cut,
    make_clip,
    make_delivery_client,
    make_file,
    probe_media,
    require_ffmpeg,
    seed_render,
)

from app.delivery.subtitles import adapt_ass_for_template
from app.delivery.templates import (
    TEMPLATES,
    TemplateError,
    build_template_command,
    estimate_delivery_size,
    generation_mapping,
    get_template,
    list_templates,
    parse_bitrate_bps,
    resolve_delivery_template,
    resolve_template_fit,
    template_video_filter,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def test_template_catalogue_and_generation_mapping():
    ids = {template.id for template in TEMPLATES}
    assert ids == {"default", "1080p", "4k", "vertical_1080"}
    assert get_template("1376x768").id == "default"
    assert get_template("fhd").id == "1080p"
    assert get_template("2160p").id == "4k"
    assert get_template("9:16").id == "vertical_1080"
    assert get_template("1080x1920").id == "vertical_1080"
    assert get_template(None) is None
    with pytest.raises(TemplateError):
        get_template("source")

    default = get_template("default")
    assert (default.width, default.height) == (1376, 768)
    assert generation_mapping(default)["exact"] is True

    fhd = generation_mapping(get_template("1080p"))
    assert (fhd["width"], fhd["height"]) == (1920, 1088)
    assert fhd["exact"] is False and fhd["strategy"] == "crop_or_scale"
    assert fhd["auto_fit"] == "crop"
    assert fhd["delta_px"] == {"width": 0, "height": 8}
    assert fhd["width"] % 32 == 0 and fhd["height"] % 32 == 0

    uhd = generation_mapping(get_template("4k"))
    assert (uhd["width"], uhd["height"]) == (3840, 2176)
    assert uhd["delta_px"] == {"width": 0, "height": 16}
    assert uhd["auto_fit"] == "crop"

    vertical = generation_mapping(get_template("9:16"))
    assert (vertical["width"], vertical["height"]) == (1088, 1920)
    assert vertical["delta_px"] == {"width": 8, "height": 0}
    assert vertical["width"] % 32 == 0 and vertical["height"] % 32 == 0
    assert vertical["auto_fit"] == "crop"

    # Auto fit: near-matching aspects crop (no thin bars); different aspects pad.
    fhd_template = get_template("1080p")
    assert resolve_template_fit(fhd_template, 1920, 1088) == "crop"
    assert resolve_template_fit(fhd_template, 1376, 768) == "crop"
    assert resolve_template_fit(get_template("9:16"), 1088, 1920) == "crop"
    assert resolve_template_fit(get_template("9:16"), 1376, 768) == "pad"
    assert resolve_template_fit(resolve_delivery_template("9:16", fit="crop"), 1376, 768) == "crop"

    catalogue = list_templates()
    by_id = {entry["id"]: entry for entry in catalogue}
    assert by_id["1080p"]["width"] == 1920 and by_id["1080p"]["height"] == 1080
    assert by_id["4k"]["video"]["bitrate"] == "35M"
    assert by_id["vertical_1080"]["audio"]["preserve_loudness"] is True
    assert by_id["vertical_1080"]["generation"]["height"] == 1920


def test_template_filter_and_argv(tmp_path):
    fhd = get_template("1080p")
    pad_filter = template_video_filter(fhd)
    assert "scale=1920:1080:force_original_aspect_ratio=decrease" in pad_filter
    assert "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black" in pad_filter
    assert pad_filter.endswith("setsar=1,format=yuv420p")

    auto_crop_filter = template_video_filter(fhd, source_width=1920, source_height=1088)
    assert "force_original_aspect_ratio=increase" in auto_crop_filter
    assert "crop=1920:1080" in auto_crop_filter
    assert "pad=" not in auto_crop_filter

    vertical = resolve_delivery_template("9:16", fit="crop", fps=30)
    crop_filter = template_video_filter(vertical)
    assert crop_filter.startswith("fps=30,")
    assert "force_original_aspect_ratio=increase" in crop_filter
    assert "crop=1080:1920" in crop_filter

    stretch = resolve_delivery_template("4k", fit="stretch")
    assert "scale=3840:2160:flags=lanczos" in template_video_filter(stretch)
    assert "force_original_aspect_ratio" not in template_video_filter(stretch)

    with pytest.raises(TemplateError):
        resolve_delivery_template("bogus")
    with pytest.raises(TemplateError):
        resolve_delivery_template("1080p", fit="squash")

    out = tmp_path / "out.mp4"
    argv = build_template_command(
        "ffmpeg", "/src/in.mp4", str(out), fhd, allowed_roots=(str(tmp_path),)
    )
    assert argv[0] == "ffmpeg" and argv[-1] == str(out)
    assert argv[argv.index("-vf") + 1] == template_video_filter(fhd)
    assert argv[argv.index("-b:v") + 1] == "8M"
    assert argv[argv.index("-maxrate") + 1] == "8M"
    assert argv[argv.index("-bufsize") + 1] == "16M"
    assert argv[argv.index("-c:a") + 1] == "copy"
    assert argv[argv.index("-pix_fmt") + 1] == "yuv420p"
    assert "-crf" not in argv

    default_argv = build_template_command(
        "ffmpeg",
        "/src/in.mp4",
        str(tmp_path / "default.mp4"),
        get_template("default"),
        allowed_roots=(str(tmp_path),),
    )
    assert default_argv[default_argv.index("-crf") + 1] == "18"
    assert "-b:v" not in default_argv
    assert default_argv[default_argv.index("-c:a") + 1] == "copy"


def test_delivery_templates_endpoint_and_validation(dclient):
    response = dclient.get(f"{BASE}/delivery-templates")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 4
    assert body["configured_default"] is None
    by_id = {entry["id"]: entry for entry in body["templates"]}
    assert by_id["vertical_1080"]["height"] == 1920
    assert by_id["1080p"]["generation"]["multiple"] == 32

    # Unknown template / option overrides without a template fail early.
    bad = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"template": "bogus"})
    assert bad.status_code == 422, bad.text
    assert bad.json()["code"] == "invalid_input"
    assert "template" in bad.json()["details"]["fields"]

    no_template = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"fps": 30}
    )
    assert no_template.status_code == 422
    assert "template" in no_template.json()["details"]["fields"]

    dclient.app.state.settings.delivery_template = "1080p"
    listed = dclient.get(f"{BASE}/delivery-templates").json()
    assert listed["configured_default"] == "1080p"


def _deliver_ready_fake(dclient, *, template_default=None):
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(
        has_ass=False, frames=270, duration=11.25
    )
    if template_default is not None:
        dclient.app.state.settings.delivery_template = template_default
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "trim_head_frames": 24}],
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    return cut


def test_deliver_template_request_config_and_replay_mismatch(dclient):
    cut = _deliver_ready_fake(dclient, template_default="9:16")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "burn_in": False, "include_stems": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["delivery_template"]["requested"] == "vertical_1080"
    assert body["delivery_template"]["applied"] is True
    assert body["request_params"]["template"] == "vertical_1080"
    assert body["manifest"]["delivery_template"]["requested"] == "vertical_1080"
    assert body["audit_report"]["delivery_template"]["requested"] == "vertical_1080"
    assert body["manifest"]["request_params"]["template"] == "vertical_1080"
    command = body["delivery_template"]["commands"]["full_nosubs"]
    vf = command[command.index("-vf") + 1]
    assert "pad=1080:1920" in vf
    # Fake runner reports 160x120 -> recorded mismatch warning, not a hard error.
    assert body["delivery_template"]["verified"] is False
    assert any(
        warning.startswith("template_output_dimensions_mismatch:")
        for warning in body["warnings"]
    )

    replay = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "1080p",
        },
    )
    assert replay.status_code == 409, replay.text
    assert replay.json()["code"] == "delivery_params_mismatch"
    mismatch = replay.json()["details"]["mismatches"]["template"]
    assert mismatch == {"receipt": "vertical_1080", "requested": "1080p"}

    same = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "1080x1920",  # alias of the same template
        },
    )
    assert same.status_code == 200, same.text
    assert same.json()["idempotent_replay"] is True


def test_deliver_template_config_from_settings_object(tmp_path):
    from pydantic import ValidationError

    from app.core.config import Settings

    settings = Settings(data_root=tmp_path, delivery_template="4k")
    assert settings.delivery_template == "4k"
    assert Settings(data_root=tmp_path, delivery_template="fhd").delivery_template == "1080p"
    assert Settings(data_root=tmp_path, delivery_template=" ").delivery_template is None
    with pytest.raises(ValidationError):
        Settings(data_root=tmp_path, delivery_template="bogus")


def test_deliver_template_with_burn_in_is_single_pass(dclient):
    fake = FakeFfmpegRunner(
        has_ass=True, frames=270, duration=11.25
    )
    dclient.app.state.ffmpeg_runner = fake
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "trim_head_frames": 24}],
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": True,
            "include_stems": False,
            "template": "1080p",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["materialization"]["burn_in"]["burned_in"] is True
    adapted = body["materialization"]["burn_in"]["template_adapted_ass"]
    assert adapted["enabled"] is True
    assert adapted["target_play_res"] == {"width": 1920, "height": 1080}
    assert adapted["single_pass_with_template"] is True
    assert adapted["fit"] == "crop"  # 1376x768 source is near 16:9
    assert body["video"]["burned_in"] is True
    assert body["delivery_template"]["applied"] is True
    assert body["delivery_template"]["variants"]["full_subs"]["single_pass"] is True
    variant = body["delivery_template"]["commands"]["full_subs"]
    vf = variant[variant.index("-vf") + 1]
    assert "crop=1920:1080" in vf and "ass=" in vf
    assert variant[variant.index("-i") + 1] == body["video"]["source_path"]
    # One template+burn pass for full_subs + one transform for full_nosubs.
    template_commands = [
        command
        for command in fake.commands
        if "-vf" in command and command[command.index("-vf") + 1].startswith(
            ("scale=", "fps=")
        )
    ]
    assert len(template_commands) == 2
    delivery_dir = Path(body["deliverables"]["full_subs"]["path"]).parent
    assert list(delivery_dir.glob(".*_template.ass")) == []
    assert list(delivery_dir.glob(".*_burn_source.mp4")) == []


def test_deliver_template_dimension_mismatch_strict_409(dclient):
    cut = _deliver_ready_fake(dclient)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "mode": "strict",
            "burn_in": False,
            "include_stems": False,
            "template": "1080p",
        },
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "delivery_gate_failed"
    reason = next(
        item
        for item in body["details"]["reasons"]
        if item["code"] == "template_output_dimensions_mismatch"
    )
    assert reason["phase"] == "template"
    assert reason["template"] == "1080p"
    assert set(reason["outputs"]) == {"full_subs", "full_nosubs"}


def _prepare_short_ready(dclient, *, seconds: float = 1.0, size: str = "160x120"):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/short.mp4", seconds=seconds, size=size)
    seed_render(dclient, "r1", path=clip)
    frames = round(seconds * 24)
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": frames}],
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    return cut


def test_deliver_real_template_1080p_letterbox(dclient):
    cut = _prepare_short_ready(dclient, seconds=1.0)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "1080p",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["video"]["real"] is True
    template_info = body["delivery_template"]
    assert template_info["requested"] == "1080p"
    assert template_info["applied"] is True
    assert template_info["verified"] is True
    assert template_info["effective_fit"] == "crop"
    assert template_info["actual"]["width"] == 1920
    assert template_info["actual"]["height"] == 1080
    assert template_info["audio"] == "copy"
    assert set(template_info["outputs"]) == {"full_subs", "full_nosubs"}
    deliverables = body["deliverables"]
    for key in ("full_subs", "full_nosubs"):
        probe = probe_media(deliverables[key]["path"])
        assert probe["ok"] and probe["has_video"] and probe["has_audio"]
        assert probe["video"]["width"] == 1920
        assert probe["video"]["height"] == 1080
        assert probe["duration_sec"] == pytest.approx(1.0, abs=0.2)
    # Audio must be stream-copied: compressed audio packet hash matches the assembled source.
    ffmpeg, _ = require_ffmpeg(dclient.tmp_path)
    source_hash = _audio_packet_hash(ffmpeg, body["video"]["source_path"])
    for key in ("full_subs", "full_nosubs"):
        assert _audio_packet_hash(ffmpeg, deliverables[key]["path"]) == source_hash
    manifest_file = json.loads(
        Path(deliverables["manifest"]["path"]).read_text(encoding="utf8")
    )
    assert manifest_file["delivery_template"]["verified"] is True
    assert manifest_file["delivery_template"]["width"] == 1920
    assert manifest_file["video"]["template"]["requested"] == "1080p"


def test_deliver_real_template_vertical_from_settings_default(dclient):
    cut = _prepare_short_ready(dclient, seconds=1.0)
    dclient.app.state.settings.delivery_template = "9:16"
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    template_info = body["delivery_template"]
    assert template_info["requested"] == "vertical_1080"
    assert template_info["verified"] is True
    assert template_info["effective_fit"] == "pad"  # 4:3 source -> 9:16 is a real aspect change
    assert template_info["actual"]["width"] == 1080
    assert template_info["actual"]["height"] == 1920
    for key in ("full_subs", "full_nosubs"):
        probe = probe_media(body["deliverables"][key]["path"])
        assert probe["video"]["width"] == 1080
        assert probe["video"]["height"] == 1920
        assert probe["has_audio"] is True
    assert body["manifest"]["delivery_template"]["requested"] == "vertical_1080"


def test_deliver_real_template_4k_short_clip(dclient):
    cut = _prepare_short_ready(dclient, seconds=0.25, size="160x120")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "4k",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    template_info = body["delivery_template"]
    assert template_info["requested"] == "4k"
    assert template_info["verified"] is True
    assert template_info["actual"]["width"] == 3840
    assert template_info["actual"]["height"] == 2160
    for key in ("full_subs", "full_nosubs"):
        probe = probe_media(body["deliverables"][key]["path"])
        assert probe["video"]["width"] == 3840
        assert probe["video"]["height"] == 2160
        assert probe["has_audio"] is True


def test_deliver_real_template_burn_in_single_pass_if_libass(dclient):
    require_ffmpeg(dclient.tmp_path)
    from app.delivery.ffmpeg_runner import FfmpegRunner

    caps = FfmpegRunner(dclient.tmp_path).capabilities()
    if not caps.get("has_ass"):
        pytest.skip("ffmpeg has no libass/ass filter")
    cut = _prepare_short_ready(dclient, seconds=1.0)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": True,
            "include_stems": False,
            "template": "1080p",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["video"]["burned_in"] is True
    assert body["materialization"]["burn_in"]["template_adapted_ass"]["enabled"] is True
    assert body["delivery_template"]["verified"] is True
    vf = body["delivery_template"]["commands"]["full_subs"]
    assert "ass=" in " ".join(vf)


def _audio_packet_hash(ffmpeg: str, path: str) -> str:
    import subprocess

    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_adapt_ass_for_template_scales_playres_and_styles():
    ass_text = """[Script Info]
PlayResX: 1376
PlayResY: 768

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,42,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello
"""
    adapted = adapt_ass_for_template(
        ass_text,
        source_width=1376,
        source_height=768,
        target_width=1920,
        target_height=1080,
        fit="crop",
    )
    assert "PlayResX: 1920" in adapted
    assert "PlayResY: 1080" in adapted
    style = next(line for line in adapted.splitlines() if line.startswith("Style:"))
    values = style.split(":", 1)[1].strip().split(",")
    assert values[2] == "59"  # 42 * max(1920/1376, 1080/768) = 59
    assert values[19:22] == ["84", "84", "56"]
    assert "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello" in adapted
    # Padding a 16:9 source into 9:16 uses the smaller scale factor.
    padded = adapt_ass_for_template(
        ass_text,
        source_width=1376,
        source_height=768,
        target_width=1080,
        target_height=1920,
        fit="pad",
    )
    padded_style = next(
        line for line in padded.splitlines() if line.startswith("Style:")
    )
    padded_values = padded_style.split(":", 1)[1].strip().split(",")
    assert padded_values[2] == "33"  # 42 * 1080/1376
    assert "PlayResX: 1080" in padded and "PlayResY: 1920" in padded


def test_estimate_delivery_size_for_long_form_4k():
    assert parse_bitrate_bps("35M") == 35_000_000
    assert parse_bitrate_bps("8M") == 8_000_000
    assert parse_bitrate_bps("500k") == 500_000
    assert parse_bitrate_bps(None) is None
    assert parse_bitrate_bps("not-a-rate") is None

    est = estimate_delivery_size("4k", 120)
    assert est["estimated"] is True
    assert est["video_bitrate_mbps"] == 35.0
    assert est["estimated_video_bytes"] == int(35_000_000 * 120 / 8) == 525_000_000
    assert est["estimated_video_mb"] == 525.0
    assert est["estimated_video_mib"] == 500.7
    assert est["two_outputs_bytes"] == 1_050_000_000
    assert est["two_outputs_mb"] == 1050.0

    est_180 = estimate_delivery_size("4k", 180)
    assert est_180["estimated_video_mb"] == 787.5
    assert est_180["two_outputs_mb"] == 1575.0
    assert estimate_delivery_size("1080p", 120)["estimated_video_mb"] == 120.0
    assert estimate_delivery_size("vertical_1080", 120)["estimated_video_mb"] == 120.0

    default_est = estimate_delivery_size("default", 120)
    assert default_est["estimated"] is False
    assert default_est["video_bitrate_bps"] is None
    with pytest.raises(TemplateError):
        estimate_delivery_size("4k", 0)
    with pytest.raises(TemplateError):
        estimate_delivery_size(None, 120)


def test_deliver_real_template_4k_duration_bitrate_and_size_validation(dclient):
    cut = _prepare_short_ready(dclient, seconds=2.0, size="160x120")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "4k",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["video"]["real"] is True
    template_info = body["delivery_template"]
    assert template_info["requested"] == "4k"
    assert template_info["verified"] is True
    assert template_info["actual"]["width"] == 3840
    assert template_info["actual"]["height"] == 2160
    assert template_info["audio"] == "copy"

    estimate = estimate_delivery_size("4k", 2.0)
    for key in ("full_subs", "full_nosubs"):
        path = body["deliverables"][key]["path"]
        probe = probe_media(path)
        assert probe["ok"] and probe["has_video"] and probe["has_audio"]
        assert probe["video"]["width"] == 3840
        assert probe["video"]["height"] == 2160
        assert probe["duration_sec"] == pytest.approx(2.0, abs=0.25)
        assert probe["video"]["duration_sec"] == pytest.approx(2.0, abs=0.25)
        assert probe["audio"]["duration_sec"] == pytest.approx(2.0, abs=0.25)
        assert abs((probe["frame_count"] or 0) - 48) <= 3
        size_bytes = Path(path).stat().st_size
        avg_mbps = size_bytes * 8 / probe["duration_sec"] / 1_000_000
        # 4k template target is 35 Mbps (maxrate 35M); synthetic testsrc may
        # undershoot, but must never exceed maxrate + container/audio overhead.
        assert 2.0 <= avg_mbps <= 35.0 * 1.3, avg_mbps
        # Actual file size tracks the target-bitrate estimate within a sane band.
        assert 0.1 * estimate["estimated_video_bytes"] <= size_bytes <= 1.4 * estimate["estimated_video_bytes"]
        assert probe["bit_rate"] is None or probe["bit_rate"] <= int(35_000_000 * 1.5)


def test_deliver_real_template_4k_long_form_optional(dclient):
    """Opt-in long-form 4K check: set TELA_4K_LONG_SMOKE_SECONDS=120 (or 180).

    Not run in the normal suite (a real 2–3 minute 4K encode takes minutes and
    writes ~0.5–1.6 GB for full_subs + full_nosubs).
    """

    raw = os.environ.get("TELA_4K_LONG_SMOKE_SECONDS", "").strip()
    try:
        seconds = float(raw) if raw else 0.0
    except ValueError:
        seconds = 0.0
    if seconds < 30:
        pytest.skip("set TELA_4K_LONG_SMOKE_SECONDS (e.g. 120) to run long-form 4K validation")
    cut = _prepare_short_ready(dclient, seconds=seconds, size="160x120")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "burn_in": False,
            "include_stems": False,
            "template": "4k",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["delivery_template"]["verified"] is True
    estimate = estimate_delivery_size("4k", seconds)
    expected_frames = round(seconds * 24)
    for key in ("full_subs", "full_nosubs"):
        path = body["deliverables"][key]["path"]
        probe = probe_media(path)
        assert probe["ok"] and probe["has_video"] and probe["has_audio"]
        assert probe["video"]["width"] == 3840
        assert probe["video"]["height"] == 2160
        assert probe["duration_sec"] == pytest.approx(seconds, abs=1.0)
        assert probe["video"]["duration_sec"] == pytest.approx(seconds, abs=1.0)
        assert probe["audio"]["duration_sec"] == pytest.approx(seconds, abs=1.0)
        assert abs((probe["frame_count"] or 0) - expected_frames) <= 12
        size_bytes = Path(path).stat().st_size
        avg_mbps = size_bytes * 8 / probe["duration_sec"] / 1_000_000
        assert 1.0 <= avg_mbps <= 35.0 * 1.3, avg_mbps
        assert 0.1 * estimate["estimated_video_bytes"] <= size_bytes <= 1.4 * estimate["estimated_video_bytes"]
