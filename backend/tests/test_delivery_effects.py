"""Basic editing effects: transitions, speed, overlays (watermark/PiP), finishing."""

from __future__ import annotations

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
    SubtitleCue,
    Timeline,
    TimelineError,
    Transition,
    VideoEffects,
    build_concat_filter,
    build_ffmpeg_concat_command,
    build_stabilize_analysis_commands,
    retime_subtitles,
)

W_ROOT = r"D:\TelaStudio"


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _clip(render_id="c1", **kwargs):
    defaults = {
        "path": rf"{W_ROOT}\clips\{render_id}.mp4",
        "total_frames": 48,
        "fps": 24.0,
    }
    defaults.update(kwargs)
    return Clip(render_id=render_id, **defaults)


# ---------------------------------------------------------------------------
# Pure model / filter tests
# ---------------------------------------------------------------------------


def test_clip_speed_geometry_validation_and_roundtrip():
    clip = _clip(
        "c1",
        total_frames=294,
        trim_head_frames=24,
        fade_in_frames=6,
        fade_out_frames=12,
        speed=2.0,
        preserve_pitch=False,
    )
    assert clip.effective_frames == 270
    assert clip.duration_sec == pytest.approx(5.625)
    assert clip.fade_in_sec == pytest.approx(0.125)
    assert clip.fade_out_sec == pytest.approx(0.25)
    assert clip.output_frames == 135
    assert Clip.from_dict(clip.to_dict()) == clip
    assert clip.to_dict()["speed"] == 2.0
    assert clip.to_dict()["preserve_pitch"] is False

    for kwargs in (
        {"speed": 0.2},
        {"speed": 5.0},
        {"preserve_pitch": "yes"},
        {"speed": float("nan")},
    ):
        with pytest.raises(TimelineError):
            _clip("bad", **kwargs)
    # Speed changes must yield a whole number of output frames (keeps xfade
    # offsets and audio/video durations frame-aligned).
    with pytest.raises(TimelineError):
        _clip("bad", total_frames=25, speed=2.0)


def test_transition_model_timeline_overlap_and_validation():
    assert Transition("crossfade", 12).to_dict() == {
        "type": "fade",
        "duration_frames": 12,
    }
    assert Transition("wipe", 6).type == "wipeleft"
    assert Transition("cut", 12).duration_frames == 0
    with pytest.raises(TimelineError):
        Transition("bogus", 12)
    with pytest.raises(TimelineError):
        Transition("fade", 0)

    a = _clip("a", total_frames=96)  # 4s
    b = _clip("b", total_frames=96)
    timeline = Timeline(
        clips=(a, b),
        fps=24.0,
        transitions=(Transition("fade", 12),),
    )
    placements = timeline.placements()
    assert placements[0].start_sec == pytest.approx(0.0)
    assert placements[0].end_sec == pytest.approx(4.0)
    assert placements[1].start_sec == pytest.approx(3.5)
    assert placements[1].end_sec == pytest.approx(7.5)
    assert timeline.total_duration_sec == pytest.approx(7.5)
    assert timeline.total_frames == 96 + 96 - 12
    assert Timeline.from_dict(timeline.to_dict()) == timeline

    # Missing boundaries are padded with hard cuts.
    three = Timeline(
        clips=(a, b, _clip("c", total_frames=48)),
        transitions=(Transition("fade", 6),),
    )
    assert [t.type for t in three.transitions] == ["fade", "cut"]
    assert three.total_duration_sec == pytest.approx(4 + 4 + 2 - 0.25)

    with pytest.raises(TimelineError):
        Timeline(clips=(a, b), transitions=(Transition("fade", 120),))
    with pytest.raises(TimelineError):
        Timeline(
            clips=(a, b),
            transitions=(Transition("fade", 6), Transition("fade", 6)),
        )
    # Incoming + outgoing overlaps cannot consume a middle clip.
    short = _clip("short", total_frames=10)  # 0.417s < 6 + 6 frames of overlap
    with pytest.raises(TimelineError):
        Timeline(
            clips=(a, short, b),
            transitions=(Transition("fade", 6), Transition("fade", 6)),
        )


