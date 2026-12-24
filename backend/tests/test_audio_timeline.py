"""Tests for backend.app.audio.timeline (models, ffmpeg builders, retime)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.audio.timeline import (  # noqa: E402
    AudioLaneInput,
    BookendTemplate,
    Clip,
    DuckingSettings,
    LoudnormSettings,
    PathPolicyError,
    SubtitleCue,
    Timeline,
    TimelineError,
    build_concat_filter,
    build_ffmpeg_concat_command,
    build_join_preview,
    build_lane_loudnorm_command,
    build_mix_command,
    build_mix_filter,
    ensure_output_path,
    is_path_within_roots,
    retime_subtitles,
    sentence_windows,
    validate_path_arg,
)

W_ROOT = r"D:\TelaStudio"


def _clip(render_id: str, **kwargs) -> Clip:
    kwargs.setdefault("path", rf"{W_ROOT}\projects\Ollie\clips\{render_id}.mp4")
    return Clip(render_id=render_id, **kwargs)


# ---------------------------------------------------------------------------
# Path safety / sandbox
# ---------------------------------------------------------------------------


def test_windows_path_sandbox():
    assert is_path_within_roots(rf"{W_ROOT}\projects\EP01\out\ep01.mp4") is True
    assert is_path_within_roots(rf"{W_ROOT}\projects\EP01\out\ep01.mp4", (W_ROOT,)) is True
    # Sibling prefix must not count as inside.
    assert is_path_within_roots(r"D:\TelaStudio2\out\ep01.mp4") is False
    # Traversal escapes.
    assert is_path_within_roots(rf"{W_ROOT}\..\Windows\x.mp4") is False
    # Other drive / C: drive is never allowed by default.
    assert is_path_within_roots(r"C:\Data\example\x.mp4") is False
    assert is_path_within_roots(r"D:\other\x.mp4") is False
    # Case-insensitive drive/root comparison.
    assert is_path_within_roots(r"d:\telastudio\out\x.mp4") is True
    # Relative path rejected.
    assert is_path_within_roots(r"projects\out\x.mp4") is False
    # Root itself / directory form rejected as an output file.
    with pytest.raises(PathPolicyError):
        ensure_output_path(W_ROOT)
    with pytest.raises(PathPolicyError):
        ensure_output_path(rf"{W_ROOT}\projects" + "\\")
    with pytest.raises(PathPolicyError):
        ensure_output_path(rf"{W_ROOT}\..\evil.mp4")


def test_posix_allowed_roots_override(tmp_path):
    allowed = (str(tmp_path),)
    good = tmp_path / "out" / "mix.mp4"
    assert is_path_within_roots(str(good), allowed) is True
    assert ensure_output_path(str(good), allowed) == str(good)
    sibling = tmp_path.parent / (tmp_path.name + "_evil") / "x.mp4"
    assert is_path_within_roots(str(sibling), allowed) is False
    with pytest.raises(PathPolicyError):
        ensure_output_path(str(sibling), allowed)
    with pytest.raises(PathPolicyError):
        ensure_output_path(str(tmp_path), allowed)
    with pytest.raises(PathPolicyError):
        ensure_output_path("relative.mp4", allowed)
    # Windows output rejected against a POSIX-only root.
    with pytest.raises(PathPolicyError):
        ensure_output_path(rf"{W_ROOT}\out.mp4", allowed)


def test_path_validation_rejects_control_chars_and_option_injection():
    for bad in ("", "   ", "-i", "bad\x00name.mp4", "line\nbreak.mp4", "tab\t.mp4", "x\x7f.mp4"):
        with pytest.raises(PathPolicyError):
            validate_path_arg(bad)
    # Shell metacharacters are allowed because argv lists never use a shell.
    tricky = rf"{W_ROOT}\projects\EP 01\剪辑; rm -rf $(whoami) & | `x`.mp4"
    assert validate_path_arg(tricky) == tricky
    assert ensure_output_path(tricky) == tricky
    # Chinese and spaces are fine.
    cn = rf"{W_ROOT}\projects\Ollie 系列\配音 第1集\混音 v2.mp4"
    assert ensure_output_path(cn) == cn


# ---------------------------------------------------------------------------
# Clip / Timeline model
# ---------------------------------------------------------------------------


def test_clip_geometry_with_trims_and_fades():
    clip = _clip(
        "clip01",
        total_frames=294,
        fps=24.0,
        trim_head_frames=24,
        trim_tail_frames=12,
        fade_in_frames=6,
        fade_out_frames=12,
    )
    assert clip.source_start_frame == 24
    assert clip.source_end_frame == 282
    assert clip.effective_frames == 258
    assert clip.source_start_sec == pytest.approx(1.0)
    assert clip.source_end_sec == pytest.approx(11.75)
    assert clip.duration_sec == pytest.approx(10.75)
    assert clip.fade_in_sec == pytest.approx(0.25)
    assert clip.fade_out_sec == pytest.approx(0.5)
    roundtrip = Clip.from_dict(clip.to_dict())
    assert roundtrip == clip


@pytest.mark.parametrize(
    "kwargs",
    [
        {"total_frames": 0},
        {"trim_head_frames": -1},
        {"trim_head_frames": 294, "trim_tail_frames": 0},
        {"trim_head_frames": 200, "trim_tail_frames": 94},
        {"fade_in_frames": 200, "fade_out_frames": 100, "trim_head_frames": 0, "trim_tail_frames": 0},
        {"fps": 0},
        {"fps": float("nan")},
        {"has_audio": "yes"},
        {"volume_db": 100},
    ],
)
def test_clip_validation_errors(kwargs):
    with pytest.raises(TimelineError):
        _clip("bad", **kwargs)


def test_timeline_placements_and_bookends():
    intro = BookendTemplate(kind="intro", path=rf"{W_ROOT}\templates\intro.mp4", duration_sec=1.0)
    outro = BookendTemplate(kind="outro", path=rf"{W_ROOT}\templates\outro.mp4", duration_sec=1.5)
    a = _clip("a", fps=24.0)
    b = _clip(
        "b",
        fps=24.0,
        total_frames=48,
        trim_head_frames=12,
        trim_tail_frames=12,
    )
    timeline = Timeline(clips=(a, b), fps=24.0, intro=intro, outro=outro)
    placements = timeline.placements()
    assert [p.render_id for p in placements] == ["a", "b"]
    assert placements[0].start_sec == pytest.approx(1.0)
    assert placements[0].end_sec == pytest.approx(13.25)
    assert placements[1].start_sec == pytest.approx(13.25)
    assert placements[1].end_sec == pytest.approx(14.25)  # 24 frames = 1s
    assert timeline.total_duration_sec == pytest.approx(15.75)
    assert timeline.total_frames == 294 + 24
    assert timeline.placement_for("b").index == 1
    assert timeline.placement_for("missing") is None
    restored = Timeline.from_dict(timeline.to_dict())
    assert restored == timeline


def test_timeline_validation_errors():
    a = _clip("dup")
    with pytest.raises(TimelineError):
        Timeline(clips=())
    with pytest.raises(TimelineError):
        Timeline(clips=(a, _clip("dup")))
    with pytest.raises(TimelineError):
        Timeline(clips=(_clip("x", fps=30.0),), fps=24.0)
    with pytest.raises(TimelineError):
        Timeline(clips=(a,), intro=BookendTemplate("outro", rf"{W_ROOT}\x.mp4", 1.0))
    with pytest.raises(TimelineError):
        Timeline(clips=(a,), outro=BookendTemplate("intro", rf"{W_ROOT}\x.mp4", 1.0))
    with pytest.raises(TimelineError):
        BookendTemplate("middle", rf"{W_ROOT}\x.mp4", 1.0)
    with pytest.raises(TimelineError):
        BookendTemplate("intro", rf"{W_ROOT}\x.mp4", 0)
    with pytest.raises(TimelineError):
        BookendTemplate("intro", rf"{W_ROOT}\x.mp4", 1.0, fade_in_sec=0.8, fade_out_sec=0.5)


# ---------------------------------------------------------------------------
# Concat command / filter graph
# ---------------------------------------------------------------------------


def test_concat_command_argv_and_filter_content(tmp_path):
    c1 = _clip(
        "c1",
        trim_head_frames=24,
        trim_tail_frames=12,
        fade_in_frames=6,
        fade_out_frames=12,
    )
    c2 = _clip("c2", has_audio=False)
    timeline = Timeline(clips=(c1, c2), fps=24.0)
    out = tmp_path / "assemble.mp4"
    argv = build_ffmpeg_concat_command(timeline, str(out), allowed_roots=(str(tmp_path),))

    assert isinstance(argv, list)
    assert all(isinstance(arg, str) for arg in argv)
    assert argv[0] == "ffmpeg"
    assert argv[-1] == str(out)
    # Inputs in timeline order, each as a standalone argv item.
    input_positions = [i for i, arg in enumerate(argv) if arg == "-i"]
    assert [argv[i + 1] for i in input_positions] == [c1.path, c2.path]
    graph = argv[argv.index("-filter_complex") + 1]
    assert "trim=start_frame=24:end_frame=282" in graph
    assert "setpts=PTS-STARTPTS" in graph
    assert "fade=t=in:st=0:d=0.25" in graph
    assert "fade=t=out:st=10.25:d=0.5" in graph
    assert "atrim=start=1:end=11.75" in graph
    assert "afade=t=in:st=0:d=0.25" in graph
    assert "afade=t=out:st=10.25:d=0.5" in graph
    # Second clip has no audio -> silent lane generated.
    assert "anullsrc=r=48000:cl=stereo,atrim=start=0:end=12.25" in graph
    assert "concat=n=2:v=1:a=1[vcat][acat]" in graph
    assert "loudnorm=I=-16:TP=-1:LRA=11" in graph
    assert "aresample=48000" in graph
    # Output mapping/encoding args.
    assert ["-map", "[vout]", "-map", "[aout]"] == argv[
        argv.index("-map") : argv.index("-map") + 4
    ]
    assert argv[argv.index("-c:v") + 1] == "libx264"
    assert argv[argv.index("-c:a") + 1] == "aac"
    assert argv[argv.index("-ar") + 1] == "48000"
    assert "-movflags" in argv and "+faststart" in argv


def test_concat_filter_order_hard_cut_and_bookends():
    intro = BookendTemplate(
        kind="intro",
        path=rf"{W_ROOT}\t\intro 片頭.mp4",
        duration_sec=1.5,
        fade_out_sec=0.2,
    )
    outro = BookendTemplate(
        kind="outro",
        path=rf"{W_ROOT}\t\outro.mp4",
        duration_sec=1.0,
        has_audio=False,
    )
    timeline = Timeline(
        clips=(_clip("a"), _clip("b")),
        intro=intro,
        outro=outro,
    )
    graph = build_concat_filter(timeline)
    # Bookend inputs occupy index 0 (intro) and last (outro).
    assert graph.startswith("[0:v]trim=start=0:end=1.5")
    assert "fade=t=out:st=1.3:d=0.2" in graph
    assert "anullsrc=r=48000:cl=stereo,atrim=start=0:end=1" in graph
    assert "concat=n=4:v=1:a=1[vcat][acat]" in graph
    # Ordering inside the graph: trim -> setpts -> fade -> concat -> loudnorm.
    pos_trim = graph.index("trim=start_frame=0:end_frame=294")
    pos_setpts = graph.index("setpts=PTS-STARTPTS", pos_trim)
    pos_fade = graph.index("fade=t=", pos_setpts) if "fade=t=" in graph[pos_setpts:] else pos_setpts
    pos_concat = graph.index("concat=n=4")
    pos_loudnorm = graph.index("loudnorm=I=-16")
    assert pos_trim < pos_setpts <= pos_fade < pos_concat < pos_loudnorm
    assert graph.rstrip().endswith("aresample=48000[aout]")

    # Without loudnorm, the final chain still maps audio.
    graph_plain = build_concat_filter(timeline, apply_loudnorm=False)
    assert "loudnorm" not in graph_plain
    assert graph_plain.endswith("[acat]aresample=48000[aout]")


def test_concat_path_injection_is_inert(tmp_path):
    tricky_input = rf"{W_ROOT}\clips\鏡頭 1; rm -rf / & echo $(id).mp4"
    c1 = Clip(render_id="c1", path=tricky_input)
    c2 = _clip("c2")
    timeline = Timeline(clips=(c1, c2))
    out = tmp_path / "out; $(id).mp4"
    argv = build_ffmpeg_concat_command(
        timeline, str(out), allowed_roots=(str(tmp_path),)
    )
    assert tricky_input in argv
    assert argv.count(tricky_input) == 1
    assert argv[argv.index("-i") + 1] == tricky_input
    graph = argv[argv.index("-filter_complex") + 1]
    # No user path ever enters filter_complex.
    assert tricky_input not in graph
    assert "$(id)" not in graph
    assert "rm -rf" not in graph
    assert argv[-1] == str(out)


def test_concat_rejects_output_outside_allowed_roots(tmp_path):
    timeline = Timeline(clips=(_clip("c1"),))
    with pytest.raises(PathPolicyError):
        build_ffmpeg_concat_command(
            timeline, r"C:\Data\example\out\final.mp4", allowed_roots=(str(tmp_path),)
        )
    with pytest.raises(PathPolicyError):
        build_ffmpeg_concat_command(
            timeline, str(tmp_path / ".." / "escape.mp4"), allowed_roots=(str(tmp_path),)
        )


def test_concat_custom_loudnorm_and_extra_args(tmp_path):
    timeline = Timeline(clips=(_clip("c1"),))
    settings = LoudnormSettings(target_lufs=-15.0, true_peak_db=-1.5, lra=9.0)
    argv = build_ffmpeg_concat_command(
        timeline,
        str(tmp_path / "o.mp4"),
        allowed_roots=(str(tmp_path),),
        apply_loudnorm=True,
        master_loudnorm=settings,
        crf=20,
        video_codec="h264_videotoolbox",
        extra_output_args=("-metadata", "title=tela"),
    )
    graph = argv[argv.index("-filter_complex") + 1]
    assert "loudnorm=I=-15:TP=-1.5:LRA=9" in graph
    assert argv[argv.index("-crf") + 1] == "20"
    assert argv[argv.index("-c:v") + 1] == "h264_videotoolbox"
    assert argv[-3:] == ["-metadata", "title=tela", str(tmp_path / "o.mp4")]


# ---------------------------------------------------------------------------
# Join preview
# ---------------------------------------------------------------------------


def test_join_preview_window_and_plan(tmp_path):
    prev = _clip("prev", trim_head_frames=24, trim_tail_frames=24)  # 1s..11.25s
    nxt = _clip("next", fade_in_frames=12, fade_out_frames=12)
    preview = build_join_preview(prev, nxt)
    assert preview.prev_render_id == "prev"
    assert preview.next_render_id == "next"
    # Prev tail 2s ends at 11.25s -> start 9.25s; next head 0..2s.
    assert preview.prev_tail_start_sec == pytest.approx(9.25)
    assert preview.prev_tail_duration_sec == pytest.approx(2.0)
    assert preview.next_head_duration_sec == pytest.approx(2.0)
    assert preview.total_duration_sec == pytest.approx(4.0)
    assert preview.argv is None and preview.output_path is None
    graph = preview.filter_complex
    assert "trim=start=9.25:end=11.25" in graph
    assert "trim=start=0:end=2" in graph
    assert "afade=t=in:st=0:d=0.5" in graph  # next fade-in clipped to window
    assert "concat=n=2:v=1:a=1[vcat][acat]" in graph
    assert graph.endswith("[acat]aresample=48000[aout]")
    assert preview.to_dict()["filter_complex"] == graph

    out = tmp_path / "join_preview.mp4"
    with_out = preview.with_output(str(out), allowed_roots=(str(tmp_path),))
    assert with_out.argv is not None
    argv = list(with_out.argv)
    assert argv[0] == "ffmpeg"
    assert argv[-1] == str(out)
    assert argv.count("-i") == 2
    assert argv[argv.index("-i") + 1] == prev.path
    assert "join_preview.mp4" in argv[-1]
    # Repeated with_output keeps inputs.
    out2 = tmp_path / "join_preview2.mp4"
    again = with_out.with_output(str(out2), allowed_roots=(str(tmp_path),))
    assert list(again.argv)[-1] == str(out2)
    with pytest.raises(PathPolicyError):
        preview.with_output(r"C:\evil\preview.mp4", allowed_roots=(str(tmp_path),))


def test_join_preview_custom_window_and_short_clip():
    short = _clip("short", total_frames=48, trim_head_frames=6, trim_tail_frames=6)  # 1.5s
    nxt = _clip("nxt")
    preview = build_join_preview(short, nxt, window_sec=1.0)
    assert preview.prev_tail_start_sec == pytest.approx(0.75)
    assert preview.prev_tail_duration_sec == pytest.approx(1.0)
    assert preview.next_head_duration_sec == pytest.approx(1.0)
    assert preview.total_duration_sec == pytest.approx(2.0)
    assert "trim=start=0.75:end=1.75" in preview.filter_complex
    with pytest.raises(TimelineError):
        build_join_preview(short, nxt, window_sec=0)
    with pytest.raises(TimelineError):
        build_join_preview("nope", nxt)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Mix command / filter graph (timeline primitives)
# ---------------------------------------------------------------------------


def _lanes():
    return [
        AudioLaneInput("native", rf"{W_ROOT}\audio\native.wav"),
        AudioLaneInput("dialogue", rf"{W_ROOT}\audio\dialogue.wav", gain_db=-2.0, start_sec=0.5),
        AudioLaneInput("music", rf"{W_ROOT}\audio\music.wav", gain_db=-6.0),
        AudioLaneInput("sfx", rf"{W_ROOT}\audio\sfx.wav"),
    ]


def test_mix_filter_order_loudnorm_ducking_amix_master():
    graph = build_mix_filter(_lanes())
    # Per-lane loudnorm first (TP -1.5 headroom), then ducking, amix, master.
    assert graph.count("loudnorm=I=-16:TP=-1.5:LRA=11") == 4
    assert "loudnorm=I=-16:TP=-1:LRA=11" in graph
    assert "asplit=2[dlg_main][dlg_key0]" in graph
    assert "[l1]asplit=2" in graph  # dialogue is lane index 1
    assert "[l2][dlg_key0]sidechaincompress=threshold=0.05:ratio=8:attack=5:release=250" in graph
    assert "amix=inputs=4:duration=longest:dropout_transition=0:normalize=0[mixed]" in graph
    assert "[dlg_main]" in graph
    assert "[duck_m2]" in graph
    # Lane 1 adelay + volume, lane 2 volume.
    assert "[1:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,volume=-2dB,adelay=delays=500:all=1[l1]" in graph
    assert "[2:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,volume=-6dB[l2]" in graph
    # Ordering: all lane loudnorms -> sidechain -> amix -> final loudnorm.
    parts = graph.split(";")
    last_lane = max(i for i, p in enumerate(parts) if p.startswith("[") and "loudnorm=I=-16:TP=-1.5" in p)
    sidechain_idx = next(i for i, p in enumerate(parts) if "sidechaincompress" in p)
    amix_idx = next(i for i, p in enumerate(parts) if "amix=" in p)
    master_idx = next(
        i for i, p in enumerate(parts) if "[mixed]loudnorm=I=-16:TP=-1:LRA=11,aresample=48000[aout]" in p
    )
    assert last_lane < sidechain_idx < amix_idx < master_idx


def test_mix_filter_without_music_or_ducking_disabled():
    no_music = [
        AudioLaneInput("dialogue", rf"{W_ROOT}\a\d.wav"),
        AudioLaneInput("sfx", rf"{W_ROOT}\a\s.wav"),
    ]
    graph = build_mix_filter(no_music)
    assert "sidechaincompress" not in graph
    assert "amix=inputs=2" in graph
    # Ducking explicitly disabled even with dialogue + music.
    with_music = [
        AudioLaneInput("dialogue", rf"{W_ROOT}\a\d.wav"),
        AudioLaneInput("music", rf"{W_ROOT}\a\m.wav"),
    ]
    graph_off = build_mix_filter(with_music, ducking=False)
    assert "sidechaincompress" not in graph_off
    assert "amix=inputs=2" in graph_off
    # Custom ducking settings are rendered.
    custom = DuckingSettings(threshold=0.1, ratio=4.0, attack_ms=10.0, release_ms=100.0)
    graph_custom = build_mix_filter(with_music, ducking=custom)
    assert "threshold=0.1:ratio=4:attack=10:release=100" in graph_custom


def test_mix_filter_single_lane_and_errors():
    single = [AudioLaneInput("dialogue", rf"{W_ROOT}\a\d.wav")]
    graph = build_mix_filter(single)
    assert "amix=" not in graph
    assert "[l0]anull[mixed]" in graph
    assert graph.endswith("[mixed]loudnorm=I=-16:TP=-1:LRA=11,aresample=48000[aout]")

    with pytest.raises(TimelineError):
        build_mix_filter([])
    with pytest.raises(TimelineError):
        build_mix_filter(
            [
                AudioLaneInput("dialogue", rf"{W_ROOT}\a\d1.wav"),
                AudioLaneInput("dialogue", rf"{W_ROOT}\a\d2.wav"),
            ]
        )
    with pytest.raises(TimelineError):
        AudioLaneInput("bass", rf"{W_ROOT}\a\x.wav")
    with pytest.raises(TimelineError):
        AudioLaneInput("music", "bad\x00path.wav")
    with pytest.raises(TimelineError):
        AudioLaneInput("music", rf"{W_ROOT}\a\m.wav", gain_db=99)
    with pytest.raises(TimelineError):
        AudioLaneInput("music", rf"{W_ROOT}\a\m.wav", start_sec=-1)


def test_mix_command_argv_and_sandbox(tmp_path):
    lanes = _lanes()
    out = tmp_path / "episode_mix.m4a"
    argv = build_mix_command(
        lanes,
        str(out),
        allowed_roots=(str(tmp_path),),
        max_duration_sec=12.25,
        audio_codec="aac",
    )
    assert argv[0] == "ffmpeg"
    assert argv[-1] == str(out)
    inputs = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-i"]
    assert inputs == [lane.path for lane in lanes]
    assert argv[argv.index("-map") + 1] == "[aout]"
    assert "-vn" in argv
    assert argv[argv.index("-c:a") + 1] == "aac"
    assert argv[argv.index("-b:a") + 1] == "192k"
    assert argv[argv.index("-t") + 1] == "12.25"
    assert "-filter_complex" in argv

    wav_argv = build_mix_command(
        lanes,
        str(tmp_path / "mix.wav"),
        allowed_roots=(str(tmp_path),),
        audio_codec="pcm_s16le",
        final_loudnorm=False,
    )
    assert wav_argv[wav_argv.index("-c:a") + 1] == "pcm_s16le"
    assert "-b:a" not in wav_argv
    graph = wav_argv[wav_argv.index("-filter_complex") + 1]
    assert graph.endswith("[mixed]aresample=48000[aout]")

    with pytest.raises(PathPolicyError):
        build_mix_command(lanes, r"C:\out\mix.wav", allowed_roots=(str(tmp_path),))
    with pytest.raises(TimelineError):
        build_mix_command([], str(tmp_path / "x.wav"), allowed_roots=(str(tmp_path),))


def test_lane_loudnorm_stem_command(tmp_path):
    stem = tmp_path / "stems" / "music_stem.wav"
    argv = build_lane_loudnorm_command(
        rf"{W_ROOT}\audio\music.wav",
        str(stem),
        allowed_roots=(str(tmp_path),),
        gain_db=-3.0,
        start_sec=1.25,
        max_duration_sec=12.25,
    )
    assert argv[0] == "ffmpeg"
    assert argv[-1] == str(stem)
    af = argv[argv.index("-af") + 1]
    assert af == "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,volume=-3dB,adelay=delays=1250:all=1"
    assert argv[argv.index("-c:a") + 1] == "pcm_s16le"
    assert argv[argv.index("-t") + 1] == "12.25"
    with pytest.raises(PathPolicyError):
        build_lane_loudnorm_command(
            rf"{W_ROOT}\a.wav", r"D:\bad\stem.wav", allowed_roots=(str(tmp_path),)
        )


# ---------------------------------------------------------------------------
# Subtitle retiming
# ---------------------------------------------------------------------------


def _cue(index, start, end, text="line", segment_id=None):
    return SubtitleCue(
        index=index,
        start_sec=start,
        end_sec=end,
        text=text,
        segment_id=segment_id,
    )


def test_retime_subtitles_trims_and_offsets():
    intro = BookendTemplate("intro", rf"{W_ROOT}\t\intro.mp4", duration_sec=1.0)
    a = _clip("A", trim_head_frames=48, trim_tail_frames=24)  # source window 2..11.25
    b = _clip("B", total_frames=48)  # 2s
    timeline = Timeline(clips=(a, b), intro=intro)
    cues = [
        _cue(0, 2.5, 4.0, "inside A", "A"),
        _cue(1, 0.5, 1.5, "trimmed head", "A"),
        _cue(2, 1.5, 3.0, "partial head", "A"),
        _cue(3, 11.0, 11.5, "partial tail", "A"),
        _cue(4, 11.25, 12.0, "trimmed tail", "A"),
        _cue(5, 0.5, 1.5, "inside B", "B"),
        _cue(6, 0.0, 1.0, "global intro caption"),
    ]
    result = retime_subtitles(cues, timeline)
    by_index = {cue.index: cue for cue in result}
    assert set(by_index) == {0, 2, 3, 5, 6}
    # A starts at 1.0s, source window starts at 2.0s.
    assert by_index[0].start_sec == pytest.approx(1.5)
    assert by_index[0].end_sec == pytest.approx(3.0)
    # Partial head clamped to window start.
    assert by_index[2].start_sec == pytest.approx(1.0)
    assert by_index[2].end_sec == pytest.approx(2.0)
    # Partial tail clamped to window end (A ends at 1.0 + 9.25 = 10.25).
    assert by_index[3].start_sec == pytest.approx(10.0)
    assert by_index[3].end_sec == pytest.approx(10.25)
    # B starts right after A (10.25), its source starts at 0.
    assert by_index[5].start_sec == pytest.approx(10.75)
    assert by_index[5].end_sec == pytest.approx(11.75)
    # Global cues untouched.
    assert by_index[6].start_sec == pytest.approx(0.0)
    assert by_index[6].end_sec == pytest.approx(1.0)
    # Output sorted by start time.
    assert [cue.start_sec for cue in result] == sorted(cue.start_sec for cue in result)
    assert by_index[0].text == "inside A" and by_index[0].segment_id == "A"


def test_retime_subtitles_reorder_and_missing_segment():
    a = _clip("A", total_frames=48)
    b = _clip("B", total_frames=48, trim_head_frames=24)  # 1s remaining, source 1..2
    timeline = Timeline(clips=(b, a))  # reordered: B first, A second
    cues = [
        _cue(0, 0.5, 1.5, "A line", "A"),
        _cue(1, 1.25, 1.75, "B line", "B"),
        _cue(2, 1.0, 1.5, "removed segment", "C"),
    ]
    result = retime_subtitles(cues, timeline)
    by_index = {cue.index: cue for cue in result}
    # B placed at 0, source window starts at 1.0.
    assert by_index[1].start_sec == pytest.approx(0.25)
    assert by_index[1].end_sec == pytest.approx(0.75)
    # A placed after B at 1.0s.
    assert by_index[0].start_sec == pytest.approx(1.5)
    assert by_index[0].end_sec == pytest.approx(2.5)
    assert 2 not in by_index
    with pytest.raises(TimelineError):
        retime_subtitles(cues, timeline, drop_unmatched=False)
    with pytest.raises(TimelineError):
        retime_subtitles((cues[0], _cue(9, 0.1, 0.2, "x", "B")), [b], fps=0)


def test_retime_subtitles_clip_sequence_and_snapping():
    clips = [_clip("A", total_frames=48, trim_head_frames=12, trim_tail_frames=12)]  # 1s
    cues = [_cue(0, 0.6, 1.0, "snap", "A")]
    result = retime_subtitles(cues, clips)
    assert len(result) == 1
    assert result[0].start_sec == pytest.approx(0.1)
    assert result[0].end_sec == pytest.approx(0.5)
    snapped = retime_subtitles(cues, clips, fps=24.0, snap_to_frame=True)
    assert snapped[0].start_sec == pytest.approx(2 / 24)
    assert snapped[0].end_sec == pytest.approx(12 / 24)


def test_subtitle_cue_validation_and_roundtrip():
    cue = SubtitleCue(0, 0.5, 1.5, "Hello Ollie", segment_id="A", speaker="ollie", meta={"k": 1})
    payload = cue.to_dict()
    assert SubtitleCue.from_dict(payload) == cue
    with pytest.raises(TimelineError):
        SubtitleCue(0, 2.0, 2.0, "empty")
    with pytest.raises(TimelineError):
        SubtitleCue(-1, 0.0, 1.0, "bad index")
    with pytest.raises(TimelineError):
        SubtitleCue(0, -0.1, 1.0, "negative")
    with pytest.raises(TimelineError):
        SubtitleCue.from_dict({"index": 0, "start_sec": 0, "end_sec": 1, "text": "x", "bad": 1})


# ---------------------------------------------------------------------------
# Sentence windows from storyboard beats
# ---------------------------------------------------------------------------


def test_sentence_windows_from_beats_and_multi_line_split():
    beats = [
        {"start_frame": 0, "end_frame": 96, "text": "Hello, Ollie!", "speaker": "Stella"},
        {
            "start_frame": 96,
            "end_frame": 192,
            "lines": [
                {"text": "Line one", "speaker": "Ollie"},
                {"text": "Line two", "speaker": "Pinch"},
            ],
        },
        {"start_frame": 192, "end_frame": 294, "dialogue": "Goodbye!"},
    ]
    windows = sentence_windows(beats, fps=24.0, max_frames=294)
    assert len(windows) == 4
    assert windows[0].index == 0
    assert windows[0].start_sec == pytest.approx(0.0)
    assert windows[0].end_sec == pytest.approx(4.0)
    assert windows[0].duration_sec == pytest.approx(4.0)
    assert windows[0].text == "Hello, Ollie!" and windows[0].speaker == "Stella"
    # Beat 1 split evenly across two lines.
    assert windows[1].beat_index == 1 and windows[1].line_index == 0
    assert windows[1].start_sec == pytest.approx(4.0)
    assert windows[1].end_sec == pytest.approx(6.0)
    assert windows[1].text == "Line one" and windows[1].speaker == "Ollie"
    assert windows[2].start_sec == pytest.approx(6.0)
    assert windows[2].end_sec == pytest.approx(8.0)
    assert windows[2].text == "Line two" and windows[2].speaker == "Pinch"
    # Beat 2 starts at 8s and ends at 294/24 = 12.25s.
    assert windows[3].start_sec == pytest.approx(8.0)
    assert windows[3].end_sec == pytest.approx(12.25)
    assert windows[3].text == "Goodbye!"
    payload = windows[0].to_dict()
    assert payload["duration_sec"] == pytest.approx(4.0)


def test_sentence_windows_line_count_and_object_beats():
    class Beat:
        def __init__(self, start_frame, end_frame, text=None):
            self.start_frame = start_frame
            self.end_frame = end_frame
            self.text = text

    windows = sentence_windows([Beat(0, 48, "One")], fps=24.0)
    assert len(windows) == 1
    assert windows[0].start_sec == pytest.approx(0.0)
    assert windows[0].end_sec == pytest.approx(2.0)

    split = sentence_windows(
        [{"start_frame": 0, "end_frame": 48, "line_count": 3}], fps=24.0
    )
    assert len(split) == 3
    assert [round(w.duration_sec, 6) for w in split] == [round(2.0 / 3, 6)] * 3
    assert split[0].end_sec == pytest.approx(split[1].start_sec)
    assert split[2].end_sec == pytest.approx(2.0)


def test_sentence_windows_validation_errors():
    with pytest.raises(TimelineError):
        sentence_windows([{"start_frame": 48, "end_frame": 48}], fps=24.0)
    with pytest.raises(TimelineError):
        sentence_windows([{"start_frame": 0, "end_frame": 48}], fps=0)
    with pytest.raises(TimelineError):
        sentence_windows([{"start_frame": 0, "end_frame": 300}], fps=24.0, max_frames=294)
    with pytest.raises(TimelineError):
        sentence_windows(
            [
                {"start_frame": 0, "end_frame": 100},
                {"start_frame": 90, "end_frame": 150},
            ],
            fps=24.0,
        )
    with pytest.raises(TimelineError):
        sentence_windows([{"end_frame": 48}], fps=24.0)
    with pytest.raises(TimelineError):
        sentence_windows([{"start_frame": -1, "end_frame": 48}], fps=24.0)
    with pytest.raises(TimelineError):
        sentence_windows([{"start_frame": 0, "end_frame": 48, "lines": []}], fps=24.0)
    with pytest.raises(TimelineError):
        sentence_windows("nope", fps=24.0)  # type: ignore[arg-type]
