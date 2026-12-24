import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    approve_cut,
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
    assert transition_export["nle_import_verified_effects"] == ["Cross Dissolve"]
    assert transition_export["nle_unverified_effects"] == []
    assert transition_export["nle_import_caveats"] == []
    assert transition_export["nle_import_exact"] is True
    assert transition_export["nle_import_verification_level"] == "exact"
    assert "parameters not encoded" not in transition_export["nle_import_verified_with"]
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
    assert all(item["resolve_effect_name"] == "交叉叠化" for item in transitions)
    assert all(
        item["resolve_transition_type"] == "Cross Dissolve" for item in transitions
    )
    assert all(item["parameter_fidelity"] == "exact" for item in transitions)
    assert all(item["verification_level"] == "exact" for item in transitions)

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

    # EDL exports CMX 3600 DISSOLVE events using the same overlapping layout.
    edl = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert edl.status_code == 200, edl.text
    edl_body = edl.json()
    assert edl_body["export_layout"] == "edl_dissolves"
    assert edl_body["effects_not_exported"] == []
    assert edl_body["warning"] is None
    assert edl_body["timeline"]["total_frames"] == 126
    assert "126" in edl_body["content"].splitlines()[6]
    assert edl_body["validation"]["passed"] is True
    edl_export = edl_body["transition_export"]
    assert edl_export["mode"] == "edl_dissolve"
    assert edl_export["video_transitions_exported"] is True
    assert edl_export["edl_dissolve_exported"] is True
    # CMX 3600 dissolve EDL was imported into DaVinci Resolve Studio 21.2.0.5
    # headless: Cross Dissolve items landed at the exact offsets/durations,
    # with documented caveats (center alignment, offline clips, default
    # 1920x1080, no audio track).
    assert edl_export["nle_import_verified"] is True
    assert "EDL import" in edl_export["nle_import_verified_with"]
    assert "DaVinci Resolve Studio 21.2.0.5" in edl_export["nle_import_verified_with"]
    assert "caveats: center_aligned_offline_default_1080p_no_audio" in edl_export[
        "nle_import_verified_with"
    ]
    assert edl_export["nle_import_exact"] is False
    assert edl_export["nle_import_verification_level"] == "with_caveats"
    assert edl_export["nle_import_verified_effects"] == ["CROSS DISSOLVE"]
    assert edl_export["nle_unverified_effects"] == []
    assert edl_export["nle_import_caveats"] == [
        "center_aligned_offline_default_1080p_no_audio"
    ]
    assert len(edl_export["mappings"]) == 2
    assert {item["mapping"] for item in edl_export["mappings"]} == {
        "cmx3600_dissolve"
    }
    assert all(item["verified_in_nle"] is True for item in edl_export["mappings"])
    assert all(
        item["resolve_effect_name"] == "交叉叠化"
        and item["resolve_transition_type"] == "Cross Dissolve"
        and item["verification_level"] == "with_caveats"
        for item in edl_export["mappings"]
    )
    events = re.findall(r"^\d{3}.*$", edl_body["content"], re.MULTILINE)
    # Standard CMX 3600 two-line dissolves: zero-length C from line + D NNN to line.
    assert len(events) == 5
    assert events[0].split()[:4] == ["001", "AX", "V", "C"]
    assert events[1].split()[:8] == [
        "002",
        "AX",
        "V",
        "C",
        "00:00:01:12",
        "00:00:01:12",
        "00:00:01:12",
        "00:00:01:12",
    ]
    assert events[2].split()[:6] == [
        "002",
        "AX",
        "V",
        "D",
        "012",
        "00:00:00:00",
    ]
    assert events[3].split()[:8] == [
        "003",
        "AX",
        "V",
        "C",
        "00:00:01:18",
        "00:00:01:18",
        "00:00:03:06",
        "00:00:03:06",
    ]
    assert events[4].split()[:5] == ["003", "AX", "V", "D", "006"]
    assert edl_body["content"].count("* FROM CLIP NAME:") == 3
    assert edl_body["content"].count("* TO CLIP NAME:") == 2
    assert "* TO CLIP NAME: r2" in edl_body["content"]
    assert "* TO CLIP NAME: r3" in edl_body["content"]
    assert edl_body["content"].count("* EFFECT NAME:") == 2
    edl_checks = {
        check["name"]: check["passed"] for check in edl_body["validation"]["checks"]
    }
    assert edl_checks["dissolve_events_match"] is True
    assert edl_checks["dissolve_effect_names_match"] is True
    assert edl_checks["record_timecodes_continuous"] is True
    assert edl_checks["event_line_count_matches"] is True
    assert edl_checks["event_structure_valid"] is True
    edl_cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    ).json()
    assert edl_cached["cached"] is True
    assert edl_cached["validation"]["passed"] is True


