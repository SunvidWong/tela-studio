import hashlib
import json
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    add_review,
    approve_cut,
    create_approved_cut,
    create_cut,
    delivery_audit_report,
    make_delivery_client,
    make_file,
    seed_audio_asset,
    seed_render,
    seed_voice,
)

from app.audio.contracts import EpisodeTracks
from app.delivery.audit import verify_delivered_checksums
from app.delivery.licensing import (
    audio_expectation,
    evaluate_license_gate,
    strict_audio_license_violations,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _deliver_ready(dclient, *, tracks=None, render_ids=("r1",), clips=None):
    cut = create_approved_cut(
        dclient, render_ids, tracks=tracks, clips=clips
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    return cut


def test_deliver_gates_cut_missing_draft_and_stale(dclient):
    no_cut = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={})
    assert no_cut.status_code == 409
    body = no_cut.json()
    assert body["code"] == "delivery_gate_failed"
    assert body["details"]["reasons"][0]["code"] == "cut_not_frozen"
    assert body["details"]["gates"][0]["gate"] == "cut_frozen"
    assert body["details"]["gates"][0]["passed"] is False

    draft = create_cut(dclient, ("r1",))
    draft_deliver = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": draft["id"]}
    )
    assert draft_deliver.status_code == 409
    reasons = draft_deliver.json()["details"]["reasons"]
    assert any(reason["code"] == "cut_not_frozen" for reason in reasons)

    cut = _deliver_ready(
        dclient,
            tracks=[{"type": "music", "asset_id": "m1", "version": 1}],
    )
    # Change episode tracks after freeze -> frozen cut becomes stale.
    patch = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 1,
            "tracks": [{"type": "music", "asset_id": "m2", "version": 1}],
        },
    )
    assert patch.status_code == 200
    stale_deliver = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert stale_deliver.status_code == 409
    detail = stale_deliver.json()["details"]
    assert any(reason["code"] == "stale_tracks" for reason in detail["reasons"])
    gate_map = {gate["gate"]: gate for gate in detail["gates"]}
    assert gate_map["tracks_fresh"]["passed"] is False
    assert gate_map["q3_review"]["passed"] is True


def test_deliver_gates_q3_variants(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(dclient, ("r1",))
    missing = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert missing.status_code == 409
    reasons = missing.json()["details"]["reasons"]
    q3_reason = next(r for r in reasons if r["gate"] == "q3_review")
    assert q3_reason["code"] == "q3_review_not_passed"
    assert q3_reason["q3"]["passed"] is False

    add_review(
        dclient,
            cut["id"],
        cut["version"],
        verdict="fail",
        reviewer="bob",
        review_id="rv_fail",
    )
    failed = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"]},
    )
    assert failed.status_code == 409
    q3 = next(
        r for r in failed.json()["details"]["reasons"] if r["gate"] == "q3_review"
    )["q3"]
    assert q3["verdict"] == "fail" and q3["passed"] is False

    # A pass for an older cut version does not carry over to the current version.
    add_review(
        dclient,
            cut["id"],
        cut["version"] - 1,
        verdict="pass",
        reviewer="alice",
        review_id="rv_old_pass",
    )
    stale_review = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert stale_review.status_code == 409
    q3_old = next(
        r
        for r in stale_review.json()["details"]["reasons"]
        if r["gate"] == "q3_review"
    )["q3"]
    assert q3_old["version_matches"] is True  # current-version fail row still decides
    assert q3_old["verdict"] == "fail"
    assert q3_old["passed"] is False

    # A cut whose only Q3 review is for an older version never reuses it.
    old_cut = create_cut(dclient, ("r1",))
    old_approved = approve_cut(dclient, old_cut["id"], old_cut["version"])
    add_review(
        dclient,
            old_approved["id"],
        old_approved["version"] - 1,
        verdict="pass",
        reviewer="alice",
        review_id="rv_only_old_pass",
    )
    old_only = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": old_approved["id"]}
    )
    assert old_only.status_code == 409
    old_q3 = next(
        r for r in old_only.json()["details"]["reasons"] if r["gate"] == "q3_review"
    )["q3"]
    assert old_q3["version_matches"] is False
    assert old_q3["passed"] is False
    assert old_q3["expected_version"] == old_approved["version"] - 1
    assert old_q3["current_version"] == old_approved["version"]

    add_review(
        dclient,
            cut["id"],
        cut["version"],
        verdict="unsure",
        reviewer="bob",
        review_id="rv_unsure",
    )
    unsure = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert unsure.status_code == 409

    add_review(
        dclient,
            cut["id"],
        cut["version"],
        verdict="pass",
        reviewer="alice",
        review_id="rv_pass_current",
    )
    ok = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["review"]["q3"]["passed"] is True
    assert ok.json()["review"]["q3"]["reviewer"] == "alice"

    # pass-flagged is accepted as passing and flagged in the report.
    new_cut = create_cut(dclient, ("r1",))
    approved = approve_cut(dclient, new_cut["id"], new_cut["version"])
    add_review(
        dclient,
            approved["id"],
        approved["version"],
        verdict="pass-flagged",
        reviewer="carol",
        review_id="rv_flagged",
    )
    flagged = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": approved["id"]}
    )
    assert flagged.status_code == 200, flagged.text
    assert flagged.json()["review"]["q3"]["verdict"] == "pass-flagged"


