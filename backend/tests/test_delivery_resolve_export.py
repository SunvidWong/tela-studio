import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    create_approved_cut,
    create_cut,
    make_delivery_client,
    make_file,
    seed_render,
)

from app.delivery.resolve_export import validate_edl, validate_fcpxml


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _setup_cut(dclient):
    r1 = make_file(dclient, "clips/r1.mp4", "r1-bytes")
    r2_missing = str(dclient.tmp_path / "clips" / "r2-missing.mp4")
    intro = make_file(dclient, "bookends/intro.mp4", "intro-bytes")
    outro = make_file(dclient, "bookends/outro.mp4", "outro-bytes")
    d1 = make_file(dclient, "audio/d1.wav", "dialogue-bytes")
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=r1)
    seed_render(dclient, "r2", path=r2_missing)
    cut = create_approved_cut(
        dclient,
            ("r1", "r2"),
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": d1},
            {"type": "music", "asset_id": "m1", "version": 1, "path": m1},
        ],
        clips=[
            {"render_id": "r1", "trim_head_frames": 24},
            {"render_id": "r2", "trim_tail_frames": 12},
        ],
        intro={
            "kind": "intro",
            "path": intro,
            "duration_sec": 1.5,
        },
        outro={
            "kind": "outro",
            "path": outro,
            "duration_sec": 1.0,
        },
    )
    return cut, {"r1": r1, "r2": r2_missing, "intro": intro, "outro": outro, "d1": d1, "m1": m1}