def test_fcpxml_maps_fadeblack_fadewhite_wipe_and_slide_to_builtin_transitions(dclient):
    for rid in ("r1", "r2", "r3", "r4", "r5"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2", "r3", "r4", "r5"),
        tracks=[],
        clips=[
            {"render_id": rid, "total_frames": 48}
            for rid in ("r1", "r2", "r3", "r4", "r5")
        ],
        transitions=[
            {"type": "fadeblack", "duration_frames": 12},
            {"type": "fadewhite", "duration_frames": 10},
            {"type": "wipeleft", "duration_frames": 8},
            {"type": "slideleft", "duration_frames": 6},
        ],
    )
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["export_layout"] == "fcpxml_transitions"
    assert body["effects_not_exported"] == []
    assert body["timeline"]["total_frames"] == 240 - 36
    transition_export = body["transition_export"]
    assert transition_export["mode"] == "fcpxml_transition"
    assert transition_export["video_transitions_exported"] is True
    # Fade To Color and Wipe are verified in Resolve (as Dip To Color
    # Dissolve / Edge Wipe), but Slide is NOT: Resolve imports it as Edge
    # Wipe, so the mixed export stays unverified overall.
    assert transition_export["nle_import_verified"] is False
    assert transition_export["nle_import_exact"] is False
    assert transition_export["nle_import_verification_level"] == "unverified"
    assert transition_export["nle_import_verified_with"] is None
    assert transition_export["nle_import_verified_effects"] == [
        "Fade To Color",
        "Wipe",
    ]
    assert transition_export["nle_unverified_effects"] == ["Slide"]
    assert set(transition_export["nle_import_caveats"]) == {
        "colour_not_encoded",
        "direction_softness_not_encoded",
        "direction_not_encoded_resolve_substitutes_edge_wipe",
    }
    assert transition_export["count"] == 4
    assert transition_export["unsupported_types"] == []
    mappings = {item["type"]: item for item in transition_export["mappings"]}
    assert set(mappings) == {"fadeblack", "fadewhite", "wipeleft", "slideleft"}
    assert mappings["fadeblack"]["effect_name"] == "Fade To Color"
    assert mappings["fadeblack"]["effect_uid"] == "FxPlug:F779C565-486D-4633-8035-0374B4DB8F5C"
    assert mappings["fadeblack"]["mapping"] == "closest_builtin"
    assert mappings["fadeblack"]["verified_in_nle"] is True
    assert mappings["fadeblack"]["resolve_effect_name"] == "浸入颜色叠化"
    assert mappings["fadeblack"]["resolve_transition_type"] == "Dip To Color Dissolve"
    assert mappings["fadeblack"]["parameter_fidelity"] == "default_black_matches"
    assert mappings["fadeblack"]["verification_level"] == "exact"
    assert mappings["fadewhite"]["effect_name"] == "Fade To Color"
    assert mappings["fadewhite"]["verified_in_nle"] is True
    assert mappings["fadewhite"]["parameter_fidelity"] == "colour_not_encoded"
    assert mappings["fadewhite"]["verification_level"] == "with_caveats"
    assert mappings["wipeleft"]["effect_name"] == "Wipe"
    assert mappings["wipeleft"]["effect_uid"] == "FxPlug:857E2FBA-98DB-411B-A88C-CE6ABC1F65D8"
    assert mappings["wipeleft"]["verified_in_nle"] is True
    assert mappings["wipeleft"]["resolve_effect_name"] == "边缘划像"
    assert mappings["wipeleft"]["resolve_transition_type"] == "Edge Wipe"
    assert mappings["wipeleft"]["parameter_fidelity"] == "direction_softness_not_encoded"
    assert mappings["wipeleft"]["verification_level"] == "with_caveats"
    assert mappings["slideleft"]["effect_name"] == "Slide"
    assert mappings["slideleft"]["effect_uid"] == "FxPlug:6AAB0D54-FCD8-4EBD-A62D-D352A5ED1648"
    # Resolve substitutes Edge Wipe for the FCP Slide effect; unverified.
    assert mappings["slideleft"]["verified_in_nle"] is False
    assert mappings["slideleft"]["verification_level"] == "unverified"
    assert mappings["slideleft"]["resolve_effect_name"] == "边缘划像"
    assert mappings["slideleft"]["resolve_transition_type"] == "Edge Wipe"
    assert (
        mappings["slideleft"]["parameter_fidelity"]
        == "direction_not_encoded_resolve_substitutes_edge_wipe"
    )
    transitions = body["timeline"]["transitions"]
    assert [item["effect_name"] for item in transitions] == [
        "Fade To Color",
        "Fade To Color",
        "Wipe",
        "Slide",
    ]
    assert [item["resolve_effect_name"] for item in transitions] == [
        "浸入颜色叠化",
        "浸入颜色叠化",
        "边缘划像",
        "边缘划像",
    ]
    assert [item["verified_in_nle"] for item in transitions] == [
        True,
        True,
        True,
        False,
    ]
    assert [item["verification_level"] for item in transitions] == [
        "exact",
        "with_caveats",
        "with_caveats",
        "unverified",
    ]
    root = ET.fromstring(body["content"])
    effects = root.findall("./resources/effect")
    # fadeblack and fadewhite share the same Fade To Color effect resource.
    assert [(effect.get("name"), effect.get("uid")) for effect in effects] == [
        ("Fade To Color", "FxPlug:F779C565-486D-4633-8035-0374B4DB8F5C"),
        ("Wipe", "FxPlug:857E2FBA-98DB-411B-A88C-CE6ABC1F65D8"),
        ("Slide", "FxPlug:6AAB0D54-FCD8-4EBD-A62D-D352A5ED1648"),
    ]
    xml_transitions = root.findall(".//transition")
    assert [item.get("name") for item in xml_transitions] == [
        "Fade To Color",
        "Fade To Color",
        "Wipe",
        "Slide",
    ]
    refs = [item.find("filter-video").get("ref") for item in xml_transitions]
    assert refs[0] == refs[1] and refs[2] != refs[0] and refs[3] != refs[0]
    assert body["validation"]["passed"] is True
    checks = {check["name"]: check["passed"] for check in body["validation"]["checks"]}
    assert checks["transition_effect_uids_match"] is True


