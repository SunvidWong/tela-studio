"""Per-clip effects: timeline/assemble filter graph, manifest and export semantics."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    FakeFfmpegRunner,
    approve_cut,
    create_approved_cut,
    create_cut,
    make_clip,
    make_delivery_client,
    make_file,
    probe_media,
    require_ffmpeg,
    seed_render,
)

from app.audio.timeline import (
    Clip,
    LutEffect,
    Overlay,
    StabilizeEffect,
    Timeline,
    TimelineError,
    VideoEffects,
    build_concat_filter,
    build_ffmpeg_concat_command,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _clip(render_id, path, **kwargs):
    defaults = {"total_frames": 48, "fps": 24.0}
    defaults.update(kwargs)
    return Clip(render_id=render_id, path=path, **defaults)


def test_per_clip_video_effects_and_overlays_filter_graph(tmp_path):
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"png")
    cube = tmp_path / "look.cube"
    cube.write_text("LUT_3D_SIZE 2\n", encoding="utf8")
    a = _clip(
        "a",
        r"D:\TelaStudio\clips\a.mp4",
        video_effects=VideoEffects(brightness=0.1, contrast=1.2),
        overlays=(
            Overlay(
                kind="watermark",
                path=str(logo),
                position="top_right",
                margin_px=12,
                opacity=0.5,
                start_sec=0.25,
                end_sec=0.75,
            ),
        ),
    )
    b = _clip(
        "b",
        r"D:\TelaStudio\clips\b.mp4",
        video_effects=VideoEffects(
            sharpen=0.4,
            lut=LutEffect(path=str(cube), intensity=0.5),
        ),
        overlays=(
            Overlay(
                kind="watermark",
                path=str(logo),
                position="bottom_left",
                start_sec=0.5,
            ),
        ),
    )
    timeline = Timeline(clips=(a, b), fps=24.0)
    assert Timeline.from_dict(timeline.to_dict()) == timeline
    graph = build_concat_filter(timeline)
    parts = graph.split(";")
    a_parts = [part for part in parts if part.startswith("[0:v]")]
    b_parts = [part for part in parts if part.startswith("[1:v]")]
    assert any("eq=contrast=1.2:brightness=0.1" in part for part in a_parts)
    assert any("unsharp=5:5:0.4:5:5:0" in part for part in b_parts)
    assert all("eq=contrast=1.2" not in part for part in b_parts)
    # Per-clip partial LUT splits only that clip's branch.
    assert any("[vpre1]split[vl1a][vl1b]" in part for part in parts)
    assert any("blend=all_mode=normal:all_opacity=0.5[vfx1]" in part for part in parts)
    assert "blend=all_mode=normal:all_opacity=0.5[vfx0]" not in graph
    # Per-clip overlays are translated to timeline time using clip placement:
    # a: 0..2s -> 0.25..0.75s ; b: 2..4s + 0.5s -> 2.5..4.0s.
    assert "overlay=x=W-w-12:y=12:enable='between(t,0.25,0.75)'" in graph
    assert "overlay=x=24:y=H-h-24:enable='between(t,2.5,4)'" in graph
    assert graph.count("scale2ref=") == 2
    # Global effects block is untouched (overlays come from the concat base).
    assert "[vcat]format=yuv420p[vfx]" in graph

    argv = build_ffmpeg_concat_command(
        timeline, str(tmp_path / "out.mp4"), allowed_roots=(str(tmp_path),)
    )
    inputs = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-i"]
    assert inputs == [a.path, b.path, str(logo), str(logo)]


def test_cut_api_per_clip_effects_plan_summary_and_validation(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    seed_render(dclient, "r2", path=make_file(dclient, "clips/r2.mp4"))
    logo = make_file(dclient, "assets/logo.png", "png-bytes")
    cube = make_file(dclient, "luts/look.cube", "LUT_3D_SIZE 2")
    cut = create_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {"brightness": 0.05, "contrast": 1.1},
                "overlays": [
                    {
                        "kind": "watermark",
                        "path": logo,
                        "position": "top_left",
                        "start_sec": 0.25,
                        "end_sec": 1.0,
                    }
                ],
            },
            {
                "render_id": "r2",
                "total_frames": 48,
                "video_effects": {
                    "sharpen": 0.25,
                    "lut": {"path": cube, "intensity": 0.5},
                },
            },
        ],
    )
    clip_effects = cut["timeline"]["clips"]["r1"]["video_effects"]
    assert clip_effects["brightness"] == 0.05
    assert clip_effects["contrast"] == 1.1
    assert cut["timeline"]["clips"]["r1"]["overlays"][0]["path"] == logo
    assert cut["timeline"]["clips"]["r2"]["video_effects"]["sharpen"] == 0.25
    assert cut["timeline"]["clips"]["r2"]["video_effects"]["lut"]["path"] == cube
    approved = approve_cut(dclient, cut["id"], cut["version"])
    assert approved["status"] == "frozen"

    plan = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert plan.status_code == 200, plan.text
    body = plan.json()
    effects = body["effects"]
    assert effects["clip_video_effects"]["r1"]["contrast"] == 1.1
    assert effects["clip_video_effects"]["r2"]["sharpen"] == 0.25
    assert effects["clip_overlays"]["r1"][0]["path"] == logo
    assert effects["clip_overlays"].get("r2") is None
    assert len(effects["effective_overlays"]) == 1
    assert effects["effective_overlays"][0]["start_sec"] == 0.25
    assert effects["effective_overlays"][0]["end_sec"] == 1.0
    # Global overlays/video_effects stay null/empty.
    assert effects["overlays"] == []
    assert effects["video_effects"] is None
    graph = body["plan"]["filter_complex"]
    assert "eq=contrast=1.1:brightness=0.05:saturation=1:gamma=1" in graph
    assert "unsharp=5:5:0.25:5:5:0" in graph
    assert "overlay=x=24:y=24:enable='between(t,0.25,1)'" in graph
    assert body["timeline"]["clips"][0]["video_effects"]["contrast"] == 1.1

    # Invalid per-clip paths / windows are rejected on approve.
    outside = str(dclient.tmp_path.parent / "outside.cube")
    bad_lut = create_cut(
        dclient,
        ("r1",),
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {"lut": {"path": outside}},
            }
        ],
    )
    rejected = dclient.post(
        f"{BASE}/cuts/{bad_lut['id']}/approve",
        json={"expected_version": bad_lut["version"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "invalid_path"
    bad_window = create_cut(
        dclient,
        ("r1",),
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "overlays": [
                    {"kind": "watermark", "path": logo, "start_sec": 9.0}
                ],
            }
        ],
    )
    rejected_window = dclient.post(
        f"{BASE}/cuts/{bad_window['id']}/approve",
        json={"expected_version": bad_window["version"]},
    )
    assert rejected_window.status_code == 422
    assert rejected_window.json()["code"] == "invalid_timeline"


def test_per_clip_effects_preflight_missing_overlay_and_export_semantics(dclient):
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner()
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    missing = str(dclient.tmp_path / "assets" / "missing_logo.png")
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {"brightness": 0.1},
                "overlays": [{"kind": "watermark", "path": missing}],
            }
        ],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    assert body["execution"]["status"] == "unavailable"
    assert body["execution"]["reasons"][0]["code"] == "overlay_missing"
    assert body["execution"]["reasons"][0]["path"] == missing
    assert body["execution"]["probes"]["overlays"][0]["path"] == missing

    # resolve-export truthfully falls back to approximate hard-cut 1x.
    export = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert export.status_code == 200, export.text
    exported = export.json()
    assert exported["export_layout"] == "approximate_hard_cut_1x"
    assert "clip_video_effects" in exported["effects_not_exported"]
    assert "clip_overlays" in exported["effects_not_exported"]
    assert "clip_video_effects" in exported["warning"]
    main_clip = next(
        entry
        for entry in exported["timeline"]["clips"]
        if entry.get("name") == "r1"
    )
    assert main_clip["video_effects"]["brightness"] == 0.1
    assert main_clip["overlays"][0]["path"] == missing

    # A plain cut still exports as source_hard_cut with no effects_not_exported.
    seed_render(dclient, "r2", path=make_file(dclient, "clips/r2.mp4"))
    plain = create_approved_cut(dclient, ("r2",), tracks=[])
    plain_export = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert plain_export.status_code == 200
    assert plain_export.json()["export_layout"] == "source_hard_cut"
    assert plain_export.json()["effects_not_exported"] == []
    assert plain["status"] == "frozen"


def _make_png(client, name: str = "assets/logo.png") -> str:
    ffmpeg, _ = require_ffmpeg(client.tmp_path)
    target = Path(client.tmp_path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:size=32x32:rate=24",
            "-frames:v",
            "1",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return str(target)


def test_assemble_real_ffmpeg_per_clip_effects(dclient):
    require_ffmpeg(dclient.tmp_path)
    r1 = make_clip(dclient, "clips/r1.mp4", seconds=1.0, size="160x120")
    r2 = make_clip(dclient, "clips/r2.mp4", seconds=1.0, size="160x120", freq=660)
    seed_render(dclient, "r1", path=r1)
    seed_render(dclient, "r2", path=r2)
    logo = _make_png(dclient)
    cut = create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 24,
                "video_effects": {"brightness": 0.1, "contrast": 1.2},
                "overlays": [
                    {
                        "kind": "watermark",
                        "path": logo,
                        "position": "top_right",
                        "width_pct": 0.2,
                        "margin_px": 8,
                        "opacity": 0.8,
                        "start_sec": 0.2,
                        "end_sec": 0.8,
                    }
                ],
            },
            {
                "render_id": "r2",
                "total_frames": 24,
                "video_effects": {"saturation": 1.3, "sharpen": 0.2},
            },
        ],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True, body.get("execution")
    assert body["execution"]["verification"]["ok"] is True
    probe = probe_media(body["output"]["path"])
    assert probe["ok"] and probe["has_video"] and probe["has_audio"]
    assert abs((probe["frame_count"] or 0) - 48) <= 2
    manifest = json.loads(Path(body["output"]["manifest_path"]).read_text(encoding="utf8"))
    assert manifest["effects"]["clip_video_effects"]["r1"]["contrast"] == 1.2
    assert manifest["effects"]["clip_video_effects"]["r2"]["saturation"] == 1.3
    assert manifest["effects"]["clip_overlays"]["r1"][0]["path"] == logo
    assert manifest["timeline"]["clips"][0]["overlays"][0]["start_sec"] == 0.2
    assert manifest["effects"]["effective_overlays"][0]["start_sec"] == 0.2
    assert manifest["effects"]["effective_overlays"][0]["end_sec"] == 0.8


def test_clip_stabilize_is_rejected_explicitly(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    with pytest.raises(TimelineError):
        _clip(
            "r1",
            r"D:\TelaStudio\clips\r1.mp4",
            video_effects=VideoEffects(
                sharpen=0.2, stabilize=StabilizeEffect(shakiness=5)
            ),
        )
    cut = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {
                    "sharpen": 0.2,
                    "stabilize": {"shakiness": 5, "accuracy": 9},
                },
            }
        ],
    )
    rejected = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve",
        json={"expected_version": cut["version"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "clip_stabilize_unsupported"
    assert rejected.json()["details"]["render_id"] == "r1"


def test_clip_lut_preflight_reports_missing_and_unavailable_filter(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    missing = str(dclient.tmp_path / "luts" / "missing.cube")
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {"lut": {"path": missing}},
            }
        ],
    )
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(frames=48, duration=2.0)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    reason = body["execution"]["reasons"][0]
    assert reason["code"] == "lut_missing"
    assert reason["render_id"] == "r1" and reason["scope"] == "clip"
    clip_probe = body["execution"]["probes"]["video_effects"]["clip_luts"]["r1"]
    assert clip_probe["exists"] is False
    assert clip_probe["scope"] == "clip"

    cube = make_file(dclient, "luts/look.cube", "LUT_3D_SIZE 2")
    cut2 = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "video_effects": {"lut": {"path": cube, "intensity": 0.5}},
            }
        ],
    )
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(
        frames=48, duration=2.0, has_lut3d=False
    )
    unavailable = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut2["id"], "execute": True},
    )
    assert unavailable.status_code == 200, unavailable.text
    body2 = unavailable.json()
    assert body2["executed"] is False
    reason2 = body2["execution"]["reasons"][0]
    assert reason2["code"] == "lut_filter_unavailable"
    assert reason2["render_id"] == "r1"
    assert (
        body2["execution"]["probes"]["video_effects"]["clip_luts"]["r1"][
            "filter_available"
        ]
        is False
    )