def test_fcpxml_export_readback_relink_checksum_cache(dclient):
    cut, files = _setup_cut(dclient)
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["format"] == "fcpxml"
    assert body["cached"] is False
    assert body["version"] == 1
    assert body["cut_id"] == cut["id"]
    assert body["cut_version"] == cut["version"]
    bridge = body["resolve_bridge"]
    assert bridge["status"] in ("available", "available_needs_resolve")
    assert bridge["script"] == "scripts/resolve/resolve_bridge.py"
    assert bridge["verified"] is False
    assert bridge["last_receipt"] is None
    export_path = Path(body["path"])
    assert export_path.is_file() and export_path.suffix == ".fcpxml"
    assert export_path.is_relative_to(dclient.tmp_path)
    assert body["sha256"] == _sha256(export_path)
    content = export_path.read_text(encoding="utf8")
    assert body["content"] == content
    assert content.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(content)
    assert root.tag == "fcpxml"
    assert root.get("version") == "1.11"
    # 36 intro + 270 r1 + 282 r2 + 24 outro = 612 frames.
    assert body["timeline"]["total_frames"] == 612
    assert body["timeline"]["fps"] == 24.0
    sequence = root.find("./library/event/project/sequence")
    assert sequence is not None
    assert sequence.get("duration") == "612/24s"
    spine = sequence.find("spine")
    main_clips = spine.findall("asset-clip")
    assert [clip.get("name") for clip in main_clips] == ["intro", "r1", "r2", "outro"]
    assert main_clips[0].get("offset") == "0s"
    assert main_clips[1].get("offset") == "36/24s"
    assert main_clips[1].get("start") == "24/24s"
    assert main_clips[1].get("duration") == "270/24s"
    assert main_clips[2].get("offset") == "306/24s"
    assert main_clips[2].get("duration") == "282/24s"
    assert main_clips[3].get("offset") == "588/24s"
    assert main_clips[3].get("duration") == "24/24s"
    audio_lanes = [nested for clip in main_clips for nested in clip.findall("asset-clip")]
    assert len(audio_lanes) == 2
    assert {lane.get("name") for lane in audio_lanes} == {
        "dialogue:d1:v1",
        "music:m1:v1",
    }
    assets = root.findall("./resources/asset")
    assert len(assets) == 6  # 4 timeline entries + 2 audio tracks
    sources = [rep.get("src") for rep in root.findall("./resources/asset/media-rep")]
    assert all(src.startswith("file://") for src in sources)

    validation = body["validation"]
    assert validation["passed"] is True
    assert validation.get("readback", True)
    checks = {check["name"]: check["passed"] for check in validation["checks"]}
    for name in (
        "xml_parse",
        "root_fcpxml",
        "resources_format",
        "sequence_duration_matches",
        "clip_count_matches",
        "clip_names_match",
        "audio_lane_count_matches",
        "clip_refs_resolve",
        "time_values_parse",
        "media_links_present",
    ):
        assert checks[name] is True, name

    # Media relink manifest includes clips, bookends and audio tracks.
    relink = body["relink"]
    relink_path = Path(relink["path"])
    assert relink_path.is_file()
    relink_doc = json.loads(relink_path.read_text(encoding="utf8"))
    assert relink_doc["count"] == 6
    assert relink_doc["missing"] == 1
    by_path = {item["path"]: item for item in relink["media"]}
    assert by_path[files["r1"]]["exists"] is True
    assert by_path[files["r1"]]["sha256"] == _sha256(files["r1"])
    assert by_path[files["r1"]]["relink_required"] is False
    assert by_path[files["r2"]]["exists"] is False
    assert by_path[files["r2"]]["relink_required"] is True
    assert by_path[files["m1"]]["kind"] == "track"
    assert by_path[files["m1"]]["track_type"] == "music"
    assert by_path[files["intro"]]["kind"] == "bookend"

    # Checksum manifest covers every existing media file + export + relink file.
    checksums = body["checksum_manifest"]
    checksum_path = Path(checksums["path"])
    assert checksum_path.is_file()
    checksum_doc = json.loads(checksum_path.read_text(encoding="utf8"))
    assert checksum_doc["algorithm"] == "sha256"
    assert checksum_doc["missing_media"] == 1
    for path in (
        files["r1"],
        files["intro"],
        files["outro"],
        files["d1"],
        files["m1"],
        body["path"],
        relink["path"],
    ):
        assert checksum_doc["files"][path] == _sha256(path)
    assert files["r2"] not in checksum_doc["files"]
    assert checksums["sha256"] == _sha256(checksum_path)

    # Cached call reads the written file back and re-validates without new files.
    cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert cached.status_code == 200
    cached_body = cached.json()
    assert cached_body["cached"] is True
    assert cached_body["version"] == 1
    assert cached_body["path"] == body["path"]
    assert cached_body["sha256"] == body["sha256"]
    assert cached_body["validation"]["passed"] is True
    assert cached_body["relink"]["media"]
    artifacts = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts", params={"kind": "fcpxml"}
    ).json()
    assert artifacts["count"] == 1

    artifact_meta = dclient.get(f"{BASE}/episodes/{EP}/artifacts/{checksums['artifact_id']}")
    assert artifact_meta.status_code == 200
    assert artifact_meta.json()["kind"] == "resolve_checksums"

    # force=true writes a new versioned export without overwriting the old one.
    forced = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export",
        params={"format": "fcpxml", "force": "true"},
    )
    assert forced.status_code == 200
    forced_body = forced.json()
    assert forced_body["cached"] is False
    assert forced_body["version"] == 2
    assert forced_body["path"] != body["path"]
    assert Path(forced_body["path"]).is_file()
    assert Path(body["path"]).is_file()