def test_deliver_gate_license_unverified_and_voice_consent(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    m1_file = make_file(dclient, "audio/m1.wav", "music-bytes")
    d1_file = make_file(dclient, "audio/d1.wav", "dialogue-bytes")
    cut = create_approved_cut(
        dclient,
            ("r1",),
        tracks=[
            {"type": "music", "asset_id": "m1", "version": 1, "path": m1_file},
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": d1_file},
        ],
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    seed_audio_asset(dclient, "m1", license_status="verified", path="/m1.wav")
    seed_audio_asset(dclient, "d1", license_status="unverified", path="/d1.wav")
    blocked = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert blocked.status_code == 409
    detail = blocked.json()["details"]
    reason_codes = [reason["code"] for reason in detail["reasons"]]
    assert "license_unverified" in reason_codes
    license_reason = next(r for r in detail["reasons"] if r["code"] == "license_unverified")
    assert license_reason["asset_id"] == "d1"
    assert license_reason["license_status"] == "unverified"
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["passed"] is False
    assert gate["detail"]["assets_checked"] == 2

    # Clear the license but revoke voice consent -> still blocked.
    seed_voice(dclient, "v1", status="active")
    with dclient.app.state.db.write() as db:
        db.execute(
            "UPDATE audio_asset SET license_status='confirmed', voice_id='v1' WHERE id='d1'"
        )
    seed_voice(dclient, "v1", revoked_at="2026-01-01T00:00:00Z", status="revoked")
    revoked = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert revoked.status_code == 409
    assert any(
        reason["code"] == "voice_consent_revoked"
        for reason in revoked.json()["details"]["reasons"]
    )

    seed_voice(dclient, "v1", status="active")
    ok = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["license"]["passed"] is True
    assert ok.json()["license"]["assets_checked"] == 2


def test_deliver_empty_audio_asset_table_strict_blocks_auto_passes_with_gate_note(
    dclient,
):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    m_file = make_file(dclient, "audio/m.wav", "music-bytes")
    cut = _deliver_ready(
        dclient,
        tracks=[
            {
                "type": "music",
                "asset_id": "m-missing-row",
                "version": 1,
                "path": m_file,
            }
        ],
    )

    # Strict delivery may not skip audio license verification when audio is
    # expected: 0 audio_asset rows is a blocking gate failure.
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict"},
    )
    assert strict.status_code == 409, strict.text
    assert strict.json()["code"] == "delivery_gate_failed"
    detail = strict.json()["details"]
    assert detail["mode"] == "strict"
    reason = next(
        r for r in detail["reasons"] if r["gate"] == "audio_license"
    )
    assert reason["code"] == "license_skipped_no_assets"
    assert reason["audio_expected_reason"] == "lanes:music"
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["passed"] is False
    assert gate["detail"]["skipped_no_assets"] is True
    assert gate["detail"]["strict_blocked"] is True
    assert gate["detail"]["assets_checked"] == 0
    assert gate["detail"]["assets_table_rows"] == 0
    assert gate["detail"]["audio_expected"] is True
    assert gate["detail"]["violations"][0]["code"] == "license_skipped_no_assets"
    with dclient.app.state.db.connect() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM delivery_receipt").fetchone()[0]
            == 0
        )

    # Auto mode keeps the legacy pass-with-note contract, but marks explicitly
    # that no audio assets were checked.
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 200, response.text
    license_info = response.json()["license"]
    assert license_info["passed"] is True
    assert license_info["assets_checked"] == 0
    assert license_info["assets_table_rows"] == 0
    assert license_info["skipped_no_assets"] is True
    assert license_info["audio_expected"] is True
    assert license_info["audio_expected_reason"] == "lanes:music"
    assert "0 rows" in license_info["note"]
    assert license_info["unresolved"][0]["asset_id"] == "m-missing-row"