def test_fcpxml_mixed_cross_dissolve_and_builtin_reports_partial_verification(dclient):
    for rid in ("r1", "r2", "r3"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2", "r3"),
        tracks=[],
        clips=[{"render_id": rid, "total_frames": 48} for rid in ("r1", "r2", "r3")],
        transitions=[
            {"type": "fade", "duration_frames": 12},
            {"type": "slideleft", "duration_frames": 6},
        ],
    )
    body = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    assert body["export_layout"] == "fcpxml_transitions"
    transition_export = body["transition_export"]
    assert transition_export["nle_import_verified"] is False
    assert transition_export["nle_import_exact"] is False
    assert transition_export["nle_import_verification_level"] == "unverified"
    assert transition_export["nle_import_verified_with"] is None
    assert transition_export["nle_import_verified_effects"] == ["Cross Dissolve"]
    assert transition_export["nle_unverified_effects"] == ["Slide"]
    assert transition_export["count"] == 2
    assert body["validation"]["passed"] is True


def test_fcpxml_and_edl_fall_back_when_mapping_is_missing(dclient, monkeypatch):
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
        transitions=[{"type": "wipeleft", "duration_frames": 12}],
    )
    original_map = dict(export_module.FCPXML_TRANSITION_MAP)
    monkeypatch.setattr(
        export_module,
        "FCPXML_TRANSITION_MAP",
        {key: value for key, value in original_map.items() if key != "wipeleft"},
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
    # EDL for wipe/slide (no faithful CMX 3600 mapping here) also uses the
    # truthful approximate hard-cut fallback.
    monkeypatch.setattr(export_module, "FCPXML_TRANSITION_MAP", original_map)
    edl = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert edl.status_code == 200, edl.text
    edl_body = edl.json()
    assert edl_body["export_layout"] == "approximate_hard_cut_1x"
    assert edl_body["effects_not_exported"] == ["transitions"]
    assert edl_body["transition_export"]["mode"] == "approximate_hard_cut"
    assert edl_body["transition_export"]["unsupported_types"] == ["wipeleft"]
    assert edl_body["timeline"]["total_frames"] == 96
    assert not re.search(r"\bD\s+\d{3}\b", edl_body["content"])
    assert edl_body["validation"]["passed"] is True


def test_edl_dissolve_export_and_wipe_fallback(dclient):
    for rid in ("r1", "r2", "r3"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("r1", "r2", "r3"),
        tracks=[],
        clips=[{"render_id": rid, "total_frames": 48} for rid in ("r1", "r2", "r3")],
        transitions=[
            {"type": "fade", "duration_frames": 12},
            {"type": "fadeblack", "duration_frames": 6},
        ],
    )
    response = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["export_layout"] == "edl_dissolves"
    assert body["effects_not_exported"] == []
    assert body["timeline"]["total_frames"] == 126
    transition_export = body["transition_export"]
    assert transition_export["mode"] == "edl_dissolve"
    assert transition_export["video_transitions_exported"] is True
    assert transition_export["edl_dissolve_exported"] is True
    assert transition_export["edl_standard"] == "CMX 3600"
    assert transition_export["nle_import_verified"] is False
    assert transition_export["unsupported_types"] == []
    assert transition_export["nle_import_verified_effects"] == ["CROSS DISSOLVE"]
    assert transition_export["nle_unverified_effects"] == ["DIP TO BLACK"]
    assert set(transition_export["nle_import_caveats"]) == {
        "center_aligned_offline_default_1080p_no_audio",
        "dip_colour_not_represented",
    }
    assert [item["edl_effect_name"] for item in body["timeline"]["transitions"]] == [
        "CROSS DISSOLVE",
        "DIP TO BLACK",
    ]
    mappings = {item["type"]: item for item in transition_export["mappings"]}
    assert mappings["fade"]["mapping"] == "cmx3600_dissolve"
    assert mappings["fade"]["verified_in_nle"] is True
    assert mappings["fade"]["resolve_effect_name"] == "交叉叠化"
    assert mappings["fade"]["resolve_transition_type"] == "Cross Dissolve"
    assert mappings["fade"]["verification_level"] == "with_caveats"
    assert mappings["fadeblack"]["mapping"] == "approximate_dissolve"
    assert mappings["fadeblack"]["verified_in_nle"] is False
    assert mappings["fadeblack"]["resolve_effect_name"] == "交叉叠化"
    assert mappings["fadeblack"]["parameter_fidelity"] == "dip_colour_not_represented"
    assert mappings["fadeblack"]["verification_level"] == "unverified"
    assert transition_export["nle_import_exact"] is False
    assert transition_export["nle_import_verification_level"] == "unverified"
    lines = body["content"].splitlines()
    event_lines = [line for line in lines if re.match(r"^\d{3}\s+", line)]
    assert len(event_lines) == 5
    assert event_lines[0].split()[:4] == ["001", "AX", "V", "C"]
    # Event 002: zero-length C for outgoing r1 at 36 frames, then D 012 for r2.
    assert event_lines[1].split()[:8] == [
        "002",
        "AX",
        "V",
        "C",
        "00:00:01:12",
        "00:00:01:12",
        "00:00:01:12",
        "00:00:01:12",
    ]
    assert event_lines[2].split()[:6] == [
        "002",
        "AX",
        "V",
        "D",
        "012",
        "00:00:00:00",
    ]
    assert event_lines[2].split()[6:] == [
        "00:00:01:18",
        "00:00:01:12",
        "00:00:03:06",
    ]
    # Event 003: zero-length C for outgoing r2 at 78 frames, then D 006 for r3.
    assert event_lines[3].split()[:8] == [
        "003",
        "AX",
        "V",
        "C",
        "00:00:01:18",
        "00:00:01:18",
        "00:00:03:06",
        "00:00:03:06",
    ]
    assert event_lines[4].split()[:5] == ["003", "AX", "V", "D", "006"]
    assert "01:00" not in body["content"]
    assert "* EFFECT NAME: CROSS DISSOLVE" in lines
    assert "* EFFECT NAME: DIP TO BLACK" in lines
    assert "* FROM CLIP NAME: r1" in lines
    assert "* TO CLIP NAME: r2" in lines
    assert "* TO CLIP NAME: r3" in lines
    checks = {check["name"]: check["passed"] for check in body["validation"]["checks"]}
    assert body["validation"]["passed"] is True
    assert checks["dissolve_events_match"] is True
    assert checks["dissolve_effect_names_match"] is True
    assert checks["transition_duration_fields_valid"] is True
    assert checks["event_line_count_matches"] is True
    assert checks["event_structure_valid"] is True
    cached = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "edl"}
    ).json()
    assert cached["cached"] is True
    assert cached["export_layout"] == "edl_dissolves"

    # Wipe/slide remain approximate in EDL (no CMX 3600 mapping).
    for rid in ("w1", "w2"):
        seed_render(dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes"))
    create_approved_cut(
        dclient,
        ("w1", "w2"),
        tracks=[],
        clips=[
            {"render_id": "w1", "total_frames": 48},
            {"render_id": "w2", "total_frames": 48},
        ],
        transitions=[{"type": "wipeleft", "duration_frames": 12}],
    )
    # Use explicit cut_id because the newest cut is now the wipe cut.
    wipe_cut = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"][-1]
    wipe = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export",
        params={"format": "edl", "cut_id": wipe_cut["id"]},
    )
    assert wipe.status_code == 200, wipe.text
    wipe_body = wipe.json()
    assert wipe_body["export_layout"] == "approximate_hard_cut_1x"
    assert wipe_body["effects_not_exported"] == ["transitions"]
    assert wipe_body["transition_export"]["unsupported_types"] == ["wipeleft"]
    assert wipe_body["transition_export"]["mappings"][0]["mapping"] == "unsupported"
    assert wipe_body["validation"]["passed"] is True