def test_concat_filter_transitions_speed_overlay_and_finishing(tmp_path):
    a = _clip("a", total_frames=48, speed=2.0)  # 1s after speed
    b = _clip("b", total_frames=48)  # 2s
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"png")
    timeline = Timeline(
        clips=(a, b),
        fps=24.0,
        transitions=(Transition("wipeleft", 12),),  # 0.5s
        overlays=(
            Overlay(
                kind="watermark",
                path=str(logo),
                position="top_right",
                width_pct=0.15,
                margin_px=16,
                opacity=0.8,
            ),
        ),
        video_effects=VideoEffects(sharpen=0.5, contrast=1.1, brightness=0.02),
    )
    graph = build_concat_filter(timeline)
    # r1 speed 2x -> setpts / fps / atempo.
    assert "setpts=PTS/2" in graph
    assert "atempo=2" in graph
    # xfade offset = current duration (1s) - transition (0.5s).
    assert "xfade=transition=wipeleft:duration=0.5:offset=0.5" in graph
    assert "acrossfade=d=0.5:c1=tri:c2=tri" in graph
    assert "eq=contrast=1.1:brightness=0.02:saturation=1:gamma=1" in graph
    assert "unsharp=5:5:0.5:5:5:0" in graph
    assert "[2:v]trim=duration=2.5" in graph
    assert "scale2ref=w=main_w*0.15:h=-2" in graph
    assert "colorchannelmixer=aa=0.8" in graph
    assert "overlay=x=W-w-16:y=16:enable='between(t,0,2.5)'[vout]" in graph
    assert graph.rstrip().endswith("aresample=48000[aout]")
    assert "loudnorm=I=-16:TP=-1:LRA=11" in graph

    argv = build_ffmpeg_concat_command(
        timeline, str(tmp_path / "out.mp4"), allowed_roots=(str(tmp_path),)
    )
    input_positions = [i for i, arg in enumerate(argv) if arg == "-i"]
    assert [argv[i + 1] for i in input_positions] == [a.path, b.path, str(logo)]
    assert "-loop" in argv[: input_positions[2]]
    assert argv[-1] == str(tmp_path / "out.mp4")


def test_speed_pitch_modes_and_silent_audio():
    # 0.25x pitch-preserving uses two atempo 0.5 stages.
    slow = Timeline(clips=(_clip("s", total_frames=48, speed=0.25),))
    graph = build_concat_filter(slow)
    assert "setpts=PTS/0.25" in graph
    assert graph.count("atempo=0.5") == 2
    assert "fps=24" in graph

    # 2x without pitch preservation shifts pitch via asetrate + resample.
    pitched = Timeline(
        clips=(_clip("p", total_frames=48, speed=2.0, preserve_pitch=False),)
    )
    graph2 = build_concat_filter(pitched)
    assert "asetpts=PTS-STARTPTS,aresample=48000,asetrate=96000,aresample=48000" in graph2
    assert "asetrate=96000" in graph2
    assert "aresample=48000" in graph2
    assert "atempo" not in graph2

    # Silent clip still produces a silence lane of the speed-adjusted duration.
    silent = Timeline(
        clips=(_clip("q", total_frames=48, speed=2.0, has_audio=False),)
    )
    graph3 = build_concat_filter(silent)
    assert "anullsrc=r=48000:cl=stereo,atrim=start=0:end=1" in graph3


def test_pip_overlay_positions_and_validation(tmp_path):
    pip_path = tmp_path / "pip.mp4"
    pip_path.write_bytes(b"mp4")
    overlay = Overlay(
        kind="pip",
        path=str(pip_path),
        position="bottom_left",
        width_pct=0.25,
        margin_px=12,
        opacity=0.5,
        start_sec=1.0,
        end_sec=2.0,
    )
    timeline = Timeline(clips=(_clip("a", total_frames=96),), overlays=(overlay,))
    graph = build_concat_filter(timeline)
    assert "setpts=PTS+1/TB" in graph
    assert "colorchannelmixer=aa=0.5" in graph
    assert "overlay=x=12:y=H-h-12:enable='between(t,1,2)'[vout]" in graph
    argv = build_ffmpeg_concat_command(
        timeline, str(tmp_path / "o.mp4"), allowed_roots=(str(tmp_path),)
    )
    assert "-loop" not in argv

    for kwargs in (
        {"kind": "sticker"},
        {"position": "middle"},
        {"width_pct": 0.0},
        {"width_pct": 1.5},
        {"opacity": 1.5},
        {"start_sec": -1.0},
        {"start_sec": 2.0, "end_sec": 2.0},
        {"margin_px": -1},
    ):
        base = {"kind": "watermark", "path": str(pip_path)}
        base.update(kwargs)
        with pytest.raises(TimelineError):
            Overlay(**base)
    with pytest.raises(TimelineError):
        Overlay(kind="watermark", path="")


