"""Tests for backend.app.audio.contracts (audio_policy / tracks / stale)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.audio import contracts  # noqa: E402
from backend.app.audio.contracts import (  # noqa: E402
    AudioContractError,
    AudioPolicy,
    EpisodeTracks,
    TrackDiff,
    TrackRef,
    TrackType,
)

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


def test_audio_policy_values_and_parse():
    assert [p.value for p in AudioPolicy] == [
        "native",
        "native_music_off",
        "external_dub",
    ]
    assert AudioPolicy.parse("native") is AudioPolicy.NATIVE
    assert AudioPolicy.parse(" NATIVE_MUSIC_OFF ") is AudioPolicy.NATIVE_MUSIC_OFF
    assert AudioPolicy.parse(AudioPolicy.EXTERNAL_DUB) is AudioPolicy.EXTERNAL_DUB
    with pytest.raises(AudioContractError):
        AudioPolicy.parse("dolby")
    with pytest.raises(AudioContractError):
        AudioPolicy.parse(123)  # type: ignore[arg-type]


def test_track_type_values_and_parse():
    assert [t.value for t in TrackType] == ["native", "dialogue", "music", "sfx"]
    assert TrackType.parse("Dialogue") is TrackType.DIALOGUE
    assert TrackType.parse(TrackType.SFX) is TrackType.SFX
    with pytest.raises(AudioContractError):
        TrackType.parse("bass")
    with pytest.raises(AudioContractError):
        TrackType.parse(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# TrackRef
# ---------------------------------------------------------------------------


def _ref(track_type="music", asset_id="asset_music_01", version=1, **kwargs):
    return TrackRef(type=track_type, asset_id=asset_id, version=version, **kwargs)


def test_track_ref_roundtrip_and_version_normalization():
    ref = _ref(
        "music",
        "asset_01",
        "2",
        path=r"D:\TelaStudio\library\music\theme_v2.wav",
        meta={"license_status": "unverified", "source": "ace-step-1.5"},
    )
    assert ref.type is TrackType.MUSIC
    assert ref.track_type is TrackType.MUSIC
    assert ref.version == 2 and isinstance(ref.version, int)
    data = ref.to_dict()
    assert data["type"] == "music"
    assert data["version"] == 2
    assert data["meta"]["license_status"] == "unverified"
    again = TrackRef.from_dict(data)
    assert again == ref
    # Meta is copied defensively.
    data["meta"]["license_status"] = "verified"
    assert ref.meta["license_status"] == "unverified"


def test_track_ref_accepts_track_type_alias_and_pathlib_path(tmp_path):
    p = tmp_path / "配音 01.wav"
    ref = TrackRef.from_dict(
        {
            "track_type": "dialogue",
            "asset_id": "dlg_1",
            "version": "v3",
            "path": str(p),
        }
    )
    assert ref.type is TrackType.DIALOGUE
    assert ref.version == "v3"
    assert ref.path == str(p)
    ref_pathobj = TrackRef(TrackType.DIALOGUE, "dlg_2", 1, path=p)
    assert ref_pathobj.path == str(p)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"type": "music", "asset_id": "", "version": 1},
        {"type": "music", "asset_id": "   ", "version": 1},
        {"type": "music", "asset_id": "id\x00bad", "version": 1},
        {"type": "music", "asset_id": "a", "version": 0},
        {"type": "music", "asset_id": "a", "version": -2},
        {"type": "music", "asset_id": "a", "version": True},
        {"type": "music", "asset_id": "a", "version": ""},
        {"type": "bass", "asset_id": "a", "version": 1},
        {"type": "music", "asset_id": "a", "version": 1, "path": "bad\npath.wav"},
        {"type": "music", "asset_id": "a", "version": 1, "meta": "not-a-mapping"},
        {"type": "music", "asset_id": "a", "version": 1, "meta": {"x": object()}},
    ],
)
def test_track_ref_validation_errors(kwargs):
    with pytest.raises(AudioContractError):
        TrackRef(**kwargs)


def test_track_ref_from_dict_errors():
    with pytest.raises(AudioContractError):
        TrackRef.from_dict({"asset_id": "a", "version": 1})
    with pytest.raises(AudioContractError):
        TrackRef.from_dict({"type": "music", "asset_id": "a"})
    with pytest.raises(AudioContractError):
        TrackRef.from_dict({"type": "music", "version": 1})
    with pytest.raises(AudioContractError):
        TrackRef.from_dict({"type": "music", "asset_id": "a", "version": 1, "bogus": 1})
    with pytest.raises(AudioContractError):
        TrackRef.from_dict(["not", "a", "mapping"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# EpisodeTracks construction / serialization
# ---------------------------------------------------------------------------


def _sample_tracks() -> EpisodeTracks:
    return EpisodeTracks(
        (
            _ref("native", "native_ep1", 1, path=r"D:\TelaStudio\projects\Ollie\clips\native.wav"),
            _ref("dialogue", "dub_ep1", 3, path=r"D:\TelaStudio\projects\Ollie\audio\dub.wav"),
            _ref("music", "music_theme", 2, path=r"D:\TelaStudio\library\music\theme.wav"),
            _ref("sfx", "sfx_whoosh", 1, path=r"D:\TelaStudio\library\sfx\whoosh.wav"),
        )
    )


def test_episode_tracks_container_behaviour():
    tracks = _sample_tracks()
    assert len(tracks) == 4
    assert bool(tracks) is True
    assert tracks.types == (
        TrackType.NATIVE,
        TrackType.DIALOGUE,
        TrackType.MUSIC,
        TrackType.SFX,
    )
    assert [ref.type for ref in tracks] == list(tracks.types)
    assert tracks.has("music") is True
    assert tracks.has("dialogue") is True
    assert tracks.get("sfx").asset_id == "sfx_whoosh"
    assert tracks["music"].version == 2
    assert tracks.require(TrackType.MUSIC).asset_id == "music_theme"
    assert set(tracks.by_type()) == set(TrackType)
    assert EpisodeTracks().has("music") is False
    with pytest.raises(KeyError):
        _ = EpisodeTracks()[TrackType.MUSIC]
    with pytest.raises(AudioContractError):
        EpisodeTracks().require("music")


def test_episode_tracks_rejects_duplicates_and_bad_entries():
    with pytest.raises(AudioContractError):
        EpisodeTracks((_ref("music", "a", 1), _ref("music", "b", 1)))
    with pytest.raises(AudioContractError):
        EpisodeTracks(("not-a-track",))  # type: ignore[arg-type]
    with pytest.raises(AudioContractError):
        EpisodeTracks([{"type": "music", "asset_id": "a"}])  # missing version
    with pytest.raises(AudioContractError):
        EpisodeTracks([{"type": "unknown", "asset_id": "a", "version": 1}])
    with pytest.raises(AudioContractError):
        EpisodeTracks(42)  # type: ignore[arg-type]


def test_episode_tracks_from_mapping_and_dict_roundtrip():
    tracks = _sample_tracks()
    as_dict = tracks.to_dict()
    assert as_dict["schema_version"] == 1
    assert [item["type"] for item in as_dict["tracks"]] == [
        "native",
        "dialogue",
        "music",
        "sfx",
    ]
    restored = EpisodeTracks.from_dict(as_dict)
    assert restored == tracks
    assert restored.fingerprint() == tracks.fingerprint()

    # List payload and JSON round-trip.
    from_json = EpisodeTracks.from_json(tracks.to_json())
    assert from_json == tracks
    from_list = EpisodeTracks.from_list(as_dict["tracks"])
    assert from_list == tracks

    mapping = {
        "dialogue": {"asset_id": "dlg", "version": 1, "path": r"D:\TelaStudio\d.wav"},
        "music": _ref("music", "mus", 2),
    }
    from_mapping = EpisodeTracks.from_mapping(mapping)
    assert from_mapping["dialogue"].asset_id == "dlg"
    assert from_mapping["music"] == _ref("music", "mus", 2)

    # Mapping constructor path.
    built = EpisodeTracks(
        {
            "music": {"asset_id": "mus", "version": 2},
            "dialogue": {"asset_id": "dlg", "version": 1},
        }
    )
    assert built.get("music").asset_id == "mus"


def test_episode_tracks_from_mapping_mismatch_and_schema_errors():
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_mapping({"music": _ref("sfx", "x", 1)})
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_mapping(
            {"music": {"type": "sfx", "asset_id": "x", "version": 1}}
        )
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_mapping({"music": 123})
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_dict({"schema_version": 99, "tracks": []})
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_dict({"tracks": [], "extra": 1})
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_dict({"tracks": "nope"})
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_json("{not json")
    with pytest.raises(AudioContractError):
        EpisodeTracks.from_dict(12)


# ---------------------------------------------------------------------------
# Stale / diff detection (409 contract)
# ---------------------------------------------------------------------------


def test_same_tracks_not_stale_and_fingerprint_stable_under_order():
    tracks = _sample_tracks()
    reordered = EpisodeTracks(tuple(reversed(tracks.tracks)))
    assert tracks.fingerprint() == reordered.fingerprint()
    assert tracks.diff_tracks(reordered) == []
    assert tracks.is_stale(reordered) is False
    assert tracks.is_stale(tracks) is False


def test_is_stale_without_baseline_is_true():
    assert _sample_tracks().is_stale(None) is True
    assert EpisodeTracks().is_stale(None) is True


def test_bump_version_is_stale_with_changed_diff():
    baseline = _sample_tracks()
    music = baseline["music"]
    current = baseline.with_track(
        _ref("music", "music_theme", 3, path=music.path)
    )
    diffs = current.diff_tracks(baseline)
    assert len(diffs) == 1
    diff = diffs[0]
    assert isinstance(diff, TrackDiff)
    assert diff.kind == "changed"
    assert diff.type is TrackType.MUSIC
    assert diff.fields_changed == ("version",)
    assert diff.before.version == 2 and diff.after.version == 3
    assert current.is_stale(baseline) is True
    # Fingerprint also changes.
    assert current.fingerprint() != baseline.fingerprint()
    payload = diff.to_dict()
    assert payload["before"]["version"] == 2
    assert payload["after"]["version"] == 3


def test_asset_id_path_meta_changes_all_mark_stale():
    baseline = _sample_tracks()
    music = baseline["music"]
    for changed in (
        baseline.with_track(_ref("music", "music_other", 2, path=music.path)),
        baseline.with_track(_ref("music", "music_theme", 2, path=r"D:\TelaStudio\other.wav")),
        baseline.with_track(
            _ref(
                "music",
                "music_theme",
                2,
                path=music.path,
                meta={"license_status": "verified"},
            )
        ),
    ):
        diffs = changed.diff_tracks(baseline)
        assert len(diffs) == 1
        assert diffs[0].kind == "changed"
        assert diffs[0].fields_changed in {
            ("asset_id",),
            ("path",),
            ("meta",),
        }
        assert changed.is_stale(baseline)


def test_added_and_removed_tracks_are_stale():
    baseline = _sample_tracks()
    without_sfx = baseline.without_track("sfx")
    removed = without_sfx.diff_tracks(baseline)
    assert len(removed) == 1
    assert removed[0].kind == "removed"
    assert removed[0].type is TrackType.SFX
    assert removed[0].before.asset_id == "sfx_whoosh"
    assert removed[0].after is None
    assert without_sfx.is_stale(baseline) is True

    added = without_sfx.with_track(_ref("sfx", "sfx_new", 1))
    diff_added = added.diff_tracks(without_sfx)
    assert len(diff_added) == 1
    assert diff_added[0].kind == "added"
    assert diff_added[0].after.asset_id == "sfx_new"
    assert added.is_stale(without_sfx) is True

    # Direction: comparing baseline against current reports the opposite.
    reverse = baseline.diff_tracks(without_sfx)
    assert reverse[0].kind == "added"


def test_diff_accepts_plain_payloads_as_baseline():
    baseline = _sample_tracks()
    current = baseline.with_track(_ref("music", "music_theme", 5))
    assert current.is_stale(baseline.to_dict()) is True
    assert current.is_stale(baseline.to_list()) is True
    same_again = EpisodeTracks.from_dict(baseline.to_dict())
    assert current.is_stale(same_again) is True
    assert baseline.is_stale(same_again) is False


def test_fingerprint_does_not_include_unrelated_fields_and_is_json_safe():
    a = EpisodeTracks((_ref("music", "a", 1, path=r"D:\x\a.wav", meta={"k": [1, 2]}),))
    b = EpisodeTracks((_ref("music", "a", 1, path=r"D:\x\a.wav", meta={"k": [1, 2]}),))
    assert a.fingerprint() == b.fingerprint()
    assert json.loads(json.dumps(a.to_dict()))["tracks"][0]["meta"] == {"k": [1, 2]}
    assert contracts.EpisodeTracks.from_dict({"music": {"asset_id": "a", "version": 1}})
