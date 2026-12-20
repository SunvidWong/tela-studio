"""Expected spec loading/adapters and helper tests for app.qa."""

from __future__ import annotations

import json

import pytest
import yaml

from app.qa.models import QAError, format_timecode
from app.qa.spec import default_spec, load_spec
from app.qa.textutil import normalize_text, text_similarity, word_error_rate


def test_generic_spec_json_and_yaml_with_derived_cuts(tmp_path):
    payload = {
        "schema_version": 1,
        "name": "episode-1",
        "duration_sec": 6.0,
        "video": {"width": 320, "height": 180, "fps": 24, "has_audio": True},
        "shots": [
            {"id": "s1", "start_sec": 0.0, "end_sec": 2.0, "transition": "cut"},
            {"id": "s2", "start_sec": 2.0, "end_sec": 4.0, "transition": "fade"},
            {"id": "s3", "start_sec": 4.0, "end_sec": 6.0, "transition": "cut"},
        ],
        "subtitles": [{"id": "sub1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello"}],
        "subtitles_file": "subs.srt",
        "audio_events": [
            {"id": "vo", "kind": "voice", "start_sec": 1.0, "end_sec": 2.0, "text": "Hi there"},
            {"id": "music", "kind": "music", "start_sec": 0.0, "end_sec": 6.0},
        ],
    }
    (tmp_path / "subs.srt").write_text(
        "1\n00:00:00,500 --> 00:00:01,500\nHello\n", encoding="utf8"
    )
    json_path = tmp_path / "spec.json"
    json_path.write_text(json.dumps(payload), encoding="utf8")
    loaded = load_spec(json_path)
    assert loaded.source_format == "generic"
    assert loaded.source_path == str(json_path.resolve())
    spec = loaded.spec
    assert spec.name == "episode-1"
    assert spec.resolved_duration_sec() == 6.0
    assert spec.subtitles_file == str((tmp_path / "subs.srt").resolve())
    cuts = spec.expected_cut_specs()
    assert [cut.time_sec for cut in cuts] == [2.0, 4.0]
    assert [cut.transition for cut in cuts] == ["cut", "fade"]
    assert spec.dialogue_lines()[0].text == "Hi there"
    assert len(spec.voice_events()) == 1

    yaml_path = tmp_path / "spec.yaml"
    yaml_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf8")
    loaded_yaml = load_spec(yaml_path)
    assert loaded_yaml.source_format == "generic"
    assert len(loaded_yaml.spec.shots) == 3


def test_spec_defaults_and_generic_validation_errors(tmp_path):
    loaded = default_spec()
    assert loaded.source_format == "default"
    assert loaded.spec.resolved_duration_sec() is None
    with pytest.raises(QAError, match="not found"):
        load_spec(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf8")
    with pytest.raises(QAError, match="invalid JSON"):
        load_spec(bad_json)

    bad_version = tmp_path / "version.json"
    bad_version.write_text(json.dumps({"schema_version": 2}), encoding="utf8")
    with pytest.raises(QAError, match="validation"):
        load_spec(bad_version)

    unknown_field = tmp_path / "unknown.json"
    unknown_field.write_text(json.dumps({"schema_version": 1, "surprise": True}), encoding="utf8")
    with pytest.raises(QAError, match="validation"):
        load_spec(unknown_field)

    bad_shot = tmp_path / "shot.json"
    bad_shot.write_text(
        json.dumps({"schema_version": 1, "shots": [{"start_sec": 2.0, "end_sec": 1.0}]}),
        encoding="utf8",
    )
    with pytest.raises(QAError, match="validation"):
        load_spec(bad_shot)


def test_tela_export_timeline_adapter(tmp_path):
    payload = {
        "export": {"format": "fcpxml"},
        "timeline": {
            "fps": 24.0,
            "total_frames": 144,
            "total_duration_sec": 6.0,
            "clips": [
                {"name": "r1", "path": "clip1.mp4", "offset_frames": 0, "effective_frames": 48},
                {"name": "r2", "path": "clip2.mp4", "offset_frames": 48, "effective_frames": 48},
                {"name": "r3", "path": "clip3.mp4", "offset_frames": 96, "effective_frames": 48},
            ],
            "tracks": [{"track_type": "music", "asset_id": "a1", "version": 1, "path": "m.wav"}],
        },
    }
    path = tmp_path / "export.json"
    path.write_text(json.dumps(payload), encoding="utf8")
    loaded = load_spec(path)
    assert loaded.source_format == "tela_export"
    assert loaded.spec.name == "tela_export"
    assert loaded.spec.resolved_duration_sec() == 6.0
    assert loaded.spec.video.fps == 24.0
    assert loaded.spec.video.frame_count == 144
    assert [(shot.id, shot.start_sec, shot.end_sec) for shot in loaded.spec.shots] == [
        ("r1", 0.0, 2.0),
        ("r2", 2.0, 4.0),
        ("r3", 4.0, 6.0),
    ]
    assert [cut.time_sec for cut in loaded.spec.expected_cut_specs()] == [2.0, 4.0]
    assert any("audio track" in note for note in loaded.notes)

    direct = tmp_path / "timeline.json"
    direct.write_text(json.dumps(payload["timeline"]), encoding="utf8")
    loaded_direct = load_spec(direct)
    assert loaded_direct.source_format == "tela_export"
    assert len(loaded_direct.spec.shots) == 3


def test_tela_delivery_manifest_adapter(tmp_path):
    video = tmp_path / "EP01_full_subs.mp4"
    video.write_bytes(b"placeholder")
    srt = tmp_path / "EP01.srt"
    srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nHello world\n", encoding="utf8")
    manifest = {
        "delivery_id": "dlv_123",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 4.0,
            "expected_frames": 96,
            "has_audio": True,
            "burned_in": True,
            "source_path": str(tmp_path / "assembled.mp4"),
        },
        "deliverables": {
            "full_subs": {"path": str(video)},
            "full_nosubs": {"path": str(tmp_path / "EP01_full_nosubs.mp4")},
            "srt": {"path": str(srt)},
        },
        "cut": {"id": "cut1"},
    }
    path = tmp_path / "delivery_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf8")
    loaded = load_spec(path)
    assert loaded.source_format == "tela_delivery_manifest"
    assert loaded.suggested_video_path == str(video)
    spec = loaded.spec
    assert spec.name == "dlv_123"
    assert spec.duration_sec == 4.0
    assert spec.video.frame_count == 96
    assert spec.video.has_audio is True
    assert spec.video.container == "mp4"
    assert spec.subtitles_mode == "burned_in"
    assert spec.subtitles_file == str(srt)
    assert spec.observed_subtitles_file is None
    assert spec.subtitles == []
    assert any("shot offsets are not stored" in note for note in loaded.notes)
    assert any("expected subtitles only" in note for note in loaded.notes)
    assert any("parsed (1 cue(s))" in note for note in loaded.notes)


def test_text_helpers_and_timecode():
    assert format_timecode(1.5) == "00:00:01.500"
    assert normalize_text("Hello, World!") == "helloworld"
    assert text_similarity("Hello world!", "hello  world") == 1.0
    assert text_similarity("Hello world", "something else") < 0.5
    assert word_error_rate("hello world", "hello world") == 0.0
    assert word_error_rate("hello world", "hello there") == pytest.approx(0.5)
    assert word_error_rate("你好世界", "你好") == pytest.approx(0.5)