def test_edl_export_readback_and_tracks(dclient):
    cut, _files = _setup_cut(dclient)
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["format"] == "edl"
    assert body["version"] == 1
    assert body["cached"] is False
    path = Path(body["path"])
    assert path.is_file() and path.suffix == ".edl"
    text = path.read_text(encoding="utf8")
    assert body["content"] == text
    assert body["sha256"] == _sha256(path)
    lines = text.splitlines()
    assert lines[0].startswith("TITLE: EP01_CUT_")
    assert "FCM: NON-DROP FRAME" in lines
    assert f"* TELA CUT ID: {cut['id']}" in lines
    assert "* TELA TOTAL FRAMES: 612" in lines
    event_lines = [
        line
        for line in lines
        if re.match(r"^\d{3}\s+\S+\s+[VA]\S*\s+C\s+", line)
    ]
    assert len(event_lines) == 4
    names = [
        line.split(":", 1)[1].strip()
        for line in lines
        if line.startswith("* FROM CLIP NAME:")
    ]
    assert names == ["intro", "r1", "r2", "outro"]
    audio_comments = [line for line in lines if line.startswith("* AUDIO TRACK:")]
    assert len(audio_comments) == 2
    assert any("music asset=m1 v1" in line for line in audio_comments)
    # First event record-in 0, last record-out = 612 frames at 24fps = 00:00:25:12.
    assert "00:00:00:00 00:00:00:00" not in event_lines[0]
    assert "00:00:00:00" in event_lines[0]
    assert "00:00:25:12" in event_lines[-1]

    validation = body["validation"]
    assert validation["passed"] is True
    checks = {check["name"]: check["passed"] for check in validation["checks"]}
    for name in (
        "title_present",
        "fcm_non_drop_frame",
        "event_count_matches",
        "clip_names_match",
        "timecodes_parse",
        "record_timecodes_continuous",
        "total_duration_matches",
        "audio_track_comments_match",
    ):
        assert checks[name] is True, name
    assert body["relink"]["missing"] == 1
    assert body["checksum_manifest"]["files"][body["path"]] == body["sha256"]
    bridge = body["resolve_bridge"]
    assert bridge["status"] in ("available", "available_needs_resolve")
    assert bridge["script"] == "scripts/resolve/resolve_bridge.py"
    assert bridge["verified"] is False
    assert bridge["last_receipt"] is None

    cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    ).json()
    assert cached["cached"] is True
    assert cached["validation"]["passed"] is True


def test_resolve_export_gates_and_invalid_format(dclient):
    no_cut = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert no_cut.status_code == 409
    assert no_cut.json()["code"] == "cut_not_frozen"

    create_cut(dclient, ("r1",))
    draft = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert draft.status_code == 409
    assert draft.json()["code"] == "cut_not_frozen"

    create_approved_cut(
        dclient,
            ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1}],
    )
    bad_format = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "pdf"}
    )
    assert bad_format.status_code == 422
    assert bad_format.json()["code"] == "invalid_format"

    # Tracks changed after freeze -> stale -> export refused.
    dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 1,
            "tracks": [{"type": "music", "asset_id": "m2", "version": 1}],
        },
    )
    stale = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_tracks"

    # Explicit cut_id selects that cut version.
    explicit = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export",
        params={"format": "fcpxml", "cut_id": "missing-cut"},
    )
    assert explicit.status_code == 404