def test_video_effects_validation_and_filter():
    assert VideoEffects().is_noop
    assert VideoEffects().filter_str() == ""
    effects = VideoEffects(sharpen=0.4, saturation=1.2)
    assert effects.filter_str() == (
        "eq=contrast=1:brightness=0:saturation=1.2:gamma=1,"
        "unsharp=5:5:0.4:5:5:0"
    )
    assert VideoEffects.from_dict(effects.to_dict()) == effects
    for kwargs in (
        {"sharpen": 2.0},
        {"brightness": 2.0},
        {"contrast": 0.0},
        {"saturation": 4.0},
        {"gamma": 0.0},
    ):
        with pytest.raises(TimelineError):
            VideoEffects(**kwargs)


def test_subtitle_retime_with_speed_and_transition():
    a = _clip("a", total_frames=96, speed=2.0)  # 4s source -> 2s output
    b = _clip("b", total_frames=96)  # 4s:
    timeline = Timeline(
        clips=(a, b),
        fps=24.0,
        transitions=(Transition("fade", 12),),  # 0.5s overlap
    )
    cues = [
        SubtitleCue(
            index=0, start_sec=2.0, end_sec=4.0, text="A", segment_id="a"
        ),
        SubtitleCue(
            index=1, start_sec=0.0, end_sec=1.0, text="B", segment_id="b"
        ),
    ]
    retimed = retime_subtitles(cues, timeline)
    by_text = {cue.text: cue for cue in retimed}
    # A at source 2..4s -> output 1..2s (2x speed).
    assert by_text["A"].start_sec == pytest.approx(1.0)
    assert by_text["A"].end_sec == pytest.approx(2.0)
    # B starts after A at 2s - 0.5s overlap = 1.5s.
    assert by_text["B"].start_sec == pytest.approx(1.5)
    assert by_text["B"].end_sec == pytest.approx(2.5)


# ---------------------------------------------------------------------------
# API plan / validation tests
# ---------------------------------------------------------------------------


