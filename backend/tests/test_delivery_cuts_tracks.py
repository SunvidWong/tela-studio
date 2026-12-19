import pytest
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    SHOT,
    approve_cut,
    create_approved_cut,
    create_cut,
    make_delivery_client,
    make_file,
    provision_token,
    seed_render,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def test_create_list_patch_approve_and_new_version(dclient):
    tracks = [
        {"type": "native", "asset_id": "n1", "version": 1},
        {"type": "music", "asset_id": "m1", "version": 1},
    ]
    cut = create_cut(
        dclient,
            ("r1", "r2"),
        tracks=tracks,
        clips=[{"render_id": "r1", "trim_head_frames": 12}],
        note="first draft",
    )
    assert cut["status"] == "draft"
    assert cut["version"] == 1
    assert cut["render_ids"] == ["r1", "r2"]
    assert [t["type"] for t in cut["tracks"]] == ["native", "music"]
    assert cut["timeline"]["clips"]["r1"]["trim_head_frames"] == 12
    assert cut["stale"] is False
    assert cut["tracks_fingerprint"]

    listed = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()
    assert listed["count"] == 1
    assert listed["latest_cut_id"] == cut["id"]
    assert listed["latest_frozen_id"] is None

    patched = dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={
            "expected_version": 1,
            "render_ids": ["r2", "r1"],
            "clips": [
                {
                    "render_id": "r2",
                    "trim_tail_frames": 24,
                    "fade_out_frames": 6,
                }
            ],
            "note": "reordered",
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2
    assert body["render_ids"] == ["r2", "r1"]
    assert body["timeline"]["clips"]["r1"]["trim_head_frames"] == 12
    assert body["timeline"]["clips"]["r2"]["trim_tail_frames"] == 24
    assert body["note"] == "reordered"

    stale = dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={"expected_version": 1, "note": "late"},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["expected_version"] == 2

    approved = approve_cut(dclient, cut["id"], 2, note="looks good")
    assert approved["status"] == "frozen"
    assert approved["version"] == 3
    assert approved["approved_by"] == "tester"
    assert approved["approved_at"]
    assert approved["stale"] is False

    frozen_edit = dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={"expected_version": 3, "note": "cannot edit"},
    )
    assert frozen_edit.status_code == 409
    assert frozen_edit.json()["code"] == "cut_frozen"
    again = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve", json={"expected_version": 3}
    )
    assert again.status_code == 409 and again.json()["code"] == "cut_frozen"

    listed = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()
    assert listed["count"] == 1
    assert listed["latest_frozen_id"] == cut["id"]

    # A new cut version is allowed after freeze; numbering continues from max version.
    new_cut = create_cut(dclient, ("r1",))
    assert new_cut["status"] == "draft"
    assert new_cut["version"] == 4
    assert new_cut["id"] != cut["id"]
    assert new_cut["render_ids"] == ["r1"]
    # It inherited the episode working tracks synced by approve.
    assert [t["type"] for t in new_cut["tracks"]] == ["native", "music"]
    # Old frozen version remains intact.
    cuts = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"]
    old = next(c for c in cuts if c["id"] == cut["id"])
    assert old["status"] == "frozen" and old["render_ids"] == ["r2", "r1"]