def test_transition_mapping_table_matches_resolve_verification():
    """Per-class Resolve verification results recorded in the mapping table.

    FCPXML (DaVinci Resolve Studio 21.2.0.5 headless, internal-host 2026-12-22):
    all 12 types imported at the exact offsets/durations; Cross Dissolve,
    Dip To Color Dissolve (Fade To Color) and Edge Wipe (Wipe) are verified,
    while FCP Slide was imported as Edge Wipe (not a slide) and stays
    unverified.  EDL dissolves imported as Cross Dissolve with caveats;
    fadeblack/fadewhite remain approximate (the DIP TO BLACK/WHITE comment
    is ignored by Resolve).
    """
    import app.delivery.resolve_export as export_module

    expected_fcpxml = {
        "fade": ("Cross Dissolve", "交叉叠化", "Cross Dissolve", True, "exact"),
        "dissolve": (
            "Cross Dissolve",
            "交叉叠化",
            "Cross Dissolve",
            True,
            "exact",
        ),
        "fadeblack": (
            "Fade To Color",
            "浸入颜色叠化",
            "Dip To Color Dissolve",
            True,
            "default_black_matches",
        ),
        "fadewhite": (
            "Fade To Color",
            "浸入颜色叠化",
            "Dip To Color Dissolve",
            True,
            "colour_not_encoded",
        ),
        "wipeleft": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "wiperight": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "wipeup": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "wipedown": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "smoothleft": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "smoothright": (
            "Wipe",
            "边缘划像",
            "Edge Wipe",
            True,
            "direction_softness_not_encoded",
        ),
        "slideleft": (
            "Slide",
            "边缘划像",
            "Edge Wipe",
            False,
            "direction_not_encoded_resolve_substitutes_edge_wipe",
        ),
        "slideright": (
            "Slide",
            "边缘划像",
            "Edge Wipe",
            False,
            "direction_not_encoded_resolve_substitutes_edge_wipe",
        ),
    }
    assert set(export_module.FCPXML_TRANSITION_MAP) == set(expected_fcpxml)
    for transition_type, expected in expected_fcpxml.items():
        entry = export_module._transition_mapping_entry("fcpxml", transition_type)
        assert (
            entry["effect_name"],
            entry["resolve_effect_name"],
            entry["resolve_transition_type"],
            entry["verified_in_nle"],
            entry["parameter_fidelity"],
        ) == expected, transition_type
        if not expected[3]:
            assert entry["verification_level"] == "unverified"
        elif expected[4] in ("exact", "default_black_matches"):
            assert entry["verification_level"] == "exact"
        else:
            assert entry["verification_level"] == "with_caveats"

    # Only Slide remains unverified in FCPXML.
    assert export_module.FCPXML_EFFECTS["cross_dissolve"]["verified_in_nle"] is True
    assert export_module.FCPXML_EFFECTS["fade_to_color"]["verified_in_nle"] is True
    assert export_module.FCPXML_EFFECTS["wipe"]["verified_in_nle"] is True
    assert export_module.FCPXML_EFFECTS["slide"]["verified_in_nle"] is False
    assert all(
        spec["verified_in_nle"] for key, spec in export_module.FCPXML_EFFECTS.items()
        if key != "slide"
    )

    expected_edl = {
        "fade": ("CROSS DISSOLVE", True, "交叉叠化", "Cross Dissolve"),
        "dissolve": ("CROSS DISSOLVE", True, "交叉叠化", "Cross Dissolve"),
        "fadeblack": ("DIP TO BLACK", False, "交叉叠化", "Cross Dissolve"),
        "fadewhite": ("DIP TO WHITE", False, "交叉叠化", "Cross Dissolve"),
    }
    for transition_type, expected in expected_edl.items():
        entry = export_module._transition_mapping_entry("edl", transition_type)
        assert (
            entry["effect_name"],
            entry["verified_in_nle"],
            entry["resolve_effect_name"],
            entry["resolve_transition_type"],
        ) == expected, transition_type
        assert entry["verification_level"] == (
            "with_caveats" if expected[1] else "unverified"
        )
    assert (
        export_module._transition_mapping_entry("edl", "fadeblack")[
            "parameter_fidelity"
        ]
        == "dip_colour_not_represented"
    )
    assert (
        export_module._transition_mapping_entry("edl", "fade")["parameter_fidelity"]
        == "center_aligned_offline_default_1080p_no_audio"
    )
    assert (
        export_module._transition_mapping_entry("edl", "wipeleft")["verified_in_nle"]
        is False
    )