def test_cut_api_effects_plan_and_validation(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    seed_render(dclient, "r2", path=make_file(dclient, "clips/r2.mp4"))
    logo = make_file(dclient, "assets/logo.png", "png-bytes")
    cut = create_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 96, "speed": 2.0},
            {"render_id": "r2", "total_frames": 96, "preserve_pitch": True},
        ],
        transitions=[{"type": "crossfade", "duration_frames": 12}],
        overlays=[
            {
                "kind": "watermark",
                "path": logo,
                "position": "bottom_right",
                "width_pct": 0.12,
                "opacity": 0.9,
                "start_sec": 0.0,
                "end_sec": 2.0,
            }
        ],
        video_effects={"sharpen": 0.3, "contrast": 1.05},
    )
    assert cut["timeline"]["transitions"] == [
        {"type": "crossfade", "duration_frames": 12}
    ]
    approved = approve_cut(dclient, cut["id"], cut["version"])
    assert approved["status"] == "frozen"

    plan = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert plan.status_code == 200, plan.text
    body = plan.json()
    assert body["executed"] is False
    assert body["effects"]["transitions"][0]["type"] == "fade"
    assert body["effects"]["transitions"][0]["duration_sec"] == pytest.approx(0.5)
    assert body["effects"]["overlays"][0]["path"] == logo
    assert body["effects"]["clip_speeds"]["r1"]["speed"] == 2.0
    graph = body["plan"]["filter_complex"]
    assert "xfade=transition=fade:duration=0.5:offset=1.5" in graph
    assert "setpts=PTS/2" in graph and "atempo=2" in graph
    assert "unsharp=5:5:0.3:5:5:0" in graph
    assert "overlay=x=W-w-24:y=H-h-24" in graph
    assert "trim_start" not in graph
    assert body["plan"]["expected_duration_sec"] == pytest.approx(5.5)
    assert body["plan"]["expected_frames"] == 132
    argv = body["plan"]["commands"][0]
    assert "-loop" in argv and logo in argv

    # Invalid transition type is rejected when the cut is approved.
    bad = create_cut(
        dclient,
        ("r1", "r2"),
        transitions=[{"type": "bogus", "duration_frames": 12}],
    )
    rejected = dclient.post(
        f"{BASE}/cuts/{bad['id']}/approve",
        json={"expected_version": bad["version"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "invalid_timeline"

    # Speed outside [0.25, 4] fails request validation.
    too_fast = dclient.post(
        f"{BASE}/episodes/{EP}/cuts",
        json={
            "render_ids": ["r1"],
            "clips": [{"render_id": "r1", "speed": 8.0}],
        },
    )
    assert too_fast.status_code == 422


def test_assemble_missing_overlay_is_reported_before_ffmpeg(dclient):
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner()
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    missing = str(dclient.tmp_path / "assets" / "missing_logo.png")
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 48}],
        overlays=[{"kind": "watermark", "path": missing}],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    assert body["execution"]["status"] == "unavailable"
    reasons = body["execution"]["reasons"]
    assert reasons[0]["code"] == "overlay_missing"
    assert reasons[0]["path"] == missing
    assert body["execution"]["probes"]["overlays"][0]["exists"] is False

    strict = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert strict.status_code == 422, strict.text
    assert strict.json()["code"] == "assemble_preflight_failed"
    assert strict.json()["details"]["reasons"][0]["code"] == "overlay_missing"


def test_overlay_validation_rejects_outside_root_and_out_of_window(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    outside = str(dclient.tmp_path.parent / "outside_logo.png")
    cut = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        overlays=[{"kind": "watermark", "path": outside}],
    )
    rejected = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve",
        json={"expected_version": cut["version"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "invalid_path"

    inside = make_file(dclient, "assets/logo.png", "png")
    outside_window = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        overlays=[{"kind": "watermark", "path": inside, "start_sec": 5.0}],
    )
    bad_window = dclient.post(
        f"{BASE}/cuts/{outside_window['id']}/approve",
        json={"expected_version": outside_window["version"]},
    )
    assert bad_window.status_code == 422, bad_window.text
    assert bad_window.json()["code"] == "invalid_timeline"

    off_frame = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        overlays=[
            {"kind": "watermark", "path": inside, "x_px": 2000, "y_px": 10}
        ],
    )
    bad_xy = dclient.post(
        f"{BASE}/cuts/{off_frame['id']}/approve",
        json={"expected_version": off_frame["version"]},
    )
    assert bad_xy.status_code == 422, bad_xy.text
    assert bad_xy.json()["code"] == "invalid_timeline"


# ---------------------------------------------------------------------------
# Real ffmpeg integration test
# ---------------------------------------------------------------------------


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


def test_assemble_real_ffmpeg_transition_speed_overlay_and_effects(dclient):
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
            {"render_id": "r1", "total_frames": 24, "speed": 2.0},
            {"render_id": "r2", "total_frames": 24},
        ],
        transitions=[{"type": "fade", "duration_frames": 6}],
        overlays=[
            {
                "kind": "watermark",
                "path": logo,
                "position": "top_right",
                "width_pct": 0.2,
                "margin_px": 8,
                "opacity": 0.8,
            },
            {
                "kind": "pip",
                "path": r2,
                "position": "bottom_left",
                "width_pct": 0.25,
                "margin_px": 8,
            },
        ],
        video_effects={"sharpen": 0.3, "contrast": 1.05, "saturation": 1.1},
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True, body.get("execution")
    assert body["status"] == "succeeded"
    assert body["execution"]["verification"]["ok"] is True
    # r1 24 frames @2x = 0.5s, r2 = 1s, transition 6 frames = 0.25s -> 1.25s
    assert body["plan"]["expected_duration_sec"] == pytest.approx(1.25)
    probe = probe_media(body["output"]["path"])
    assert probe["ok"] and probe["has_video"] and probe["has_audio"]
    assert probe["video"]["width"] == 160
    assert probe["video"]["height"] == 120
    assert probe["duration_sec"] == pytest.approx(1.25, abs=0.3)
    assert abs((probe["frame_count"] or 0) - 30) <= 2
    manifest = Path(body["output"]["manifest_path"]).read_text(encoding="utf8")
    assert '"transitions"' in manifest and '"overlays"' in manifest