def test_empty_cut_approve_and_invalid_inputs(dclient):
    empty = create_cut(dclient, ())
    assert empty["render_ids"] == []
    rejected = dclient.post(
        f"{BASE}/cuts/{empty['id']}/approve", json={"expected_version": 1}
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "empty_cut"

    duplicate = dclient.post(
        f"{BASE}/episodes/{EP}/cuts", json={"render_ids": ["r1", "r1"]}
    )
    assert duplicate.status_code == 422
    assert duplicate.json()["code"] == "duplicate_render_id"

    cut = create_cut(dclient, ("r1",))
    v = cut["version"]
    unknown_clip = dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={
            "expected_version": v,
            "clips": [{"render_id": "not-in-cut", "trim_head_frames": 2}],
        },
    )
    assert unknown_clip.status_code == 422
    assert unknown_clip.json()["code"] == "unknown_clip"

    missing_body = dclient.patch(f"{BASE}/cuts/{cut['id']}", json={})
    assert missing_body.status_code == 422

    bad_trim = dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={
            "expected_version": v,
            "clips": [
                {"render_id": "r1", "trim_head_frames": 200, "trim_tail_frames": 200}
            ],
        },
    )
    assert bad_trim.status_code == 200  # trim syntax valid; approve validates clip
    bad_approve = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve",
        json={"expected_version": bad_trim.json()["version"]},
    )
    assert bad_approve.status_code == 422
    assert bad_approve.json()["code"] == "invalid_timeline"


def test_approve_requires_produce_or_review_scope(dclient):
    cut = create_cut(dclient, ("r1",))
    provision_token(dclient, ["read"], series=[SERIES])
    denied = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve", json={"expected_version": 1}
    )
    assert denied.status_code == 403
    provision_token(dclient, ["review"], series=[SERIES])
    allowed = dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve", json={"expected_version": 1}
    )
    assert allowed.status_code == 200
    assert allowed.json()["status"] == "frozen"


def test_tracks_patch_expected_version_stale_and_old_version_kept(dclient):
    initial = create_approved_cut(
        dclient,
            ("r1",),
        tracks=[
            {"type": "music", "asset_id": "m1", "version": 1},
            {"type": "dialogue", "asset_id": "d1", "version": 1},
        ],
    )
    tracks_doc = dclient.get(f"{BASE}/episodes/{EP}/tracks").json()
    assert tracks_doc["version"] == 1
    assert [t["asset_id"] for t in tracks_doc["tracks"]] == ["m1", "d1"]
    assert tracks_doc["source"] == "episode"

    stale_patch = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 99,
            "tracks": [{"type": "music", "asset_id": "m2", "version": 1}],
        },
    )
    assert stale_patch.status_code == 409
    assert stale_patch.json()["code"] == "stale_version"

    updated = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 1,
            "tracks": [
                {"type": "music", "asset_id": "m2", "version": 1},
                {"type": "dialogue", "asset_id": "d1", "version": 1},
                {"type": "sfx", "asset_id": "x1", "version": 2},
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["version"] == 2
    assert [t["asset_id"] for t in body["tracks"]] == ["m2", "d1", "x1"]
    assert [s["cut_id"] for s in body["stale_cuts"]] == [initial["id"]]

    cuts = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"]
    old = next(c for c in cuts if c["id"] == initial["id"])
    assert old["status"] == "frozen"
    assert old["stale"] is True and old["stale_reason"] == "tracks_changed"
    # Old version keeps its approved track snapshot (old version retained).
    assert [t["asset_id"] for t in old["tracks"]] == ["m1", "d1"]
    assert old["version"] == initial["version"]

    # Frozen/stale cut cannot be assembled.
    assemble = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": initial["id"]}
    )
    assert assemble.status_code == 409
    assert assemble.json()["code"] == "stale_tracks"

    # A new cut version inherits the new tracks and can be approved fresh.
    new_cut = create_cut(dclient, ("r1",))
    assert [t["asset_id"] for t in new_cut["tracks"]] == ["m2", "d1", "x1"]
    approved = approve_cut(dclient, new_cut["id"], new_cut["version"])
    assert approved["stale"] is False
    # Episode tracks synced to the newly frozen snapshot.
    tracks_after = dclient.get(f"{BASE}/episodes/{EP}/tracks").json()
    assert [t["asset_id"] for t in tracks_after["tracks"]] == ["m2", "d1", "x1"]
    # Old frozen cut stays stale until superseded.
    old = next(
        c
        for c in dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"]
        if c["id"] == initial["id"]
    )
    assert old["stale"] is True