def test_resolve_export_with_effects_falls_back_to_sequential_1x_and_warns(dclient):
    r1 = make_file(dclient, "clips/r1.mp4", "r1-bytes")
    r2 = make_file(dclient, "clips/r2.mp4", "r2-bytes")
    seed_render(dclient, "r1", path=r1)
    seed_render(dclient, "r2", path=r2)
    create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 96, "speed": 2.0},
            {"render_id": "r2", "total_frames": 96, "trim_head_frames": 12},
        ],
        transitions=[{"type": "fade", "duration_frames": 12}],
    )
    fcpxml = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert fcpxml.status_code == 200, fcpxml.text
    body = fcpxml.json()
    assert body["export_layout"] == "approximate_hard_cut_1x"
    assert body["effects_not_exported"] == ["speed", "transitions"]
    assert "speed" in body["warning"] and "transitions" in body["warning"]
    # Approximate hard-cut 1x layout: source ranges & sequential offsets.
    assert body["timeline"]["total_frames"] == 96 + 84
    assert body["timeline"]["export_layout"] == "approximate_hard_cut_1x"
    clips = body["timeline"]["clips"]
    assert [item["offset_frames"] for item in clips] == [0, 96]
    assert [item["effective_frames"] for item in clips] == [96, 84]
    root = ET.fromstring(body["content"])
    spine = root.find("./library/event/project/sequence/spine")
    main_clips = spine.findall("asset-clip")
    assert [clip.get("offset") for clip in main_clips] == ["0s", "96/24s"]
    assert [clip.get("duration") for clip in main_clips] == ["96/24s", "84/24s"]
    assert main_clips[1].get("start") == "12/24s"
    assert body["validation"]["passed"] is True

    edl = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert edl.status_code == 200, edl.text
    edl_body = edl.json()
    assert edl_body["timeline"]["total_frames"] == 180
    assert edl_body["effects_not_exported"] == ["speed", "transitions"]
    assert "* TELA TOTAL FRAMES: 180" in edl_body["content"]
    event_lines = [
        line
        for line in edl_body["content"].splitlines()
        if re.match(r"^\d{3}\s+\S+\s+[VA]\S*\s+C\s+", line)
    ]
    assert len(event_lines) == 2
    assert edl_body["validation"]["passed"] is True
    relink = json.loads(Path(edl_body["relink"]["path"]).read_text(encoding="utf8"))
    assert relink["effects_not_exported"] == ["speed", "transitions"]
    assert relink["export_layout"] == "approximate_hard_cut_1x"


def test_validation_functions_reject_malformed_text():
    minimal_ctx = {
        "fps": 24.0,
        "total_frames": 24,
        "entries": [
            {
                "kind": "clip",
                "name": "r1",
                "render_id": "r1",
                "path": "/tmp/r1.mp4",
                "start_frames": 0,
                "source_duration_frames": 24,
                "effective_frames": 24,
                "offset_frames": 0,
                "has_audio": True,
            }
        ],
        "resolved_tracks": [],
    }
    fcpxml = validate_fcpxml("<fcpxml", minimal_ctx)
    assert fcpxml["passed"] is False
    assert any(
        check["name"] == "xml_parse" and not check["passed"]
        for check in fcpxml["checks"]
    )
    edl = validate_edl("TITLE: X\n", minimal_ctx)
    assert edl["passed"] is False
    failed = {check["name"] for check in edl["checks"] if not check["passed"]}
    assert "fcm_non_drop_frame" in failed
    assert "event_count_matches" in failed