def test_assemble_real_ffmpeg_speed_pitch_shift_44k_audio_sync(dclient):
    """P1-1: 44.1k source + preserve_pitch=false must keep audio/video aligned."""

    require_ffmpeg(dclient.tmp_path)
    ffmpeg, _ = require_ffmpeg(dclient.tmp_path)
    target = Path(dclient.tmp_path) / "clips" / "r1_44k.mp4"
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
            "testsrc=size=160x120:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    seed_render(dclient, "r1", path=str(target))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[
            {
                "render_id": "r1",
                "total_frames": 48,
                "speed": 2.0,
                "preserve_pitch": False,
            }
        ],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True, body.get("execution")
    graph = body["plan"]["filter_complex"]
    assert "asetpts=PTS-STARTPTS,aresample=48000,asetrate=96000,aresample=48000" in graph
    probe = probe_media(body["output"]["path"])
    assert probe["ok"]
    video_duration = probe["video"]["duration_sec"] or probe["duration_sec"]
    audio_duration = probe["audio"]["duration_sec"] or probe["duration_sec"]
    assert video_duration == pytest.approx(1.0, abs=0.1)
    assert audio_duration == pytest.approx(1.0, abs=0.1)
    assert abs(video_duration - audio_duration) <= 0.06


def test_overlay_audio_only_file_fails_preflight(dclient):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4", seconds=1.0)
    wav = str(Path(dclient.tmp_path) / "assets" / "tone.wav")
    Path(wav).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            require_ffmpeg(dclient.tmp_path)[0],
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:a",
            "pcm_s16le",
            wav,
        ],
        check=True,
    )
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        overlays=[{"kind": "watermark", "path": wav}],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    reasons = body["execution"]["reasons"]
    assert reasons[0]["code"] == "overlay_not_decodable"
    assert "no_video_stream" in reasons[0]["reasons"]


# ---------------------------------------------------------------------------
# vid.stab stabilisation + 3D LUT (video_effects.stabilize / video_effects.lut)
# ---------------------------------------------------------------------------