def test_deliver_strict_allows_native_engine_audio_with_skipped_note(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = _deliver_ready(dclient)
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict"},
    )
    # The audio_license gate passes (native engine audio has no per-asset
    # registration path); the dummy media only fails later at materialization.
    assert strict.status_code == 409, strict.text
    detail = strict.json()["details"]
    assert all(reason["gate"] != "audio_license" for reason in detail["reasons"])
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["passed"] is True
    assert gate["detail"]["audio_expected"] is True
    assert gate["detail"]["audio_expected_reason"] == "native_engine_audio"
    assert gate["detail"]["skipped_no_assets"] is True
    assert gate["detail"]["assets_table_rows"] == 0
    assert "native engine audio" in gate["detail"]["note"]

    auto = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert auto.status_code == 200, auto.text
    license_info = auto.json()["license"]
    assert license_info["passed"] is True
    assert license_info["skipped_no_assets"] is True
    assert license_info["audio_expected"] is True
    assert license_info["audio_expected_reason"] == "native_engine_audio"
    assert "native engine audio" in license_info["note"]


def test_deliver_strict_allows_unregistered_native_lane_with_verified_dialogue(
    dclient,
):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    d_file = make_file(dclient, "audio/d.wav", "dialogue-bytes")
    n_file = make_file(dclient, "audio/n.wav", "native-bytes")
    seed_audio_asset(dclient, "d1", license_status="verified", type="dialogue")
    cut = _deliver_ready(
        dclient,
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": d_file},
            {
                "type": "native",
                "asset_id": "native-mix",
                "version": 1,
                "path": n_file,
            },
        ],
    )
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict"},
    )
    assert strict.status_code == 409, strict.text
    detail = strict.json()["details"]
    assert all(reason["gate"] != "audio_license" for reason in detail["reasons"])
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["passed"] is True
    assert gate["detail"]["audio_expected_reason"] == "lanes:dialogue"
    assert gate["detail"]["assets_checked"] == 1
    assert gate["detail"]["referenced_assets_checked"] == 1
    assert gate["detail"]["skipped_no_assets"] is False
    assert {
        item["asset_id"] for item in gate["detail"]["unresolved"]
    } == {"native-mix"}


def test_license_gate_episode_linked_asset_does_not_satisfy_strict_cut_lanes(dclient):
    with dclient.app.state.db.write() as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(audio_asset)")}
        if "episode_id" not in columns:
            db.execute("ALTER TABLE audio_asset ADD COLUMN episode_id TEXT")
        db.execute(
            """INSERT OR REPLACE INTO audio_asset(
                   id,type,version,path,license_status,status,episode_id)
               VALUES('linked','music',1,'/linked.wav','verified','ready',?)""",
            (EP,),
        )
    tracks = EpisodeTracks.from_json(
        '[{"type":"music","asset_id":"missing-lane-asset","version":1}]'
    )
    with dclient.app.state.db.connect() as db:
        result = evaluate_license_gate(db, tracks, episode_id=EP, policy="native")
    assert result["passed"] is True
    assert result["assets_checked"] == 1
    assert result["referenced_assets_checked"] == 0
    assert result["audio_expected"] is True
    assert result["audio_expected_reason"] == "lanes:music"
    assert "episode-linked" in result["note"]
    violations = strict_audio_license_violations(result)
    assert [item["code"] for item in violations] == ["license_skipped_no_assets"]
    assert violations[0]["referenced_assets_checked"] == 0