def test_single_transition_export_verification_levels(dclient):
    """Top-level nle_import_exact / verification_level per single-type export."""
    for rid in ("r1", "r2"):
        seed_render(
            dclient, rid, path=make_file(dclient, f"clips/{rid}.mp4", f"{rid}-bytes")
        )

    exports = []

    def export(transition_type: str, fmt: str) -> tuple[dict, dict]:
        cut = create_cut(
            dclient,
            ("r1", "r2"),
            tracks=[],
            clips=[
                {"render_id": "r1", "total_frames": 48},
                {"render_id": "r2", "total_frames": 48},
            ],
            transitions=[{"type": transition_type, "duration_frames": 12}],
        )
        approve_cut(dclient, cut["id"], cut["version"])
        response = dclient.get(
            f"{BASE}/episodes/{EP}/resolve-export",
            params={"format": fmt, "cut_id": cut["id"]},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["export_layout"] == (
            "fcpxml_transitions" if fmt == "fcpxml" else "edl_dissolves"
        )
        exports.append(body)
        return body["transition_export"], body["timeline"]["transitions"][0]

    te, tr = export("fade", "fcpxml")
    assert te["nle_import_verified"] is True
    assert te["nle_import_exact"] is True
    assert te["nle_import_verification_level"] == "exact"
    assert te["nle_import_caveats"] == []
    assert "parameters not encoded" not in te["nle_import_verified_with"]
    assert tr["verification_level"] == "exact"

    te, tr = export("fadeblack", "fcpxml")
    assert te["nle_import_verified"] is True
    assert te["nle_import_exact"] is True
    assert te["nle_import_verification_level"] == "exact"
    assert te["nle_import_caveats"] == []
    assert te["mappings"][0]["parameter_fidelity"] == "default_black_matches"
    assert "parameters not encoded" not in te["nle_import_verified_with"]
    assert tr["verification_level"] == "exact"

    te, tr = export("fadewhite", "fcpxml")
    assert te["nle_import_verified"] is True
    assert te["nle_import_exact"] is False
    assert te["nle_import_verification_level"] == "with_caveats"
    assert te["nle_import_caveats"] == ["colour_not_encoded"]
    assert te["nle_import_verified_with"].endswith(
        "parameters not encoded: colour_not_encoded"
    )
    assert tr["verification_level"] == "with_caveats"

    te, tr = export("wipeleft", "fcpxml")
    assert te["nle_import_verified"] is True
    assert te["nle_import_exact"] is False
    assert te["nle_import_verification_level"] == "with_caveats"
    assert te["nle_import_caveats"] == ["direction_softness_not_encoded"]
    assert te["nle_import_verified_with"].endswith(
        "parameters not encoded: direction_softness_not_encoded"
    )
    assert tr["verification_level"] == "with_caveats"

    te, tr = export("slideleft", "fcpxml")
    assert te["nle_import_verified"] is False
    assert te["nle_import_exact"] is False
    assert te["nle_import_verification_level"] == "unverified"
    assert te["nle_import_verified_with"] is None
    assert te["nle_import_caveats"] == [
        "direction_not_encoded_resolve_substitutes_edge_wipe"
    ]
    assert tr["verification_level"] == "unverified"

    for transition_type in ("fade", "dissolve"):
        te, tr = export(transition_type, "edl")
        assert te["nle_import_verified"] is True
        assert te["nle_import_exact"] is False
        assert te["nle_import_verification_level"] == "with_caveats"
        assert te["nle_import_caveats"] == [
            "center_aligned_offline_default_1080p_no_audio"
        ]
        assert te["nle_import_verified_with"].endswith(
            "caveats: center_aligned_offline_default_1080p_no_audio"
        )
        assert tr["verification_level"] == "with_caveats"

    for transition_type in ("fadeblack", "fadewhite"):
        te, tr = export(transition_type, "edl")
        assert te["nle_import_verified"] is False
        assert te["nle_import_exact"] is False
        assert te["nle_import_verification_level"] == "unverified"
        assert te["nle_import_verified_with"] is None
        assert te["nle_import_caveats"] == ["dip_colour_not_represented"]
        assert tr["verification_level"] == "unverified"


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