def _write_cube(path: Path) -> str:
    lines = ["LUT_3D_SIZE 2"]
    for b in (0, 1):
        for g in (0, 1):
            for r in (0, 1):
                lines.append(f"{b} {g} {r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    return str(path)


def _esc(path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def test_stabilize_and_lut_model_validation_and_filters(tmp_path):
    stab = StabilizeEffect(
        shakiness=7,
        accuracy=9,
        stepsize=4,
        mincontrast=0.4,
        smoothing=20,
        optzoom=2,
        zoom=5,
        crop="black",
        maxshift=48,
        maxangle=0.05,
        interpol="bicubic",
    )
    assert StabilizeEffect.from_dict(stab.to_dict()) == stab
    trf = tmp_path / "pass one.trf"
    detect = stab.detect_filter(str(trf))
    assert detect.startswith(
        "vidstabdetect=shakiness=7:accuracy=9:stepsize=4:mincontrast=0.4"
    )
    assert f"result='{_esc(trf)}'" in detect and ":show=0" in detect
    transform = stab.transform_filter(str(trf))
    assert transform.startswith(f"vidstabtransform=input='{_esc(trf)}'")
    assert (
        "smoothing=20:optzoom=2:zoom=5:crop=black:interpol=bicubic"
        ":maxshift=48:maxangle=0.05"
    ) in transform

    for kwargs in (
        {"shakiness": 0},
        {"shakiness": 11},
        {"accuracy": 16},
        {"stepsize": 0},
        {"mincontrast": 1.5},
        {"smoothing": -1},
        {"optzoom": 3},
        {"zoom": 101},
        {"crop": "fill"},
        {"maxshift": 0},
        {"maxangle": -0.1},
        {"interpol": "lanczos"},
    ):
        with pytest.raises(TimelineError):
            StabilizeEffect(**kwargs)

    cube = _write_cube(tmp_path / "looks" / "teal-orange.cube")
    lut = LutEffect(path=cube, interp="trilinear", intensity=0.5)
    assert LutEffect.from_dict(lut.to_dict()) == lut
    assert lut.filter_str() == f"lut3d=file='{_esc(cube)}':interp=trilinear"
    for kwargs in (
        {"path": str(tmp_path / "looks" / "teal.cube.png")},
        {"path": ""},
        {"interp": "bicubic"},
        {"intensity": 0.0},
        {"intensity": 1.5},
    ):
        with pytest.raises(TimelineError):
            LutEffect(**kwargs)

    effects = VideoEffects(
        sharpen=0.2,
        stabilize=stab,
        lut=LutEffect(path=cube, intensity=1.0),
    )
    assert VideoEffects.from_dict(effects.to_dict()) == effects
    assert not effects.is_noop
    assert VideoEffects().is_noop
    # Full-strength LUT is a plain linear filter; partial strength is handled by the graph.
    assert effects.filter_str().endswith(
        f"lut3d=file='{_esc(cube)}':interp=tetrahedral"
    )
    partial = VideoEffects(sharpen=0.2, lut=lut)
    assert "lut3d" not in partial.filter_str()
    assert partial.base_filter_str() == "unsharp=5:5:0.2:5:5:0"


def test_stabilize_and_lut_filter_graph_and_analysis_commands(tmp_path):
    cube = _write_cube(tmp_path / "look.cube")
    a = Clip(
        render_id="a",
        path=str(tmp_path / "a.mp4"),
        total_frames=48,
        fps=24.0,
        trim_head_frames=6,
    )
    b = Clip(
        render_id="b",
        path=str(tmp_path / "b.mp4"),
        total_frames=48,
        fps=24.0,
    )
    timeline = Timeline(
        clips=(a, b),
        fps=24.0,
        transitions=(Transition("fade", 6),),
        video_effects=VideoEffects(
            sharpen=0.4,
            stabilize=StabilizeEffect(shakiness=8, smoothing=15, optzoom=2),
            lut=LutEffect(path=cube, interp="trilinear", intensity=0.5),
        ),
    )
    transforms = {
        "a": str(tmp_path / "a.trf"),
        "b": str(tmp_path / "b.trf"),
    }
    graph = build_concat_filter(timeline, stabilize_transforms=transforms)
    assert (
        f"vidstabtransform=input='{_esc(transforms['a'])}':smoothing=15:optzoom=2:"
        "zoom=0:crop=keep:interpol=bilinear"
    ) in graph
    assert "trim=start_frame=6:end_frame=48,setpts=PTS-STARTPTS,vidstabtransform=" in graph
    assert f"lut3d=file='{_esc(cube)}':interp=trilinear" in graph
    assert "[vprelut]split[vluta][vlutb]" in graph
    assert "[vluta][vlutlut]blend=all_mode=normal:all_opacity=0.5[vout]" in graph
    assert "xfade=transition=fade:duration=0.25:offset=" in graph

    # Transform files are mandatory when stabilization is configured.
    with pytest.raises(TimelineError):
        build_concat_filter(timeline)
    with pytest.raises(TimelineError):
        build_concat_filter(timeline, stabilize_transforms={"a": transforms["a"]})

    commands = build_stabilize_analysis_commands(
        timeline, transforms, allowed_roots=(str(tmp_path),)
    )
    assert len(commands) == 2
    first = commands[0]
    assert first[0] == "ffmpeg" and first[-3:] == ["-f", "null", "-"]
    vf = first[first.index("-vf") + 1]
    assert vf.startswith("trim=start_frame=6:end_frame=48,setpts=PTS-STARTPTS,vidstabdetect=")
    assert "shakiness=8:accuracy=15:stepsize=6:mincontrast=0.25" in vf
    assert f"result='{_esc(transforms['a'])}'" in vf
    assert commands[1][commands[1].index("-i") + 1] == str(tmp_path / "b.mp4")

    argv = build_ffmpeg_concat_command(
        timeline,
        str(tmp_path / "out.mp4"),
        allowed_roots=(str(tmp_path),),
        stabilize_transforms=transforms,
    )
    assert argv[-1] == str(tmp_path / "out.mp4")
    # No stabilize -> no analysis commands.
    plain = Timeline(clips=(a,), fps=24.0)
    assert build_stabilize_analysis_commands(
        plain, {}, allowed_roots=(str(tmp_path),)
    ) == []


def test_runner_validates_lut_and_stabilize_filter_paths(tmp_path):
    import sys

    from app.delivery.ffmpeg_runner import FfmpegRunner, PathPolicyError

    runner = FfmpegRunner(tmp_path, ffmpeg=sys.executable, ffprobe=sys.executable)
    inside = tmp_path / "looks" / "inside.cube"
    outside = tmp_path.parent / "outside.cube"
    runner._validate_filter_paths(f"lut3d=file='{inside}':interp=tetrahedral")
    runner._validate_filter_paths(
        f"vidstabtransform=input='{tmp_path / 'a.trf'}':smoothing=10"
    )
    runner._validate_filter_paths(
        f"vidstabdetect=result='{tmp_path / 'a.trf'}':show=0"
    )
    with pytest.raises(PathPolicyError):
        runner._validate_filter_paths(f"lut3d=file='{outside}':interp=tetrahedral")
    with pytest.raises(PathPolicyError):
        runner._validate_filter_paths(f"vidstabtransform=input='{outside}':smoothing=10")
    with pytest.raises(PathPolicyError):
        runner._validate_filter_paths(f"vidstabdetect=result='{outside}':show=0")


def test_cut_api_stabilize_lut_plan_and_preflight(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cube = _write_cube(Path(dclient.tmp_path) / "luts" / "look.cube")
    cut = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 48}],
        video_effects={
            "sharpen": 0.2,
            "stabilize": {"shakiness": 7, "smoothing": 12, "optzoom": 2},
            "lut": {"path": cube, "interp": "trilinear", "intensity": 0.5},
        },
    )
    approved = approve_cut(dclient, cut["id"], cut["version"])
    assert approved["status"] == "frozen"

    plan = dclient.post(f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]})
    assert plan.status_code == 200, plan.text
    body = plan.json()
    assert body["executed"] is False
    effects = body["effects"]["video_effects"]
    assert effects["stabilize"]["shakiness"] == 7
    assert effects["stabilize"]["smoothing"] == 12
    assert effects["lut"]["path"] == cube
    assert effects["lut"]["intensity"] == 0.5
    assert body["stabilize"]["enabled"] is True
    assert list(body["stabilize"]["transforms"]) == ["r1"]
    assert len(body["plan"]["stabilize_commands"]) == 1
    analysis = body["plan"]["stabilize_commands"][0]
    assert "vidstabdetect" in analysis[analysis.index("-vf") + 1]
    assert len(body["plan"]["commands"]) == 2
    assert body["plan"]["commands"][0] == analysis
    concat_graph = body["plan"]["filter_complex"]
    assert "vidstabtransform=input='" in concat_graph
    assert "lut3d=file='" in concat_graph
    assert "blend=all_mode=normal:all_opacity=0.5" in concat_graph

    # Fake runner capabilities all true -> execute succeeds, running analysis first.
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(frames=48, duration=2.0)
    executed = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert executed.status_code == 200, executed.text
    exec_body = executed.json()
    assert exec_body["executed"] is True, exec_body.get("execution")
    recorded = dclient.app.state.ffmpeg_runner.commands
    assert any("vidstabdetect" in " ".join(cmd) for cmd in recorded)
    assert recorded[0][recorded[0].index("-vf") + 1].startswith("trim=")
    assert "vidstabdetect" in recorded[0][recorded[0].index("-vf") + 1]
    assert "vidstabtransform" in recorded[1][recorded[1].index("-filter_complex") + 1]
    assert exec_body["execution"]["probes"]["video_effects"]["stabilize"]["filters"] == {
        "vidstabdetect": True,
        "vidstabtransform": True,
    }

    # ffmpeg without libvidstab -> structured preflight failure (not silent).
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(has_vidstab=False)
    missing = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert missing.status_code == 200, missing.text
    missing_body = missing.json()
    assert missing_body["executed"] is False
    assert missing_body["execution"]["status"] == "unavailable"
    reasons = missing_body["execution"]["reasons"]
    stabilize_reason = next(
        reason
        for reason in reasons
        if reason["code"] == "stabilize_filter_unavailable"
    )
    assert stabilize_reason["missing_filters"] == [
        "vidstabdetect",
        "vidstabtransform",
    ]
    assert "libvidstab" in stabilize_reason["hint"]
    assert (
        missing_body["execution"]["probes"]["video_effects"]["stabilize"]["filters"]
        == {"vidstabdetect": False, "vidstabtransform": False}
    )
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert strict.status_code == 422, strict.text
    assert strict.json()["code"] == "assemble_preflight_failed"
    assert strict.json()["details"]["reasons"][0]["code"] == "stabilize_filter_unavailable"

    # ffmpeg without lut3d -> lut_filter_unavailable.
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(has_lut3d=False)
    no_lut3d = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert no_lut3d.status_code == 200, no_lut3d.text
    codes = [r["code"] for r in no_lut3d.json()["execution"]["reasons"]]
    assert "lut_filter_unavailable" in codes