def test_tracks_patch_updates_draft_cut_and_validation(dclient):
    cut = create_cut(
        dclient,
            ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1}],
    )
    updated = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 1,
            "tracks": [{"type": "music", "asset_id": "m2", "version": 1}],
        },
    )
    assert updated.status_code == 200
    assert updated.json()["updated_drafts"][0]["cut_id"] == cut["id"]
    cuts = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"]
    assert cuts[0]["version"] == 2
    assert [t["asset_id"] for t in cuts[0]["tracks"]] == ["m2"]

    duplicate = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 2,
            "tracks": [
                {"type": "music", "asset_id": "m3", "version": 1},
                {"type": "music", "asset_id": "m4", "version": 1},
            ],
        },
    )
    assert duplicate.status_code == 422
    assert duplicate.json()["code"] == "invalid_track"

    bad_type = dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={
            "expected_version": 2,
            "tracks": [{"type": "invalid", "asset_id": "m3", "version": 1}],
        },
    )
    assert bad_type.status_code == 422


def test_impact_preview_for_render_first_frame_and_track(dclient):
    r1_path = make_file(dclient, "clips/r1.mp4")
    r2_path = make_file(dclient, "clips/r2.mp4")
    seed_render(dclient, "r1", shot_id=SHOT, path=r1_path)
    seed_render(dclient, "r2", shot_id=SHOT, path=r2_path)
    cut = create_cut(
        dclient,
            ("r1", "r2"),
        tracks=[
            {"type": "music", "asset_id": "m1", "version": 1},
            {"type": "dialogue", "asset_id": "d1", "version": 1},
        ],
    )

    render_impact = dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "render", "id": "r1"},
    )
    assert render_impact.status_code == 200, render_impact.text
    body = render_impact.json()
    assert [clip["render_id"] for clip in body["clips"]] == ["r1"]
    assert body["clips"][0]["index"] == 0
    assert body["assemble"]["required"] is True
    assert body["final"]["required"] is True
    assert body["final"]["variants"] == ["full_subs.mp4", "full_nosubs.mp4"]
    assert body["executed"] is False and body["dry_run"] is True
    assert body["requires_cut_update"] is True
    assert body["requires_new_cut_version"] is False
    assert any(cue["segment_id"] == "r1" for cue in body["subtitles"])

    # first_frame identified by shot id affects both cut renders on that shot.
    first_frame = dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "first_frame", "id": SHOT},
    )
    assert first_frame.status_code == 200
    ff = first_frame.json()
    assert [clip["render_id"] for clip in ff["clips"]] == ["r1", "r2"]
    assert ff["summary"]["clips"] == 2

    unrelated = dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "render", "id": "missing-render"},
    )
    assert unrelated.status_code == 200
    assert unrelated.json()["clips"] == []
    assert unrelated.json()["assemble"]["required"] is False
    assert unrelated.json()["requires_cut_update"] is False

    track_impact = dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "track", "id": "m1"},
    )
    assert track_impact.status_code == 200
    tb = track_impact.json()
    assert [entry["asset_id"] for entry in tb["audio"]] == ["m1"]
    assert tb["audio"][0]["track_type"] == "music"
    assert tb["assemble"]["required"] is True
    assert len(tb["subtitles"]) == 2
    assert all(cue["action"] == "realign" for cue in tb["subtitles"])

    # On a frozen cut the preview asks for a new cut version, never executes.
    approved = approve_cut(dclient, cut["id"], cut["version"])
    frozen_impact = dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "track", "id": "m1"},
    ).json()
    assert frozen_impact["requires_new_cut_version"] is True
    assert frozen_impact["requires_cut_update"] is False
    assert frozen_impact["cut_version"] == approved["version"]
    # Impact preview did not mutate the cut.
    after = dclient.get(f"{BASE}/episodes/{EP}/cuts").json()["cuts"][0]
    assert after["version"] == approved["version"]
    assert after["status"] == "frozen"