def test_audio_expectation_native_lanes_and_reserved_no_audio_branch():
    native_only = EpisodeTracks.from_json(
        '[{"type":"native","asset_id":"n1","version":1}]'
    )
    assert audio_expectation(native_only, "external_dub") == (
        True,
        "native_engine_audio",
    )
    empty = EpisodeTracks(())
    assert audio_expectation(empty, "native") == (True, "native_engine_audio")
    assert audio_expectation(empty, "native_music_off") == (
        True,
        "native_engine_audio",
    )
    assert audio_expectation(empty, "external_dub") == (
        True,
        "audio_policy:external_dub",
    )
    assert audio_expectation(empty, "silent") == (False, "no_audio_expected")
    mixed = EpisodeTracks.from_json(
        '[{"type":"native","asset_id":"n1","version":1},'
        '{"type":"dialogue","asset_id":"d1","version":1}]'
    )
    assert audio_expectation(mixed, "native") == (True, "lanes:dialogue")


def test_deliver_strict_requires_all_referenced_track_assets_registered(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    m_file = make_file(dclient, "audio/m.wav", "music-bytes")
    # audio_asset has rows, but none matches the track referenced by the cut.
    seed_audio_asset(dclient, "unrelated", license_status="verified")
    cut = _deliver_ready(
        dclient,
        tracks=[
            {
                "type": "music",
                "asset_id": "m-missing-row",
                "version": 1,
                "path": m_file,
            }
        ],
    )
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict"},
    )
    assert strict.status_code == 409, strict.text
    detail = strict.json()["details"]
    reason = next(
        r for r in detail["reasons"] if r["gate"] == "audio_license"
    )
    assert reason["code"] == "license_skipped_no_assets"
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["detail"]["assets_table_rows"] == 1
    assert gate["detail"]["assets_checked"] == 0
    assert gate["detail"]["unresolved"][0]["asset_id"] == "m-missing-row"

    # One verified asset does not mask a second, unregistered lane.
    d_file = make_file(dclient, "audio/d.wav", "dialogue-bytes")
    seed_audio_asset(dclient, "d1", license_status="verified", type="dialogue")
    partial_cut = _deliver_ready(
        dclient,
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": d_file},
            {
                "type": "music",
                "asset_id": "m-missing-row",
                "version": 1,
                "path": m_file,
            },
        ],
    )
    partial = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": partial_cut["id"], "mode": "strict"},
    )
    assert partial.status_code == 409, partial.text
    detail = partial.json()["details"]
    reason = next(
        r for r in detail["reasons"] if r["gate"] == "audio_license"
    )
    assert reason["code"] == "license_asset_unregistered"
    assert reason["asset_id"] == "m-missing-row"
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["detail"]["assets_checked"] == 1
    assert gate["detail"]["skipped_no_assets"] is False
    assert gate["detail"]["strict_blocked"] is True