def test_cut_api_lut_path_policy_and_missing_file(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    outside = str(dclient.tmp_path.parent / "outside.cube")
    _write_cube(Path(outside))
    outside_cut = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        video_effects={"lut": {"path": outside}},
    )
    rejected = dclient.post(
        f"{BASE}/cuts/{outside_cut['id']}/approve",
        json={"expected_version": outside_cut["version"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "invalid_path"

    # Non-.cube extension is rejected when the timeline is validated.
    png = make_file(dclient, "luts/look.png", "not a cube")
    bad_ext = create_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        video_effects={"lut": {"path": png}},
    )
    bad_ext_resp = dclient.post(
        f"{BASE}/cuts/{bad_ext['id']}/approve",
        json={"expected_version": bad_ext["version"]},
    )
    assert bad_ext_resp.status_code == 422, bad_ext_resp.text
    assert bad_ext_resp.json()["code"] == "invalid_timeline"
    assert ".cube" in bad_ext_resp.text

    # Stabilize option outside [1,10] fails Pydantic validation on cut create.
    bad_range = dclient.post(
        f"{BASE}/episodes/{EP}/cuts",
        json={
            "render_ids": ["r1"],
            "video_effects": {"stabilize": {"shakiness": 11}},
        },
    )
    assert bad_range.status_code == 422

    # Missing LUT file inside data_root passes cut validation but preflight reports it.
    missing = str(dclient.tmp_path / "luts" / "missing.cube")
    missing_cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 48}],
        video_effects={"lut": {"path": missing}},
    )
    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(frames=48, duration=2.0)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": missing_cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    assert body["execution"]["reasons"][0]["code"] == "lut_missing"
    assert body["execution"]["probes"]["video_effects"]["lut"]["exists"] is False


