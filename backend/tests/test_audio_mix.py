"""Tests for backend.app.audio.mix (lane loudnorm, stems, ducking, plan)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.audio.contracts import (  # noqa: E402
    AudioPolicy,
    EpisodeTracks,
    TrackRef,
    TrackType,
)
from backend.app.audio.mix import (  # noqa: E402
    MixError,
    MixLane,
    MixPlan,
    build_mix_plan,
)
from backend.app.audio.timeline import (  # noqa: E402
    AudioLaneInput,
    DuckingSettings,
    LoudnormSettings,
    build_mix_command,
    join_path,
)

W_ROOT = r"D:\TelaStudio"


def _episode_tracks(root: str = W_ROOT) -> EpisodeTracks:
    return EpisodeTracks(
        (
            TrackRef(
                TrackType.NATIVE,
                "native_ep01",
                1,
                path=rf"{root}\projects\Ollie\audio\native.wav",
            ),
            TrackRef(
                TrackType.DIALOGUE,
                "dub_ep01",
                2,
                path=rf"{root}\projects\Ollie\audio\dialogue.wav",
            ),
            TrackRef(
                TrackType.MUSIC,
                "music_bed",
                1,
                path=rf"{root}\library\music\bed.wav",
            ),
            TrackRef(
                TrackType.SFX,
                "sfx_whoosh",
                1,
                path=rf"{root}\library\sfx\whoosh.wav",
            ),
        )
    )


# ---------------------------------------------------------------------------
# MixPlan with Windows root (default sandbox)
# ---------------------------------------------------------------------------


def test_build_mix_plan_windows_paths_and_commands():
    tracks = _episode_tracks()
    out = rf"{W_ROOT}\projects\Ollie\episodes\EP01\audio\mix_ep01.mp4"
    stems = rf"{W_ROOT}\projects\Ollie\episodes\EP01\audio\stems"
    plan = build_mix_plan(
        tracks,
        out,
        stems_dir=stems,
        audio_policy=AudioPolicy.NATIVE_MUSIC_OFF,
        max_duration_sec=None,
    )
    assert isinstance(plan, MixPlan)
    assert plan.output_path == out
    assert plan.stems_dir == stems
    assert plan.preserve_stems is True
    assert plan.warnings == ()
    assert len(plan.lanes) == 4
    assert plan.audio_policy is AudioPolicy.NATIVE_MUSIC_OFF
    assert plan.ducking.enabled is True
    # Stem paths use Windows joins under the stems dir.
    assert plan.stem_path("dialogue") == rf"{stems}\dialogue_stem.wav"
    assert plan.stem_path(TrackType.MUSIC) == rf"{stems}\music_stem.wav"
    assert plan.stem_path("native") == rf"{stems}\native_stem.wav"
    assert plan.stem_path("sfx") == rf"{stems}\sfx_stem.wav"
    assert join_path(stems, "dialogue_stem.wav") == rf"{stems}\dialogue_stem.wav"

    # One stem command per lane, each loudnormed to lane target (TP -1.5).
    stem_commands = plan.stem_commands()
    assert len(stem_commands) == 4
    for cmd, lane in zip(stem_commands, plan.lanes, strict=False):
        assert isinstance(cmd, list)
        assert cmd[0] == "ffmpeg"
        assert cmd[-1] == plan.stem_path(lane.track_type)
        assert cmd[cmd.index("-i") + 1] == lane.path
        af = cmd[cmd.index("-af") + 1]
        assert af.startswith("loudnorm=I=-16:TP=-1.5:LRA=11")
        assert cmd[cmd.index("-c:a") + 1] == "pcm_s16le"
        assert "-vn" in cmd

    # Final mix command: 4 inputs, ducking, amix, master loudnorm -16/-1.
    mix_cmd = plan.mix_command()
    assert mix_cmd[0] == "ffmpeg"
    assert mix_cmd[-1] == out
    inputs = [mix_cmd[i + 1] for i, arg in enumerate(mix_cmd) if arg == "-i"]
    assert inputs == [lane.path for lane in plan.lanes]
    graph = mix_cmd[mix_cmd.index("-filter_complex") + 1]
    assert graph.count("loudnorm=I=-16:TP=-1.5:LRA=11") == 4
    assert "[l1]asplit=2[dlg_main][dlg_key0]" in graph
    assert "[l2][dlg_key0]sidechaincompress=threshold=0.05:ratio=8:attack=5:release=250" in graph
    assert "amix=inputs=4:duration=longest:dropout_transition=0:normalize=0[mixed]" in graph
    assert "[mixed]loudnorm=I=-16:TP=-1:LRA=11,aresample=48000[aout]" in graph
    assert mix_cmd[mix_cmd.index("-c:a") + 1] == "aac"

    # all_commands = stems first, then mix.
    all_cmds = plan.all_commands()
    assert len(all_cmds) == 5
    assert all_cmds[-1] == mix_cmd
    assert all_cmds[:4] == stem_commands

    # Serialized plan is JSON-safe.
    payload = plan.to_dict()
    assert payload["audio_policy"] == "native_music_off"
    assert payload["preserve_stems"] is True
    assert payload["ducking"]["enabled"] is True
    assert [lane["track_type"] for lane in payload["lanes"]] == [
        "native",
        "dialogue",
        "music",
        "sfx",
    ]
    json.dumps(payload, ensure_ascii=False)


def test_build_mix_plan_posix_tmp_roots(tmp_path):
    tracks = EpisodeTracks(
        (
            TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),
            TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),
        )
    )
    out = tmp_path / "out" / "mix.wav"
    stems = tmp_path / "out" / "stems"
    plan = build_mix_plan(
        tracks,
        str(out),
        stems_dir=str(stems),
        allowed_roots=(str(tmp_path),),
        audio_codec="pcm_s16le",
        audio_bitrate="192k",
        max_duration_sec=12.25,
    )
    assert plan.output_path == str(out)
    assert plan.stem_path("music") == str(stems / "music_stem.wav")
    mix_cmd = plan.mix_command()
    assert mix_cmd[-1] == str(out)
    assert mix_cmd[mix_cmd.index("-c:a") + 1] == "pcm_s16le"
    assert "-b:a" not in mix_cmd
    assert mix_cmd[mix_cmd.index("-t") + 1] == "12.25"
    # Commands match the timeline primitive builder for the same inputs.
    direct = build_mix_command(
        [
            AudioLaneInput("dialogue", str(tmp_path / "d.wav")),
            AudioLaneInput("music", str(tmp_path / "m.wav")),
        ],
        str(out),
        allowed_roots=(str(tmp_path),),
        lane_loudnorm=plan.lane_loudnorm,
        master_loudnorm=plan.master_loudnorm,
        ducking=plan.ducking,
        sample_rate=plan.sample_rate,
        audio_codec=plan.audio_codec,
        audio_bitrate=plan.audio_bitrate,
        max_duration_sec=plan.max_duration_sec,
    )
    assert mix_cmd == direct


# ---------------------------------------------------------------------------
# Ducking / policy warnings and auto-disable
# ---------------------------------------------------------------------------


def test_ducking_disabled_when_lanes_missing_with_warning(tmp_path):
    dialog_only = EpisodeTracks(
        (TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),)
    )
    plan = build_mix_plan(
        dialog_only,
        str(tmp_path / "mix.wav"),
        allowed_roots=(str(tmp_path),),
    )
    assert plan.ducking.enabled is False
    assert any("ducking disabled" in warning for warning in plan.warnings)
    assert any("music" in warning for warning in plan.warnings)
    graph = plan.mix_command()[plan.mix_command().index("-filter_complex") + 1]
    assert "sidechaincompress" not in graph
    assert "[l0]anull[mixed]" in graph

    music_only = EpisodeTracks(
        (TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),)
    )
    plan2 = build_mix_plan(
        music_only,
        str(tmp_path / "mix.wav"),
        allowed_roots=(str(tmp_path),),
        ducking=True,
    )
    assert plan2.ducking.enabled is False
    assert any("dialogue" in warning for warning in plan2.warnings)

    # Explicit ducking=False is respected without warnings.
    full = EpisodeTracks(
        (
            TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),
            TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),
        )
    )
    plan3 = build_mix_plan(
        full,
        str(tmp_path / "mix.wav"),
        allowed_roots=(str(tmp_path),),
        ducking=False,
    )
    assert plan3.ducking.enabled is False
    assert plan3.warnings == ()
    graph3 = plan3.mix_command()[plan3.mix_command().index("-filter_complex") + 1]
    assert "sidechaincompress" not in graph3


def test_audio_policy_warnings_native_double_music_and_external_dub(tmp_path):
    tracks = EpisodeTracks(
        (
            TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),
            TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),
        )
    )
    native_plan = build_mix_plan(
        tracks,
        str(tmp_path / "mix.wav"),
        audio_policy="native",
        allowed_roots=(str(tmp_path),),
    )
    assert any("double music" in warning for warning in native_plan.warnings)

    dub_plan = build_mix_plan(
        tracks,
        str(tmp_path / "mix.wav"),
        audio_policy="external_dub",
        allowed_roots=(str(tmp_path),),
    )
    assert any("external_dub" in warning for warning in dub_plan.warnings)

    clean_plan = build_mix_plan(
        tracks,
        str(tmp_path / "mix.wav"),
        audio_policy=AudioPolicy.NATIVE_MUSIC_OFF,
        allowed_roots=(str(tmp_path),),
    )
    assert clean_plan.warnings == ()

    with pytest.raises(MixError):
        build_mix_plan(
            tracks,
            str(tmp_path / "mix.wav"),
            audio_policy="dolby",
            allowed_roots=(str(tmp_path),),
        )


# ---------------------------------------------------------------------------
# Settings plumbing / lane coercion
# ---------------------------------------------------------------------------


def test_custom_loudnorm_and_ducking_settings(tmp_path):
    lane_target = LoudnormSettings(target_lufs=-18.0, true_peak_db=-2.0, lra=7.0)
    master_target = LoudnormSettings(target_lufs=-16.0, true_peak_db=-1.2, lra=9.0)
    ducking = DuckingSettings(threshold=0.1, ratio=4.0, attack_ms=10.0, release_ms=100.0)
    tracks = EpisodeTracks(
        (
            TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),
            TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),
        )
    )
    plan = build_mix_plan(
        tracks,
        str(tmp_path / "mix.wav"),
        stems_dir=str(tmp_path / "stems"),
        allowed_roots=(str(tmp_path),),
        lane_loudnorm=lane_target,
        master_loudnorm=master_target,
        ducking=ducking,
        sample_rate=44100,
    )
    assert plan.lane_loudnorm == lane_target
    assert plan.master_loudnorm == master_target
    assert plan.ducking == ducking
    assert plan.sample_rate == 44100
    graph = plan.mix_command()[plan.mix_command().index("-filter_complex") + 1]
    assert graph.count("loudnorm=I=-18:TP=-2:LRA=7") == 2
    assert "[mixed]loudnorm=I=-16:TP=-1.2:LRA=9,aresample=44100[aout]" in graph
    assert "threshold=0.1:ratio=4:attack=10:release=100" in graph
    assert "aresample=44100" in graph
    stem_cmd = plan.stem_commands()[0]
    assert "loudnorm=I=-18:TP=-2:LRA=7" in stem_cmd[stem_cmd.index("-af") + 1]
    assert stem_cmd[stem_cmd.index("-ar") + 1] == "44100"


def test_lanes_from_mapping_and_mix_lane_helpers(tmp_path):
    d_path = str(tmp_path / "d.wav")
    m_path = str(tmp_path / "m.wav")
    lanes = [
        {"type": "dialogue", "path": d_path, "gain_db": -1.5, "start_sec": 0.25},
        {"track_type": "music", "path": m_path, "asset_id": "mus", "version": 2},
    ]
    plan = build_mix_plan(
        lanes,
        str(tmp_path / "mix.wav"),
        allowed_roots=(str(tmp_path),),
    )
    assert [lane.track_type for lane in plan.lanes] == [
        TrackType.DIALOGUE,
        TrackType.MUSIC,
    ]
    assert plan.lanes[0].gain_db == -1.5
    assert plan.lanes[0].start_sec == 0.25
    assert plan.lanes[1].asset_id == "mus" and plan.lanes[1].version == 2
    graph = plan.mix_command()[plan.mix_command().index("-filter_complex") + 1]
    assert "volume=-1.5dB,adelay=delays=250:all=1[l0]" in graph

    ref = TrackRef(TrackType.MUSIC, "mus2", 3, path=m_path)
    lane = MixLane.from_track(ref)
    assert lane.track_type is TrackType.MUSIC
    assert lane.asset_id == "mus2" and lane.version == 3
    assert MixLane.from_track(ref, gain_db=-3.0).gain_db == -3.0

    # TrackRef without a resolved path cannot be mixed.
    with pytest.raises(MixError):
        build_mix_plan(
            [TrackRef(TrackType.MUSIC, "no_path", 1)],
            str(tmp_path / "mix.wav"),
            allowed_roots=(str(tmp_path),),
        )
    # Mismatched mapping type/key is rejected.
    with pytest.raises(MixError):
        build_mix_plan(
            [{"path": m_path, "bogus": 1}],
            str(tmp_path / "mix.wav"),
            allowed_roots=(str(tmp_path),),
        )
    with pytest.raises(MixError):
        MixLane(TrackType.MUSIC, m_path, gain_db=100)
    with pytest.raises(MixError):
        MixLane(TrackType.MUSIC, "bad\x00path.wav")


# ---------------------------------------------------------------------------
# Validation / sandbox / stems behaviour
# ---------------------------------------------------------------------------


def test_mix_plan_validation_and_sandbox():
    tracks = _episode_tracks()
    with pytest.raises(MixError):
        build_mix_plan([], rf"{W_ROOT}\out\mix.wav")
    with pytest.raises(MixError):
        build_mix_plan(tracks, r"C:\Data\example\mix.wav")  # outside workbench root
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\..\escape\mix.wav")
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\out\mix.wav", stems_dir=r"C:\stems")
    with pytest.raises(MixError):
        build_mix_plan(
            tracks, rf"{W_ROOT}\out\mix.wav", preserve_stems=True, stems_dir=None
        )
    with pytest.raises(MixError):
        build_mix_plan(
            [
                {"track_type": "music", "path": rf"{W_ROOT}\a.wav"},
                {"track_type": "music", "path": rf"{W_ROOT}\b.wav"},
            ],
            rf"{W_ROOT}\out\mix.wav",
        )
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\out\mix.wav", max_duration_sec=0)
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\out\mix.wav", sample_rate=100)
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\out\mix.wav", ducking="yes")  # type: ignore[arg-type]
    with pytest.raises(MixError):
        build_mix_plan(tracks, rf"{W_ROOT}\out\mix.wav", preserve_stems="yes")  # type: ignore[arg-type]
    with pytest.raises(MixError):
        build_mix_plan("not tracks", rf"{W_ROOT}\out\mix.wav")  # type: ignore[arg-type]


def test_stems_can_be_disabled(tmp_path):
    tracks = EpisodeTracks(
        (
            TrackRef(TrackType.DIALOGUE, "d", 1, path=str(tmp_path / "d.wav")),
            TrackRef(TrackType.MUSIC, "m", 1, path=str(tmp_path / "m.wav")),
        )
    )
    plan = build_mix_plan(
        tracks,
        str(tmp_path / "mix.wav"),
        stems_dir=str(tmp_path / "stems"),
        preserve_stems=False,
        allowed_roots=(str(tmp_path),),
    )
    assert plan.preserve_stems is False
    assert plan.stem_commands() == []
    assert plan.stem_paths() == {}
    assert plan.stem_path("music") is None
    assert len(plan.all_commands()) == 1
    # Stems directory may be omitted entirely.
    plan_no_dir = build_mix_plan(
        tracks,
        str(tmp_path / "mix2.wav"),
        allowed_roots=(str(tmp_path),),
    )
    assert plan_no_dir.preserve_stems is False
    assert plan_no_dir.stems_dir is None
    assert plan_no_dir.stem_commands() == []