def test_deliver_success_manifest_audit_checksums_event_replay(dclient):
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    d1 = make_file(dclient, "audio/d1.wav", "dialogue-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = _deliver_ready(
        dclient,
            tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": d1},
            {"type": "music", "asset_id": "m1", "version": 1, "path": m1},
        ],
        clips=[{"render_id": "r1", "trim_head_frames": 24}],
    )
    seed_audio_asset(dclient, "m1", license_status="verified", path=m1)
    seed_audio_asset(dclient, "d1", license_status="verified", path=d1)
    # Record a clean dialogue check so the audit report includes it.
    dialogue = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={
            "cut_id": cut["id"],
            "transcript": [
                {"start_sec": 0.0, "end_sec": 5.0, "text": "Hello Ollie let us begin"},
                {"start_sec": 5.2, "end_sec": 11.0, "text": "Great work today"},
            ],
        },
    )
    assert dialogue.status_code == 200
    dialogue_version = dialogue.json()["version"]

    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
        headers={"Idempotency-Key": "dlv-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["idempotent_replay"] is False
    assert body["version"] == 1
    assert body["cut"]["id"] == cut["id"]
    assert body["cut"]["version"] == cut["version"]
    gate_map = {gate["gate"]: gate for gate in body["gates"]}
    assert set(gate_map) == {"cut_frozen", "tracks_fresh", "q3_review", "audio_license"}
    assert all(gate["passed"] for gate in gate_map.values())
    assert body["review"]["q3"]["passed"] is True
    assert body["review"]["reject_count"] == 0
    assert body["license"]["passed"] is True
    assert body["subtitles"]["cues"] == 2
    assert body["subtitles"]["srt_source_artifact_id"]

    deliverables = body["deliverables"]
    delivery_dir = Path(deliverables["manifest"]["path"]).parent
    assert delivery_dir.is_relative_to(dclient.tmp_path)
    assert delivery_dir.name == "v1"
    for key in ("full_subs", "full_nosubs", "srt", "ass", "audit_report", "manifest", "checksums"):
        entry = deliverables[key]
        path = Path(entry["path"])
        assert path.is_file(), key
        assert entry["sha256"] == _sha256(path), key
        assert entry["url"].startswith(f"{BASE}/episodes/{EP}/artifacts/")
    assert len(deliverables["stems"]) == 2
    for stem in deliverables["stems"]:
        assert stem["placeholder"] is True
        meta_path = Path(stem["metadata_path"])
        assert meta_path.is_file()
        assert stem["metadata_sha256"] == _sha256(meta_path)
        assert stem["source_path"] in (m1, d1)
        assert stem["source_exists"] is True
        assert stem["stem_path"].endswith(".wav")
    full_subs = json.loads(Path(deliverables["full_subs"]["path"]).read_text(encoding="utf8"))
    assert full_subs["placeholder"] is True and full_subs["kind"] == "full_subs"
    nosubs = json.loads(Path(deliverables["full_nosubs"]["path"]).read_text(encoding="utf8"))
    assert nosubs["kind"] == "full_nosubs"
    srt_text = Path(deliverables["srt"]["path"]).read_text(encoding="utf8")
    ass_text = Path(deliverables["ass"]["path"]).read_text(encoding="utf8")
    assert "Hello Ollie, let us begin." in srt_text
    assert "[Events]" in ass_text

    # Checksums cover every delivered file and match actual bytes.
    checksum_files = body["checksums"]["files"]
    for key in ("full_subs", "full_nosubs", "srt", "ass", "audit_report", "manifest", "checksums"):
        relative = deliverables[key]["relative"]
        assert checksum_files[relative] == _sha256(deliverables[key]["path"])
    for stem in deliverables["stems"]:
        relative = f"stems/{Path(stem['metadata_path']).name}"
        assert checksum_files[relative] == stem["metadata_sha256"]
    checksums_file = json.loads(
        Path(deliverables["checksums"]["path"]).read_text(encoding="utf8")
    )
    assert checksums_file["files"] == {
        key: value
        for key, value in checksum_files.items()
        if key != "EP01_checksums.json"
    }
    manifest_file = json.loads(
        Path(deliverables["manifest"]["path"]).read_text(encoding="utf8")
    )
    assert manifest_file["delivery_id"] == body["delivery_id"]
    assert manifest_file["cut"]["id"] == cut["id"]
    assert manifest_file["request_params"] == body["request_params"] == {
        "mode": "auto",
        "burn_in": True,
        "include_stems": True,
        "force_reassemble": False,
        "note": "ship it",
        "template": None,
        "fps": None,
        "fit": None,
    }
    assert manifest_file["review"]["q3"]["passed"] is True
    assert manifest_file["license"]["passed"] is True
    assert manifest_file["checksums"]["files"]["EP01.srt"] == _sha256(
        deliverables["srt"]["path"]
    )

    # Audit report JSON includes cut/reviewer/reject/subtitles/dialogue/license/checksums.
    audit_file = json.loads(
        Path(deliverables["audit_report"]["path"]).read_text(encoding="utf8")
    )
    assert audit_file == body["audit_report"]
    assert audit_file["cut"]["id"] == cut["id"]
    assert audit_file["reviews"]["reviewers"] == ["alice"]
    assert audit_file["reviews"]["reject_count"] == 0
    assert audit_file["reviews"]["q3"]["passed"] is True
    assert audit_file["dialogue_check"]["available"] is True
    assert audit_file["dialogue_check"]["version"] == dialogue_version
    assert audit_file["dialogue_check"]["verdict"] == "clean"
    assert audit_file["dialogue_check"]["auto_reject"] is False
    assert audit_file["subtitles"]["available"] is True
    assert audit_file["license"]["passed"] is True
    assert audit_file["delivery"]["request_params"] == body["request_params"]
    assert audit_file["checksums"]["files"]["EP01.srt"] == _sha256(
        deliverables["srt"]["path"]
    )
    assert audit_file["delivery"]["version"] == 1

    # episode.delivered event written with manifest/checksum payload.
    with dclient.app.state.db.connect() as db:
        events = db.execute(
            "SELECT * FROM event WHERE type='episode.delivered'"
        ).fetchall()
        assert len(events) == 1
        payload = json.loads(events[0]["payload_json"])
        assert payload["episode_id"] == EP
        assert payload["cut_id"] == cut["id"]
        assert payload["delivery_version"] == 1
        assert payload["manifest_path"] == deliverables["manifest"]["path"]
        assert payload["checksums"]["EP01_audit_report.json"] == deliverables["audit_report"]["sha256"]
    sse = dclient.get(f"{BASE}/events", params={"since": 0})
    assert sse.status_code == 200 and "episode.delivered" in sse.text

    # Artifact endpoints expose metadata + content for delivery files.
    meta = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{deliverables['full_subs']['artifact_id']}"
    )
    assert meta.status_code == 200
    assert meta.json()["kind"] == "deliverable_full_subs"
    content = dclient.get(deliverables["full_subs"]["url"])
    assert content.status_code == 200 and b"placeholder" in content.content.lower()

    # Idempotent replay: same key replays cached response; no key reuses receipt.
    replay_key = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
        headers={"Idempotency-Key": "dlv-1"},
    )
    assert replay_key.status_code == 200
    assert replay_key.json()["delivery_id"] == body["delivery_id"]
    assert replay_key.json()["idempotent_replay"] is False
    replay_receipt = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
    )
    assert replay_receipt.status_code == 200
    assert replay_receipt.json()["idempotent_replay"] is True
    assert replay_receipt.json()["delivery_id"] == body["delivery_id"]
    assert replay_receipt.json()["version"] == 1
    # A replay with different request options must not silently return the old
    # receipt (including option mismatches like include_stems or note).
    mismatched = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it", "include_stems": False},
    )
    assert mismatched.status_code == 409, mismatched.text
    mismatch_body = mismatched.json()
    assert mismatch_body["code"] == "delivery_params_mismatch"
    assert mismatch_body["details"]["mismatches"]["include_stems"] == {
        "receipt": True,
        "requested": False,
    }
    assert (
        mismatch_body["details"]["receipt_delivery_id"]
        == body["delivery_id"]
    )
    note_mismatch = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert note_mismatch.status_code == 409
    assert note_mismatch.json()["code"] == "delivery_params_mismatch"
    assert "note" in note_mismatch.json()["details"]["mismatches"]
    with dclient.app.state.db.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM event WHERE type='episode.delivered'"
        ).fetchone()[0] == 1
        receipts = db.execute("SELECT * FROM delivery_receipt").fetchall()
        assert len(receipts) == 1
        assert receipts[0]["id"] == body["delivery_id"]

    # A new approved cut version produces delivery version 2 in a new directory.
    new_cut = create_cut(dclient, ("r1",))
    approved = approve_cut(dclient, new_cut["id"], new_cut["version"])
    add_review(
        dclient,
            approved["id"],
        approved["version"],
        verdict="pass",
        reviewer="alice",
        review_id="rv_v2",
    )
    second = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": approved["id"]}
    )
    assert second.status_code == 200, second.text
    assert second.json()["version"] == 2
    assert Path(second.json()["deliverables"]["manifest"]["path"]).parent.name == "v2"