def test_assemble_real_ffmpeg_lut_intensity_blend(dclient):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4", seconds=1.0, size="160x120")
    seed_render(dclient, "r1", path=clip)
    cube = _write_cube(Path(dclient.tmp_path) / "luts" / "swap.cube")
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        video_effects={
            "sharpen": 0.2,
            "lut": {"path": cube, "interp": "trilinear", "intensity": 0.5},
        },
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True, body.get("execution")
    graph = body["plan"]["filter_complex"]
    assert f"lut3d=file='{_esc(cube)}':interp=trilinear" in graph
    assert "blend=all_mode=normal:all_opacity=0.5" in graph
    probe = probe_media(body["output"]["path"])
    assert probe["ok"] and probe["has_video"] and probe["has_audio"]
    assert probe["video"]["width"] == 160 and probe["video"]["height"] == 120
    assert probe["duration_sec"] == pytest.approx(1.0, abs=0.25)


def test_assemble_real_ffmpeg_stabilize_smoke_or_preflight(dclient):
    """Run a real two-pass stabilize when ffmpeg has libvidstab; otherwise the
    preflight must report ``stabilize_filter_unavailable`` clearly."""

    require_ffmpeg(dclient.tmp_path)
    from app.delivery.ffmpeg_runner import FfmpegRunner

    caps = FfmpegRunner(dclient.tmp_path).capabilities()
    clip = make_clip(dclient, "clips/r1.mp4", seconds=1.0, size="160x120")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[],
        clips=[{"render_id": "r1", "total_frames": 24}],
        video_effects={
            "stabilize": {
                "shakiness": 5,
                "accuracy": 9,
                "stepsize": 6,
                "smoothing": 10,
                "optzoom": 1,
            }
        },
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    if caps.get("has_vidstab"):
        assert body["executed"] is True, body.get("execution")
        trf = Path(body["stabilize"]["transforms"]["r1"])
        assert trf.is_file() and trf.stat().st_size > 0
        probe = probe_media(body["output"]["path"])
        assert probe["ok"] and probe["has_video"] and probe["has_audio"]
        assert abs((probe["frame_count"] or 0) - 24) <= 2
    else:
        assert body["executed"] is False
        reasons = body["execution"]["reasons"]
        reason = next(
            item for item in reasons if item["code"] == "stabilize_filter_unavailable"
        )
        assert "vidstabdetect" in reason["missing_filters"]
        assert "libvidstab" in reason["hint"]
        assert body["execution"]["probes"]["video_effects"]["stabilize"]["filters"]
