"""Delivery/export format templates: catalogue, filters, API, real ffmpeg."""

from __future__ import annotations

import json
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

from app.delivery.templates import (
    TEMPLATES,
    TemplateError,
    build_template_command,
    generation_mapping,
    get_template,
    list_templates,
    resolve_delivery_template,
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

    default = get_template("default")
    assert (default.width, default.height) == (1376, 768)
    assert generation_mapping(default)["exact"] is True

    fhd = generation_mapping(get_template("1080p"))
    assert (fhd["width"], fhd["height"]) == (1920, 1088)
    assert fhd["exact"] is False and fhd["strategy"] == "crop_or_scale"
    assert fhd["delta_px"] == {"width": 0, "height": 8}
    assert fhd["width"] % 32 == 0 and fhd["height"] % 32 == 0

    uhd = generation_mapping(get_template("4k"))
    assert (uhd["width"], uhd["height"]) == (3840, 2176)
    assert uhd["delta_px"] == {"width": 0, "height": 16}

    vertical = generation_mapping(get_template("9:16"))
    assert (vertical["width"], vertical["height"]) == (1088, 1920)
    assert vertical["delta_px"] == {"width": 8, "height": 0}
    assert vertical["width"] % 32 == 0 and vertical["height"] % 32 == 0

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
    from app.core.config import Settings

    settings = Settings(data_root=tmp_path, delivery_template="4k")
    assert settings.delivery_template == "4k"


def test_deliver_template_with_burn_in_uses_temp_source(dclient):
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
    assert body["video"]["burned_in"] is True
    assert body["delivery_template"]["applied"] is True
    assert any("ass=" in " ".join(command) for command in fake.commands)
    variant = body["delivery_template"]["commands"]["full_subs"]
    input_path = variant[variant.index("-i") + 1]
    assert input_path != body["deliverables"]["full_subs"]["path"]
    assert "burn_source" in input_path
    delivery_dir = Path(body["deliverables"]["full_subs"]["path"]).parent
    assert list(delivery_dir.glob(".*_burn_source.mp4")) == []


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
    assert template_info["actual"]["width"] == 1920
    assert template_info["actual"]["height"] == 1080
    assert template_info["audio"] == "copy"
    deliverables = body["deliverables"]
    for key in ("full_subs", "full_nosubs"):
        probe = probe_media(deliverables[key]["path"])
        assert probe["ok"] and probe["has_video"] and probe["has_audio"]
        assert probe["video"]["width"] == 1920
        assert probe["video"]["height"] == 1080
        assert probe["duration_sec"] == pytest.approx(1.0, abs=0.2)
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