def test_verify_delivered_checksums_legacy_entries_without_sha_are_unverifiable(
    dclient,
):
    manifest = Path(dclient.tmp_path) / "EP01_delivery_manifest.json"
    manifest.write_text("{}", encoding="utf8")
    checksums = Path(dclient.tmp_path) / "EP01_checksums.json"
    checksums.write_text("{}", encoding="utf8")
    full_subs = Path(dclient.tmp_path) / "EP01_full_subs.mp4"
    full_subs.write_bytes(b"video")
    legacy = {
        "full_subs": {"path": str(full_subs), "sha256": _sha256(full_subs)},
        "manifest": {"path": str(manifest)},
        "checksums": {"path": str(checksums)},
    }
    result = verify_delivered_checksums(legacy)
    assert result["ok"] is True
    assert result["drifted"] == 0
    assert result["checked"] == 3
    assert result["unverifiable_count"] == 2
    assert {row["key"] for row in result["unverifiable"]} == {
        "manifest",
        "checksums",
    }
    unverifiable_rows = [row for row in result["files"] if not row["verifiable"]]
    assert all(row["matches"] is None for row in unverifiable_rows)

    # Verifiable entries with a recorded sha still report drift as before.
    legacy["full_subs"]["sha256"] = "0" * 64
    drifted = verify_delivered_checksums(legacy)
    assert drifted["ok"] is False
    assert drifted["drifted"] == 1
    assert drifted["drift"][0]["key"] == "full_subs"
    assert drifted["unverifiable_count"] == 2