def test_fcpxml_export_native_cross_dissolve_transitions(dclient):
    for rid in ("r1", "r2", "r3"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2", "r3"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 48},
            {"render_id": "r2", "total_frames": 48},
            {"render_id": "r3", "total_frames": 48},
        ],
        transitions=[
            {"type": "fade", "duration_frames": 12},
            {"type": "dissolve", "duration_frames": 6},
        ],
    )
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["export_layout"] == "fcpxml_transitions"
    assert body["effects_not_exported"] == []
    assert body["warning"] is None
    transition_export = body["transition_export"]
    assert transition_export["mode"] == "fcpxml_transition"
    assert transition_export["video_transitions_exported"] is True
    assert transition_export["nle_import_verified"] is True
    assert "DaVinci Resolve Studio 21.2.0.5" in transition_export["nle_import_verified_with"]
    assert transition_export["count"] == 2
    assert transition_export["audio_crossfades_exported"] is False
    assert transition_export["unsupported_types"] == []
    # 48 + 48 + 48 - 12 - 6 = 126 frames = 5.25s.
    assert body["timeline"]["total_frames"] == 126
    assert body["timeline"]["total_duration_sec"] == pytest.approx(5.25)
    clips = body["timeline"]["clips"]
    assert [item["offset_frames"] for item in clips] == [0, 36, 78]
    assert [item["effective_frames"] for item in clips] == [36, 42, 48]
    transitions = body["timeline"]["transitions"]
    assert [item["offset_frames"] for item in transitions] == [36, 78]
    assert [item["duration_frames"] for item in transitions] == [12, 6]
    assert [item["after_clip"] for item in transitions] == ["r1", "r2"]
    assert [item["before_clip"] for item in transitions] == ["r2", "r3"]
    assert all(item["effect_name"] == "Cross Dissolve" for item in transitions)

    validation = body["validation"]
    assert validation["passed"] is True
    checks = {check["name"]: check["passed"] for check in validation["checks"]}
    for name in (
        "transition_count_matches",
        "transition_times_parse",
        "transition_fields_match",
        "transition_effects_resolve",
        "transition_boundaries_match",
        "transition_handles_fit",
    ):
        assert checks[name] is True, name

    root = ET.fromstring(body["content"])
    effects = root.findall("./resources/effect")
    assert len(effects) == 1
    effect = effects[0]
    assert effect.get("name") == "Cross Dissolve"
    assert effect.get("uid") == "FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"
    sequence = root.find("./library/event/project/sequence")
    assert sequence.get("duration") == "126/24s"
    spine = sequence.find("spine")
    children = list(spine)
    assert [child.tag for child in children] == [
        "asset-clip",
        "transition",
        "asset-clip",
        "transition",
        "asset-clip",
    ]
    main_clips = spine.findall("asset-clip")
    assert [clip.get("offset") for clip in main_clips] == [
        "0s",
        "36/24s",
        "78/24s",
    ]
    assert [clip.get("duration") for clip in main_clips] == [
        "36/24s",
        "42/24s",
        "48/24s",
    ]
    assert [clip.get("start") for clip in main_clips] == ["0s", "0s", "0s"]
    xml_transitions = spine.findall("transition")
    assert [item.get("name") for item in xml_transitions] == [
        "Cross Dissolve",
        "Cross Dissolve",
    ]
    assert [item.get("offset") for item in xml_transitions] == [
        "36/24s",
        "78/24s",
    ]
    assert [item.get("duration") for item in xml_transitions] == ["12/24s", "6/24s"]
    for item in xml_transitions:
        filter_video = item.find("filter-video")
        assert filter_video is not None
        assert filter_video.get("ref") == effect.get("id")
        assert filter_video.get("name") == "Cross Dissolve"

    relink_doc = json.loads(Path(body["relink"]["path"]).read_text(encoding="utf8"))
    assert relink_doc["export_layout"] == "fcpxml_transitions"
    assert relink_doc["transition_export"]["count"] == 2

    cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert cached.status_code == 200, cached.text
    cached_body = cached.json()
    assert cached_body["cached"] is True
    assert cached_body["export_layout"] == "fcpxml_transitions"
    assert cached_body["validation"]["passed"] is True

    # EDL keeps the truthful approximate hard-cut 1x fallback (no dissolve export).
    edl = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert edl.status_code == 200, edl.text
    edl_body = edl.json()
    assert edl_body["export_layout"] == "approximate_hard_cut_1x"
    assert edl_body["effects_not_exported"] == ["transitions"]
    assert edl_body["timeline"]["total_frames"] == 144
    assert "transitions" in edl_body["warning"]
    assert edl_body["validation"]["passed"] is True


def test_fcpxml_export_falls_back_for_unsupported_transition_types(dclient):
    for rid in ("r1", "r2"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 48},
            {"render_id": "r2", "total_frames": 48},
        ],
        transitions=[{"type": "wipeleft", "duration_frames": 12}],
    )
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["export_layout"] == "approximate_hard_cut_1x"
    assert body["effects_not_exported"] == ["transitions"]
    assert body["warning"] and "transitions" in body["warning"]
    transition_export = body["transition_export"]
    assert transition_export["mode"] == "approximate_hard_cut"
    assert transition_export["video_transitions_exported"] is False
    assert transition_export["nle_import_verified"] is False
    assert transition_export["nle_import_verified_with"] is None
    assert transition_export["count"] == 0
    assert transition_export["unsupported_types"] == ["wipeleft"]
    assert body["timeline"]["total_frames"] == 96
    root = ET.fromstring(body["content"])
    assert root.findall(".//transition") == []
    assert root.findall("./resources/effect") == []
    assert body["validation"]["passed"] is True