def test_deliver_injected_review_querier_and_audit_report(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    m_file = make_file(dclient, "audio/m1.wav", "music-bytes")
    cut = create_approved_cut(
        dclient,
            ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m_file}],
    )
    contexts = []

    def querier(context):
        contexts.append(dict(context))
        return {
            "q3": {
                "passed": True,
                "verdict": "pass",
                "expected_version": context["cut_version"],
                "reviewer": "fake-reviewer",
                "review_id": "rv_fake",
            },
            "records": [
                {
                    "id": "rv_fake",
                    "subject_type": "cut",
                    "subject_id": context["cut_id"],
                    "gate": "Q3",
                    "verdict": "fail",
                    "reviewer": "fake-reviewer",
                    "expected_version": 1,
                }
            ],
            "reviewers": ["fake-reviewer"],
            "reject_count": 1,
            "reject_count_cut": 1,
            "unsure_count": 0,
            "total": 1,
            "by_gate": {"Q3": {"pass": 1, "fail": 1, "unsure": 0, "pass-flagged": 0, "other": 0}},
        }

    dclient.app.state.review_querier = querier
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["review"]["source"] == "injected"
    assert body["review"]["reviewers"] == ["fake-reviewer"]
    assert body["review"]["reject_count"] == 1
    assert body["review"]["q3"]["review_id"] == "rv_fake"
    assert contexts and contexts[0]["cut_id"] == cut["id"]
    assert contexts[0]["cut_version"] == cut["version"]
    assert contexts[0]["episode_id"] == EP
    assert contexts[0]["series_id"] == SERIES
    assert body["audit_report"]["reviews"]["reviewers"] == ["fake-reviewer"]

    doc = delivery_audit_report(dclient)
    assert doc["read_only"] is True
    assert doc["episode_id"] == EP
    assert doc["cut"]["id"] == cut["id"]
    assert doc["reviews"]["reviewers"] == ["fake-reviewer"]
    assert doc["reviews"]["reject_count"] == 1
    assert doc["deliveries"] and doc["deliveries"][0]["cut_id"] == cut["id"]
    assert doc["subtitles"]["available"] is True
    assert doc["license"]["passed"] is True
    assert any(item["kind"] == "delivery_manifest" for item in doc["artifacts"])
    assert doc["dialogue_check"]["status"] == "not_run"

    # review_store protocol (q3_verdict method) also works.
    class Store:
        def q3_verdict(self, context):
            return {
                "passed": True,
                "verdict": "pass",
                "expected_version": context["cut_version"],
                "reviewer": "store-reviewer",
                "review_id": "rv_store",
            }

    dclient.app.state.review_querier = None
    dclient.app.state.review_store = Store()
    report2 = delivery_audit_report(dclient)
    assert report2["reviews"]["q3"]["reviewer"] == "store-reviewer"
    assert report2["reviews"]["source"] == "injected"
    # Audit report is read-only: no new delivery receipts/events are created repeatedly.
    with dclient.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM delivery_receipt").fetchone()[0] == 1


def test_deliver_review_summary_from_core_review_table(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(dclient, ("r1",))
    add_review(
        dclient,
            cut["id"],
        cut["version"],
        gate="Q3",
        verdict="fail",
        reviewer="bob",
        review_id="rv_bob_fail",
    )
    add_review(
        dclient,
            cut["id"],
        cut["version"],
        gate="Q3",
        verdict="pass",
        reviewer="alice",
        review_id="rv_alice_pass",
    )
    add_review(
        dclient,
            "r1",
        1,
        gate="Q2",
        verdict="pass",
        reviewer="carol",
        subject_type="render",
        review_id="rv_render_q2",
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert response.status_code == 200, response.text
    review = response.json()["review"]
    assert review["q3"]["passed"] is True
    assert review["q3"]["review_id"] == "rv_alice_pass"
    assert review["reject_count"] == 1
    assert review["reject_count_cut"] == 1
    assert review["reviewers"] == ["alice", "bob", "carol"]
    assert review["by_gate"]["Q3"]["fail"] == 1
    assert review["by_gate"]["Q3"]["pass"] == 1
    assert review["by_gate"]["Q2"]["pass"] == 1
    audit = delivery_audit_report(dclient)
    assert audit["reviews"]["reject_count"] == 1
    assert any(r["verdict"] == "fail" for r in audit["reviews"]["records"])
    # The reviews module keeps ownership of the public audit-report route.
    canonical = dclient.get(f"{BASE}/episodes/{EP}/audit-report").json()
    assert isinstance(canonical["reviews"], list)


def test_review_summary_tolerates_reviews_module_columns(dclient):
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(dclient, ("r1",))
    with dclient.app.state.db.write() as db:
        cols = {row["name"] for row in db.execute("PRAGMA table_info(review)")}
        for name, ddl in (
            ("series_id", "TEXT"),
            ("status", "TEXT NOT NULL DEFAULT 'pending'"),
            ("mode", "TEXT NOT NULL DEFAULT 'manual'"),
            ("authoritative", "INTEGER NOT NULL DEFAULT 1"),
            ("agent_name", "TEXT"),
            ("model_name", "TEXT"),
            ("notes", "TEXT"),
        ):
            if name not in cols:
                db.execute(f"ALTER TABLE review ADD COLUMN {name} {ddl}")
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,
                   reviewer,status,mode,authoritative,series_id)
               VALUES('rv_shadow','cut',?,?,'Q3','pass','vlm','shadow','vlm_shadow',0,?)""",
            (cut["id"], cut["version"], SERIES),
        )
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,
                   reviewer,status,mode,authoritative,series_id)
               VALUES('rv_superseded','cut',?,?,'Q3','fail','bob','superseded','manual',1,?)""",
            (cut["id"], cut["version"], SERIES),
        )
    shadow_only = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert shadow_only.status_code == 409
    q3 = next(
        r for r in shadow_only.json()["details"]["reasons"] if r["gate"] == "q3_review"
    )["q3"]
    assert q3["passed"] is False
    assert q3["verdict"] is None

    with dclient.app.state.db.write() as db:
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,
                   reviewer,status,mode,authoritative,series_id)
               VALUES('rv_decided','cut',?,?,'Q3','pass','alice','decided','manual',1,?)""",
            (cut["id"], cut["version"], SERIES),
        )
    accepted = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert accepted.status_code == 200, accepted.text
    review = accepted.json()["review"]
    assert review["q3"]["passed"] is True
    assert review["q3"]["reviewer"] == "alice"
    # Shadow and superseded rows never count as rejects.
    assert review["reject_count"] == 0