def test_fcpxml_cache_invalidated_when_transition_layout_changes(dclient, monkeypatch):
    """P0-1: an old approximate hard-cut cache must not be validated against
    the new native-transition layout (and must not return 500)."""

    import app.delivery.resolve_export as export_module

    for rid in ("r1", "r2"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 48},
            {"render_id": "r2", "total_frames": 48},
        ],
        transitions=[{"type": "fade", "duration_frames": 12}],
    )
    # Simulate the pre-PR build (no FCPXML transition mapping) exporting first.
    monkeypatch.setattr(export_module, "FCPXML_TRANSITION_MAP", {})
    old = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert old.status_code == 200, old.text
    old_body = old.json()
    assert old_body["export_layout"] == "approximate_hard_cut_1x"
    assert old_body["timeline"]["total_frames"] == 96
    assert old_body["cached"] is False
    old_path = Path(old_body["path"])
    assert old_path.is_file()

    # Restore the new mapping; the old cached artifact must be skipped because
    # its layout no longer matches the context (no force flag needed).
    monkeypatch.setattr(
        export_module,
        "FCPXML_TRANSITION_MAP",
        {"fade": "fade", "dissolve": "dissolve"},
    )
    new = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert new.status_code == 200, new.text
    body = new.json()
    assert body["cached"] is False
    assert body["version"] == old_body["version"] + 1
    assert body["export_layout"] == "fcpxml_transitions"
    assert body["layout_version"] == export_module.EXPORT_LAYOUT_VERSION
    assert body["timeline"]["total_frames"] == 84
    assert body["transition_export"]["mode"] == "fcpxml_transition"
    assert body["transition_export"]["nle_import_verified"] is True
    assert body["validation"]["passed"] is True
    assert body["path"] != old_body["path"]
    assert old_path.is_file()

    # Artifact metadata records the layout version, and a subsequent call hits
    # the new cache.
    fcpxml_artifacts = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts", params={"kind": "fcpxml"}
    ).json()["artifacts"]
    latest = fcpxml_artifacts[0]
    assert latest["metadata"]["export_layout"] == "fcpxml_transitions"
    assert latest["metadata"]["layout_version"] == export_module.EXPORT_LAYOUT_VERSION
    cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert cached.status_code == 200, cached.text
    cached_body = cached.json()
    assert cached_body["cached"] is True
    assert cached_body["export_layout"] == "fcpxml_transitions"
    assert cached_body["layout_version"] == export_module.EXPORT_LAYOUT_VERSION
    assert cached_body["transition_export"]["mode"] == "fcpxml_transition"


def test_fcpxml_cached_validation_failure_regenerates_instead_of_500(dclient):
    """P0-1: if a cached export fails readback validation under the current
    context, regenerate a new version instead of raising 500."""

    for rid in ("r1", "r2"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[],
        clips=[
            {"render_id": "r1", "total_frames": 48},
            {"render_id": "r2", "total_frames": 48},
        ],
        transitions=[{"type": "fade", "duration_frames": 12}],
    )
    first = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["cached"] is False
    export_path = Path(first_body["path"])
    # Corrupt the cached file without touching the artifact row/metadata.
    export_path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<fcpxml version="1.11"><broken/></fcpxml>\n',
        encoding="utf8",
    )
    second = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["cached"] is False
    assert body["version"] == first_body["version"] + 1
    assert body["validation"]["passed"] is True
    assert body["export_layout"] == "fcpxml_transitions"
    assert body["path"] != first_body["path"]
    assert Path(body["path"]).is_file()
