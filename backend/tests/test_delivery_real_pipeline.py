"""Real ffmpeg assemble / deliver tests (skip the render when ffmpeg is absent).

The argv / plan / structured-unavailable tests always run; the real-render
tests generate tiny 12.25s @24fps lavfi clips inside ``tmp_path`` and verify
the produced MP4s with ffprobe (duration, frame count, streams, checksums).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    FakeFfmpegRunner,
    add_review,
    create_approved_cut,
    delivery_audit_report,
    make_clip,
    make_delivery_client,
    make_file,
    make_wav,
    probe_media,
    provision_token,
    require_ffmpeg,
    seed_audio_asset,
    seed_render,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _set_policy(client, policy):
    with client.app.state.db.write() as db:
        db.execute("UPDATE series SET audio_policy=? WHERE id=?", (policy, SERIES))


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _capabilities(client):
    from app.delivery.ffmpeg_runner import FfmpegRunner

    return FfmpegRunner(client.tmp_path).capabilities()


class _NoAssRunner:
    """Delegate to a real runner but report no libass/ass filter."""

    def __init__(self, inner):
        self._inner = inner
        self.available = getattr(inner, "available", True)
        self.ffmpeg_path = getattr(inner, "ffmpeg_path", None)
        self.ffprobe_path = getattr(inner, "ffprobe_path", None)

    def capabilities(self):
        caps = dict(self._inner.capabilities())
        caps["has_ass"] = False
        caps["filters"] = [name for name in caps.get("filters") or [] if name != "ass"]
        return caps

    def supports_filter(self, name):
        return name != "ass" and self._inner.supports_filter(name)

    def run(self, argv, **kwargs):
        return self._inner.run(argv, **kwargs)

    def run_all(self, commands, **kwargs):
        return self._inner.run_all(commands, **kwargs)

    def probe(self, path):
        return self._inner.probe(path)

    def diagnostics(self):
        return self._inner.diagnostics()


# ---------------------------------------------------------------------------
# Assemble: plan vs. structured unavailable vs. real execution
# ---------------------------------------------------------------------------


def test_assemble_execute_missing_media_is_structured_and_strict_422(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    seed_render(dclient, "r1", path=str(dclient.tmp_path / "clips" / "gone.mp4"))

    planned = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert planned.status_code == 200
    plan_body = planned.json()
    assert plan_body["executed"] is False
    assert plan_body["execution"]["status"] == "planned"
    assert plan_body["output"]["real"] is False

    unavailable = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert unavailable.status_code == 200, unavailable.text
    body = unavailable.json()
    assert body["executed"] is False
    assert body["status"] == "planned"
    assert body["execution"]["status"] == "unavailable"
    reasons = body["execution"]["reasons"]
    assert reasons[0]["code"] == "clip_missing"
    assert reasons[0]["render_id"] == "r1"
    assert "file_missing" in reasons[0]["reasons"]
    assert body["output"]["placeholder"] is True
    assert body["output"]["real"] is False
    assert body["artifact"]["kind"] == "assemble_plan"
    assert body["artifact"]["placeholder"] is True
    assert "execute_requested_but_media_or_ffmpeg_unavailable" in body["warnings"]
    assert body["media"] == {}

    strict = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert strict.status_code == 422, strict.text
    error = strict.json()
    assert error["code"] == "assemble_preflight_failed"
    assert error["details"]["reasons"][0]["code"] == "clip_missing"


def test_preflight_order_is_stable_without_ffmpeg(dclient):
    """Missing media must be reported before ffmpeg availability (CI contract).

    Simulates a host without ffmpeg regardless of the real environment: the
    reason list is [clip_missing, track_file_missing, ffmpeg_unavailable] and
    the first reason never becomes ffmpeg_unavailable.
    """

    dclient.app.state.ffmpeg_runner = FakeFfmpegRunner(available=False)
    clip_missing = str(dclient.tmp_path / "clips" / "gone.mp4")
    track_missing = str(dclient.tmp_path / "audio" / "gone.wav")
    seed_render(dclient, "r1", path=clip_missing)
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "dialogue", "asset_id": "d1", "version": 1, "path": track_missing}],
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
    codes = [reason["code"] for reason in reasons]
    assert codes[0] == "clip_missing"
    assert codes.index("clip_missing") < codes.index("track_file_missing") < codes.index(
        "ffmpeg_unavailable"
    )
    assert reasons[0]["render_id"] == "r1"
    assert reasons[0]["reasons"] == ["file_missing"]
    assert reasons[0]["probe_skipped"] == "ffmpeg_unavailable"
    assert body["execution"]["runner"]["available"] is False
    assert body["execution"]["probes"]["clips"][0]["exists"] is False

    strict = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert strict.status_code == 422, strict.text
    assert strict.json()["details"]["reasons"][0]["code"] == "clip_missing"

    # Media present but ffmpeg missing -> the only reason is ffmpeg_unavailable.
    present = make_file(dclient, "clips/present.mp4", "some-bytes")
    seed_render(dclient, "r1", path=present)
    # Explicit empty tracks: approving the previous cut synced the episode lanes.
    cut2 = create_approved_cut(dclient, ("r1",), tracks=[])
    only_ffmpeg = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut2["id"], "execute": True},
    )
    assert only_ffmpeg.status_code == 200, only_ffmpeg.text
    only_codes = [r["code"] for r in only_ffmpeg.json()["execution"]["reasons"]]
    assert only_codes == ["ffmpeg_unavailable"]
    # Existence is still verified without ffmpeg: present file is not "missing".
    assert only_ffmpeg.json()["execution"]["probes"]["clips"][0]["exists"] is True


def test_assemble_track_version_mismatch_409(dclient):
    _set_policy(dclient, "external_dub")
    wav = make_file(dclient, "audio/d1.wav", "dialogue-bytes")
    seed_audio_asset(dclient, "d1", license_status="verified", type="dubbing", version=2)
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "dialogue", "asset_id": "d1", "version": 1, "path": wav}],
    )
    for payload in ({"cut_id": cut["id"]}, {"cut_id": cut["id"], "execute": True}):
        response = dclient.post(f"{BASE}/episodes/{EP}/assemble", json=payload)
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["code"] == "track_version_mismatch"
        reason = body["details"]["reasons"][0]
        assert reason["code"] == "track_version_mismatch"
        assert reason["asset_version"] == 2 and reason["track_version"] == 1


def test_assemble_with_injected_fake_runner_argv_and_failure(dclient):
    clip = make_file(dclient, "clips/r1.mp4", "fake-bytes")
    clip2 = make_file(dclient, "clips/r2.mp4", "fake-bytes")
    dialogue = make_file(dclient, "audio/d1.wav", "d")
    music = make_file(dclient, "audio/m1.wav", "m")
    seed_render(dclient, "r1", path=clip)
    seed_render(dclient, "r2", path=clip2)
    _set_policy(dclient, "external_dub")
    cut = create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": dialogue},
            {"type": "music", "asset_id": "m1", "version": 1, "path": music},
        ],
        clips=[
            {"render_id": "r1", "trim_head_frames": 24, "fade_out_frames": 12},
            {"render_id": "r2", "trim_tail_frames": 12},
        ],
    )
    fake = FakeFfmpegRunner()
    dclient.app.state.ffmpeg_runner = fake
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    assert body["status"] == "succeeded"
    assert body["execution"]["status"] == "executed"
    assert body["execution"]["executed"] is True
    assert body["artifact"]["kind"] == "assembled_video"
    assert body["artifact"]["sha256"] == _sha256(body["output"]["path"])
    assert body["execution"]["verification"]["ok"] is True
    assert body["execution"]["verification"]["expected_frames"] == 552

    # Runner argv: concat -> stems -> mix -> mux, all list args.
    assert len(fake.commands) == len(body["plan"]["commands"])
    assert all(isinstance(cmd, list) for cmd in fake.commands)
    concat = fake.commands[0]
    assert concat[0] == "ffmpeg"
    assert "-filter_complex" in concat
    assert any("concat=n=2:v=1:a=1" in part for part in concat)
    mix = [cmd for cmd in fake.commands if any("amix=inputs=2" in p for p in cmd)]
    assert len(mix) == 1
    assert any("sidechaincompress" in p for p in mix[0])
    assert any("loudnorm=I=-16" in p for p in mix[0])
    mux = fake.commands[-1]
    assert "apad" in mux and "-t" in mux and "-c:v" in mux
    stems = [cmd for cmd in fake.commands if "pcm_s16le" in cmd]
    assert len(stems) == 2
    # Everything ffmpeg touched stayed inside data_root.
    root = dclient.tmp_path.resolve()
    for command in fake.commands:
        for part in command:
            if part.startswith(str(root)):
                assert Path(part).resolve().is_relative_to(root)
    assert body["output"]["path"].startswith(str(root))
    out_path = body["output"]["path"].replace("\\", "/")
    assert "/cuts/" in out_path and f"/v{cut['version']}/" in out_path

    # Artifacts registered: assembled video + manifest + mix + stems.
    kinds = [item["kind"] for item in body["artifacts"]]
    assert kinds.count("audio_stem") == 2
    assert "assemble_manifest" in kinds and "audio_mix" in kinds

    # Failing ffmpeg -> failed job, no assembled_video artifact, no fake success.
    failing = FakeFfmpegRunner(fail_on="amix")
    dclient.app.state.ffmpeg_runner = failing
    failed = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True},
    )
    assert failed.status_code == 200, failed.text
    failed_body = failed.json()
    assert failed_body["executed"] is False
    assert failed_body["status"] == "failed"
    assert failed_body["execution"]["status"] == "failed"
    assert failed_body["execution"]["reasons"][0]["code"] == "ffmpeg_failed"
    assert failed_body["artifact"]["kind"] == "assemble_plan"
    assert failed_body["job"]["status"] == "failed"
    assert not Path(failed_body["output"]["path"]).exists()


def test_assemble_real_ffmpeg_concat_mix_stems_and_artifacts(dclient):
    require_ffmpeg(dclient.tmp_path)
    r1 = make_clip(dclient, "clips/r1.mp4", freq=440)
    r2 = make_clip(dclient, "clips/r2.mp4", freq=660)
    dialogue = make_wav(dclient, "audio/d1.wav", freq=330)
    music = make_wav(dclient, "audio/m1.wav", freq=550)
    seed_render(dclient, "r1", path=r1)
    seed_render(dclient, "r2", path=r2)
    _set_policy(dclient, "external_dub")
    cut = create_approved_cut(
        dclient,
        ("r1", "r2"),
        tracks=[
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": dialogue},
            {"type": "music", "asset_id": "m1", "version": 1, "path": music},
        ],
        clips=[
            {"render_id": "r1", "trim_head_frames": 24, "fade_out_frames": 12},
            {"render_id": "r2", "trim_tail_frames": 12},
        ],
    )
    seed_audio_asset(dclient, "d1", license_status="verified", path=dialogue, type="dubbing")
    seed_audio_asset(dclient, "m1", license_status="verified", path=music, type="music")

    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    assert body["status"] == "succeeded"
    assert body["execution"]["status"] == "executed"
    assert body["job"]["status"] == "succeeded"

    assembled = Path(body["output"]["path"])
    assert assembled.is_file() and assembled.suffix == ".mp4"
    assert assembled.is_relative_to(dclient.tmp_path.resolve())
    assert body["artifact"]["kind"] == "assembled_video"
    assert body["artifact"]["sha256"] == _sha256(assembled)
    assert body["artifact"]["size_bytes"] == assembled.stat().st_size
    assert body["artifact"]["placeholder"] is False

    probe = probe_media(assembled)
    assert probe["ok"] is True
    assert probe["has_video"] is True and probe["has_audio"] is True
    assert probe["frame_count"] == 552
    assert probe["duration_sec"] == pytest.approx(23.0, abs=0.3)
    assert probe["video"]["fps"] == pytest.approx(24.0, abs=0.01)

    # Mix + stems are real PCM/audio files.
    media = body["media"]
    assert media["video_cut"]["decodable"] is True
    assert media["mix"]["exists"] is True and media["mix"]["has_audio"] is True
    # Lanes are 12.25s long; the mux pads the short mix with silence to 23.0s.
    assert media["mix"]["duration_sec"] == pytest.approx(12.25, abs=0.5)
    assert probe["audio"]["duration_sec"] == pytest.approx(23.0, abs=0.4)
    stems = {item["track_type"]: item for item in body["stems"]}
    assert set(stems) == {"dialogue", "music"}
    for stem in stems.values():
        assert stem["exists"] is True and stem["decodable"] is True
        assert stem["has_audio"] is True
        assert stem["duration_sec"] == pytest.approx(12.25, abs=0.3)
        assert Path(stem["path"]).is_file()
        assert stem["sha256"] == _sha256(stem["path"])

    verification = body["execution"]["verification"]
    assert verification["ok"] is True
    assert verification["issues"] == []
    assert verification["expected_frames"] == 552
    assert verification["videos"]["assembled"]["decodable"] is True

    # Sidecar manifest artifact + job/event trail.
    manifest_item = next(i for i in body["artifacts"] if i["kind"] == "assemble_manifest")
    manifest_path = Path(manifest_item["path"])
    assert manifest_path.is_file() and manifest_path.is_relative_to(dclient.tmp_path.resolve())
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    assert manifest["cut_id"] == cut["id"]
    assert manifest["job_id"] == body["job_id"]
    assert len(manifest["commands"]) == len(body["plan"]["commands"])
    assert manifest["verification"]["ok"] is True
    assert manifest["media"]["assembled"]["sha256"] == body["artifact"]["sha256"]
    with dclient.app.state.db.connect() as db:
        job = db.execute("SELECT * FROM job WHERE id=?", (body["job_id"],)).fetchone()
        assert job["status"] == "succeeded" and job["type"] == "assemble"
        artifact = db.execute(
            "SELECT * FROM delivery_artifact WHERE id=?", (body["artifact"]["artifact_id"],)
        ).fetchone()
        assert artifact["kind"] == "assembled_video"
        assert artifact["sha256"] == _sha256(assembled)
        stage = db.execute(
            "SELECT * FROM event WHERE type='episode.stage_changed' AND payload_json LIKE '%assembled%'"
        ).fetchone()
        assert stage is not None
    meta = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{body['artifact']['artifact_id']}"
    )
    assert meta.status_code == 200
    assert meta.json()["metadata"]["executed"] is True
    content = dclient.get(body["artifact"]["url"])
    assert content.status_code == 200
    assert content.headers["content-type"].startswith("video/mp4")
    assert content.content[:12] == assembled.read_bytes()[:12]


def test_assemble_without_tracks_real_ffmpeg_native_cut(dclient):
    require_ffmpeg(dclient.tmp_path)
    r1 = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=r1)
    cut = create_approved_cut(dclient, ("r1",), clips=[{"render_id": "r1", "trim_head_frames": 24}])
    response = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    assert body["empty_tracks"] is True
    assert body["plan"]["mix"] is None
    assert len(body["plan"]["commands"]) == 1
    probe = probe_media(body["output"]["path"])
    assert probe["ok"] and probe["has_video"] and probe["has_audio"]
    assert probe["frame_count"] == 270  # 294 - 24 trimmed head frames
    assert probe["duration_sec"] == pytest.approx(11.25, abs=0.3)


# ---------------------------------------------------------------------------
# Deliver: real deliverables, degradation rules, audit + unified audit report
# ---------------------------------------------------------------------------


def _prepare_real_episode(dclient, *, with_tracks=True, extra_line=False):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    tracks = None
    if with_tracks:
        dialogue = make_wav(dclient, "audio/d1.wav", freq=330)
        music = make_wav(dclient, "audio/m1.wav", freq=550)
        _set_policy(dclient, "external_dub")
        tracks = [
            {"type": "dialogue", "asset_id": "d1", "version": 1, "path": dialogue},
            {"type": "music", "asset_id": "m1", "version": 1, "path": music},
        ]
    cut = create_approved_cut(dclient, ("r1",), tracks=tracks)
    if with_tracks:
        seed_audio_asset(dclient, "d1", license_status="verified", type="dubbing")
        seed_audio_asset(dclient, "m1", license_status="verified", type="music")
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    dialogue_check = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={
            "cut_id": cut["id"],
            "transcript": [
                {"start_sec": 0.0, "end_sec": 6.0, "text": "Hello Ollie, let us begin."},
                {"start_sec": 6.2, "end_sec": 12.0, "text": "Great work today!"},
            ],
        },
    )
    assert dialogue_check.status_code == 200, dialogue_check.text
    return cut


def test_deliver_real_video_stems_audit_and_unified_audit_endpoint(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient)
    caps = _capabilities(dclient)

    response = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "note": "ship it"},
        headers={"Idempotency-Key": "real-dlv"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["degraded"] is False
    assert body["mode"] == "auto"
    video = body["video"]
    assert video["real"] is True
    assert video["burned_in"] == bool(caps["has_ass"])
    assert video["decodable"] is True
    assert video["has_video"] is True and video["has_audio"] is True
    assert video["frame_count"] == 294
    assert video["duration_sec"] == pytest.approx(12.25, abs=0.3)

    deliverables = body["deliverables"]
    delivery_dir = Path(deliverables["manifest"]["path"]).parent
    assert delivery_dir.name == "v1"
    assert delivery_dir.is_relative_to(dclient.tmp_path.resolve())
    full_subs = Path(deliverables["full_subs"]["path"])
    nosubs = Path(deliverables["full_nosubs"]["path"])
    for path in (full_subs, nosubs):
        assert path.is_file()
        probe = probe_media(path)
        assert probe["ok"] and probe["has_video"] and probe["has_audio"], path
        assert probe["frame_count"] == 294
    assert deliverables["full_subs"]["placeholder"] is False
    assert deliverables["full_subs"]["real"] is True
    assert deliverables["full_subs"]["sha256"] == _sha256(full_subs)
    assert deliverables["full_nosubs"]["sha256"] == _sha256(nosubs)
    assert deliverables["full_subs"]["burned_in"] == bool(caps["has_ass"])
    burn_info = body["materialization"]["burn_in"]
    assert burn_info["burned_in"] == bool(caps["has_ass"])
    if not caps["has_ass"]:
        assert burn_info["reason"] == "subtitle_burn_in_unsupported"
    else:
        assert burn_info["ok"] is True
        assert burn_info["executed"] is True
    assert body["note"] == "ship it" and body["include_stems"] is True

    # Real WAV stems copied next to the delivery, checksums match.
    stems = {stem["track_type"]: stem for stem in deliverables["stems"]}
    assert set(stems) == {"dialogue", "music"}
    for stem in stems.values():
        stem_path = Path(stem["path"])
        assert stem["placeholder"] is False and stem["real"] is True
        assert stem_path.is_file() and stem_path.is_relative_to(delivery_dir)
        assert stem["sha256"] == _sha256(stem_path)
        assert probe_media(stem_path)["has_audio"] is True
        assert Path(stem["metadata_path"]).is_file()

    srt = Path(deliverables["srt"]["path"]).read_text(encoding="utf8")
    ass = Path(deliverables["ass"]["path"]).read_text(encoding="utf8")
    assert "Hello Ollie, let us begin." in srt and "[Events]" in ass
    checksum_files = body["checksums"]["files"]
    for key in ("full_subs", "full_nosubs", "srt", "ass", "audit_report", "manifest", "checksums"):
        assert checksum_files[deliverables[key]["relative"]] == _sha256(deliverables[key]["path"])
    assert body["checksums"]["verification"]["ok"] is True
    assert body["checksums"]["verification"]["checked"] == len(checksum_files)
    assert body["checksums"]["verification"]["unverifiable_count"] == 0
    checks_passed = {check["check"]: check["passed"] for check in body["checks"]}
    assert checks_passed["materialization"] is True
    assert checks_passed["video_deliverables"] is True
    assert checks_passed["stems"] is True
    assert checks_passed["checksums"] is True

    manifest = json.loads(Path(deliverables["manifest"]["path"]).read_text(encoding="utf8"))
    assert manifest["degraded"] is False
    assert manifest["video"]["real"] is True
    assert manifest["materialization"]["status"] == "materialized"
    assert manifest["materialization"]["burn_in"]["burned_in"] == bool(caps["has_ass"])
    assert manifest["note"] == "ship it"
    assert manifest["include_stems"] is True
    assert manifest["checksums"]["files"]["EP01_full_subs.mp4"] == _sha256(full_subs)

    audit = body["audit_report"]
    assert audit["delivery"]["degraded"] is False
    assert audit["delivery"]["note"] == "ship it"
    assert audit["delivery"]["include_stems"] is True
    assert audit["materialization"]["status"] == "materialized"
    assert audit["materialization"]["burn_in"]["burned_in"] == bool(caps["has_ass"])
    assert audit["materialization"]["burn_in"].get("executed") == burn_info.get("executed")
    assert audit["video"]["real"] is True
    assert audit["dialogue_check"]["available"] is True
    assert audit["subtitles"]["burned_in"] == bool(caps["has_ass"])
    assert audit["provider_models"]["prompts"] == [] or isinstance(
        audit["provider_models"]["prompts"], list
    )
    assert "costs" in audit and "redo" in audit
    assert audit["audit_scope"]["delivery_receipt"] is False  # receipt written after
    assert audit == json.loads(Path(deliverables["audit_report"]["path"]).read_text(encoding="utf8"))
    assert json.loads(Path(deliverables["audit_report"]["path"]).read_text(encoding="utf8")) == body[
        "audit_report"
    ]

    # Delivered video is downloadable with the real MP4 bytes.
    meta = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{deliverables['full_subs']['artifact_id']}"
    )
    assert meta.status_code == 200
    assert meta.json()["metadata"]["real"] is True
    content = dclient.get(deliverables["full_subs"]["url"])
    assert content.status_code == 200
    assert content.headers["content-type"].startswith("video/mp4")
    assert content.content == full_subs.read_bytes()
    assert len(content.content) > 5000

    # Unified audit endpoint: reviews + delivery + checksum verification.
    unified = dclient.get(f"{BASE}/episodes/{EP}/delivery-audit")
    assert unified.status_code == 200, unified.text
    doc = unified.json()
    assert doc["schema"] == "tela.delivery.audit_full.v1"
    assert doc["read_only"] is True
    assert doc["delivery"]["available"] is True
    assert doc["delivery"]["version"] == 1
    assert doc["delivery"]["degraded"] is False
    assert doc["delivery"]["checksum_verification"]["ok"] is True
    assert doc["delivery"]["checksum_verification"]["checked"] == len(checksum_files)
    assert doc["reviews"]["q3"]["passed"] is True
    assert doc["reviews"]["reviewers"] == ["alice"]
    assert doc["delivery"]["deliverables"]["full_subs"]["real"] is True
    assert doc["audit_scope"]["delivery_receipt"] is True
    assert doc["sources"]["review_center"].startswith("GET /api/v1/episodes")

    # Tampering with a delivered file is detected on read-back.
    full_subs.write_bytes(b"tampered")
    tampered = dclient.get(f"{BASE}/episodes/{EP}/delivery-audit").json()
    verification = tampered["delivery"]["checksum_verification"]
    assert verification["ok"] is False
    assert verification["drifted"] == 1
    assert verification["drift"][0]["key"] == "full_subs"


def test_delivery_audit_verifies_stem_wav_manifest_and_checksums(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient)
    delivered = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    deliverables = body["deliverables"]
    checksum_files = body["checksums"]["files"]
    assert body["checksums"]["verification"]["checked"] == len(checksum_files)

    stem = deliverables["stems"][0]
    stem_path = Path(stem["path"])
    assert stem_path.is_file()
    stem_path.write_bytes(b"tampered-stem-bytes")
    Path(deliverables["manifest"]["path"]).write_text("{}", encoding="utf8")
    Path(deliverables["checksums"]["path"]).write_text("{}", encoding="utf8")

    tampered = dclient.get(f"{BASE}/episodes/{EP}/delivery-audit")
    assert tampered.status_code == 200, tampered.text
    verification = tampered.json()["delivery"]["checksum_verification"]
    assert verification["ok"] is False
    drifted_keys = {row["key"] for row in verification["drift"]}
    assert {
        f"stem:{stem['track_type']}",
        "manifest",
        "checksums",
    } <= drifted_keys


def test_deliver_include_stems_false_omits_stems_and_persists_note(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient)
    delivered = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={
            "cut_id": cut["id"],
            "mode": "strict",
            "burn_in": False,
            "include_stems": False,
            "note": "video only",
        },
    )
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    assert body["mode"] == "strict"
    assert body["include_stems"] is False
    assert body["note"] == "video only"
    assert body["request_params"] == {
        "mode": "strict",
        "burn_in": False,
        "include_stems": False,
        "force_reassemble": False,
        "note": "video only",
        "template": None,
        "fps": None,
        "fit": None,
    }
    license_info = body["license"]
    assert license_info["passed"] is True
    assert license_info["skipped_no_assets"] is False
    assert license_info["audio_expected"] is True
    assert license_info["assets_checked"] == 2
    assert license_info["referenced_assets_checked"] == 2
    assert license_info["assets_table_rows"] == 2
    deliverables = body["deliverables"]
    assert deliverables["stems"] == []
    delivery_dir = Path(deliverables["manifest"]["path"]).parent
    stems_dir = delivery_dir / "stems"
    assert not stems_dir.exists() or not any(stems_dir.iterdir())
    checksum_files = body["checksums"]["files"]
    expected_relatives = {
        deliverables[key]["relative"]
        for key in (
            "full_subs",
            "full_nosubs",
            "srt",
            "ass",
            "audit_report",
            "manifest",
            "checksums",
        )
    }
    assert set(checksum_files) == expected_relatives
    assert body["checksums"]["verification"]["ok"] is True
    assert body["checksums"]["verification"]["checked"] == len(checksum_files)
    checks = {check["check"]: check for check in body["checks"]}
    assert checks["stems"]["passed"] is True
    assert checks["stems"]["detail"]["count"] == 0
    assert checks["stems"]["detail"]["requested"] is False
    assert checks["stems"]["detail"]["lane_issues"] == []
    assert checks["checksums"]["passed"] is True
    assert checks["checksums"]["detail"]["checked"] == 4

    manifest = json.loads(Path(deliverables["manifest"]["path"]).read_text(encoding="utf8"))
    assert manifest["include_stems"] is False
    assert manifest["note"] == "video only"
    assert manifest["deliverables"]["stems"] == []
    assert set(manifest["checksums"]["files"]) == expected_relatives - {
        deliverables["manifest"]["relative"],
        deliverables["checksums"]["relative"],
    }

    audit = body["audit_report"]
    assert audit["delivery"]["include_stems"] is False
    assert audit["delivery"]["note"] == "video only"
    assert audit["deliverables"]["stems"] == []
    doc = dclient.get(f"{BASE}/episodes/{EP}/delivery-audit").json()
    assert doc["delivery"]["checksum_verification"]["ok"] is True
    assert doc["delivery"]["checksum_verification"]["checked"] == len(checksum_files)


def test_deliver_strict_allows_native_only_and_mixed_verified_native_lane(dclient):
    require_ffmpeg(dclient.tmp_path)
    # Native-only cut with no lanes: strict delivery succeeds with an explicit
    # skipped_no_assets marker and native_engine_audio note.
    cut = _prepare_real_episode(dclient, with_tracks=False)
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict", "burn_in": False},
    )
    assert strict.status_code == 200, strict.text
    body = strict.json()
    license_info = body["license"]
    assert license_info["passed"] is True
    assert license_info["skipped_no_assets"] is True
    assert license_info["audio_expected"] is True
    assert license_info["audio_expected_reason"] == "native_engine_audio"
    assert license_info["assets_checked"] == 0
    assert license_info["referenced_assets_checked"] == 0
    assert "native engine audio" in license_info["note"]

    # Replaying the same strict request returns the existing receipt (no
    # gate-before-receipt regression).
    replay = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict", "burn_in": False},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["delivery_id"] == body["delivery_id"]

    # An unregistered native lane does not block when a verified dialogue lane
    # is the one that requires license verification.
    dialogue = make_wav(dclient, "audio/d2.wav", freq=330)
    native = make_wav(dclient, "audio/n2.wav", freq=440)
    seed_audio_asset(dclient, "d2", license_status="verified", type="dialogue")
    cut2 = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[
            {"type": "dialogue", "asset_id": "d2", "version": 1, "path": dialogue},
            {
                "type": "native",
                "asset_id": "native-mix",
                "version": 1,
                "path": native,
            },
        ],
    )
    add_review(dclient, cut2["id"], cut2["version"], verdict="pass", reviewer="alice")
    mixed = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut2["id"], "mode": "strict", "burn_in": False},
    )
    assert mixed.status_code == 200, mixed.text
    mixed_license = mixed.json()["license"]
    assert mixed_license["passed"] is True
    assert mixed_license["skipped_no_assets"] is False
    assert mixed_license["audio_expected"] is True
    assert mixed_license["audio_expected_reason"] == "lanes:dialogue"
    assert mixed_license["assets_checked"] == 1
    assert mixed_license["referenced_assets_checked"] == 1
    assert {
        item["asset_id"] for item in mixed_license["unresolved"]
    } == {"native-mix"}


def test_deliver_reuses_assembled_artifact_and_detects_checksum_drift(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient, with_tracks=False)
    assembled = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert assembled.status_code == 200, assembled.text
    assembled_path = Path(assembled.json()["output"]["path"])
    assert assembled_path.is_file()

    delivered = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    assert body["materialization"]["assemble"]["reused"] is True
    assert body["video"]["source_path"] == str(assembled_path)
    assert body["video"]["real"] is True
    # Native policy: the mixed audio track is extracted as the native stem.
    stems = body["deliverables"]["stems"]
    assert len(stems) == 1
    assert stems[0]["track_type"] == "native"
    assert stems[0]["real"] is True and Path(stems[0]["path"]).is_file()
    assert probe_media(stems[0]["path"])["has_audio"] is True
    with dclient.app.state.db.connect() as db:
        assemble_jobs = db.execute(
            "SELECT COUNT(*) FROM job WHERE type='assemble'"
        ).fetchone()[0]
    assert assemble_jobs == 1  # deliver reused the render, did not re-assemble

    # A receipt is immutable: re-delivering the same cut replays it instead of
    # re-rendering (and never silently overwrites the delivered files).
    replay = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True

    # Corrupting a cached render before a first delivery is detected and blocks
    # delivery (no silent fallback to a fake video).
    cut2 = create_approved_cut(dclient, ("r1",))
    add_review(dclient, cut2["id"], cut2["version"], verdict="pass", reviewer="alice")
    second_assemble = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut2["id"], "execute": True, "strict": True},
    )
    assert second_assemble.status_code == 200, second_assemble.text
    second_path = Path(second_assemble.json()["output"]["path"])
    second_path.write_bytes(b"corrupted-after-assemble")
    drifted = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut2["id"]})
    assert drifted.status_code == 409, drifted.text
    reasons = drifted.json()["details"]["reasons"]
    assert any(
        reason["code"] in ("assembled_checksum_drift", "clip_not_decodable")
        for reason in reasons
    )


def test_deliver_strict_vs_auto_with_missing_and_undecodable_media(dclient):
    require_ffmpeg(dclient.tmp_path)
    # Register a verified audio lane so the strict audio_license gate is
    # satisfied and these cases still exercise materialization failures.
    dialogue = make_wav(dclient, "audio/d1.wav")
    seed_audio_asset(dclient, "d1", license_status="verified", type="dialogue")
    tracks = [
        {"type": "dialogue", "asset_id": "d1", "version": 1, "path": dialogue}
    ]
    # 1) Missing render file -> hard failure in both modes (never faked).
    seed_render(dclient, "r1", path=str(dclient.tmp_path / "clips" / "missing.mp4"))
    cut = create_approved_cut(dclient, ("r1",), tracks=tracks)
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    for mode in ("auto", "strict"):
        response = dclient.post(
            f"{BASE}/episodes/{EP}/deliver",
            json={"cut_id": cut["id"], "mode": mode},
        )
        assert response.status_code == 409, response.text
        detail = response.json()["details"]
        assert detail["mode"] == mode
        assert detail["reasons"][0]["gate"] == "materialization"
        assert detail["reasons"][0]["code"] == "clip_missing"
        assert detail["checks"][0]["check"] == "materialization"
        assert detail["checks"][0]["passed"] is False
        # The four standard gates still reported and passing.
        gate_map = {gate["gate"]: gate for gate in detail["gates"]}
        assert set(gate_map) == {"cut_frozen", "tracks_fresh", "q3_review", "audio_license"}
        assert all(gate["passed"] for gate in gate_map.values())

    # 2) Existing but undecodable media (dummy bytes): auto degrades explicitly,
    #    strict refuses.
    dummy = make_file(dclient, "clips/dummy.mp4", "definitely not a video")
    seed_render(dclient, "r1", path=dummy)
    cut2 = create_approved_cut(dclient, ("r1",), tracks=tracks)
    add_review(dclient, cut2["id"], cut2["version"], verdict="pass", reviewer="alice")
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut2["id"], "mode": "strict"},
    )
    assert strict.status_code == 409, strict.text
    strict_body = strict.json()
    assert strict_body["details"]["reasons"][0]["code"] == "clip_not_decodable"
    assert strict_body["details"]["reasons"][0]["phase"] == "assemble"

    degraded = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut2["id"]}
    )
    assert degraded.status_code == 200, degraded.text
    body = degraded.json()
    assert body["degraded"] is True
    assert body["video"]["real"] is False
    assert body["video"]["degraded"] is True
    assert body["video"]["degraded_reasons"][0]["code"] == "clip_not_decodable"
    assert body["checks"][0]["check"] == "materialization"
    assert body["checks"][0]["passed"] is False
    placeholder = json.loads(
        Path(body["deliverables"]["full_subs"]["path"]).read_text(encoding="utf8")
    )
    assert placeholder["placeholder"] is True
    assert placeholder["playable"] is False
    assert placeholder["degraded"] is True
    assert placeholder["reasons"][0]["code"] == "clip_not_decodable"
    assert body["audit_report"]["delivery"]["degraded"] is True

    # A degraded auto receipt must not satisfy a later strict request.
    strict_replay = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut2["id"], "mode": "strict"},
    )
    assert strict_replay.status_code == 409, strict_replay.text
    replay_detail = strict_replay.json()
    assert replay_detail["code"] == "delivery_gate_failed"
    assert replay_detail["details"]["mode"] == "strict"
    assert replay_detail["details"]["reasons"]
    assert replay_detail["details"]["reasons"][0]["gate"] == "materialization"
    assert (
        replay_detail["details"]["existing_delivery_id"]
        == body["delivery_id"]
    )
    still_auto = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut2["id"]}
    )
    assert still_auto.status_code == 200
    assert still_auto.json()["idempotent_replay"] is True
    assert still_auto.json()["degraded"] is True


def test_deliver_missing_track_and_license_details(dclient):
    require_ffmpeg(dclient.tmp_path)
    clip = make_clip(dclient, "clips/r1.mp4")
    seed_render(dclient, "r1", path=clip)
    _set_policy(dclient, "external_dub")
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[
            {
                "type": "dialogue",
                "asset_id": "d1",
                "version": 1,
                "path": str(dclient.tmp_path / "audio" / "gone.wav"),
            }
        ],
    )
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    response = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert response.status_code == 409, response.text
    reasons = response.json()["details"]["reasons"]
    assert any(reason["code"] == "track_file_missing" for reason in reasons)


def test_deliver_subtitles_gate_when_no_dialogue_source(dclient):
    clip = make_file(dclient, "clips/r1.mp4", "dummy-media")
    seed_render(dclient, "r1", path=clip)
    cut = create_approved_cut(dclient, ("r1",))
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    with dclient.app.state.db.write() as db:
        db.execute("UPDATE shot SET storyboard_json=NULL WHERE episode_id=?", (EP,))
    response = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert response.status_code == 409, response.text
    detail = response.json()["details"]
    assert detail["checks"][0]["check"] == "subtitles"
    assert detail["checks"][0]["passed"] is False
    assert detail["reasons"][0]["gate"] == "subtitles"
    assert detail["reasons"][0]["code"] == "no_script_lines"


def test_delivery_audit_scope_auth_and_404(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    ok = dclient.get(f"{BASE}/episodes/{EP}/delivery-audit")
    assert ok.status_code == 200, ok.text
    doc = ok.json()
    assert doc["delivery"]["available"] is False
    assert doc["schema"] == "tela.delivery.audit_full.v1"

    unknown = dclient.get(f"{BASE}/episodes/NOPE/delivery-audit")
    assert unknown.status_code == 404

    # The reviews module keeps the public audit-report route untouched.
    reviews_route = dclient.get(f"{BASE}/episodes/{EP}/audit-report")
    assert reviews_route.status_code == 200
    assert isinstance(reviews_route.json()["reviews"], list)

    # Produce-only token cannot read the audit; no token is 401.
    provision_token(dclient, ["produce"], series=[SERIES])
    assert dclient.get(f"{BASE}/episodes/{EP}/delivery-audit").status_code == 403
    dclient.headers.pop("Authorization", None)
    assert dclient.get(f"{BASE}/episodes/{EP}/delivery-audit").status_code == 401

    # Direct handler call (as existing delivery tests do) stays consistent.
    doc2 = delivery_audit_report(dclient)
    assert doc2["episode_id"] == EP and doc2["cut"]["id"] == cut["id"]


def test_deliver_strict_include_stems_false_still_reports_missing_lane_stems(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient)
    assembled = dclient.post(
        f"{BASE}/episodes/{EP}/assemble",
        json={"cut_id": cut["id"], "execute": True, "strict": True},
    )
    assert assembled.status_code == 200, assembled.text
    for stem in assembled.json()["stems"]:
        Path(stem["path"]).unlink()
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict", "include_stems": False},
    )
    assert strict.status_code == 409, strict.text
    detail = strict.json()["details"]
    assert detail["mode"] == "strict"
    assert any(
        reason["code"] == "stems_unavailable" and reason["phase"] == "stems"
        for reason in detail["reasons"]
    )
    checks = {check["check"]: check for check in detail["checks"]}
    assert checks["materialization"]["passed"] is True
    assert checks["stems"]["passed"] is False
    assert checks["stems"]["detail"]["requested"] is False
    lane_issues = checks["stems"]["detail"]["lane_issues"]
    assert {issue["track_type"] for issue in lane_issues} == {"dialogue", "music"}

    # Auto mode omits stems as requested but still surfaces the missing lanes.
    auto = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "auto", "include_stems": False},
    )
    assert auto.status_code == 200, auto.text
    body = auto.json()
    assert body["deliverables"]["stems"] == []
    checks = {check["check"]: check for check in body["checks"]}
    assert checks["stems"]["passed"] is False
    assert checks["stems"]["detail"]["lane_issues"]


def test_deliver_strict_blocks_burn_in_failure_and_auto_stays_sidecar_only(dclient):
    require_ffmpeg(dclient.tmp_path)
    cut = _prepare_real_episode(dclient)
    from app.delivery.ffmpeg_runner import FfmpegRunner

    dclient.app.state.ffmpeg_runner = _NoAssRunner(FfmpegRunner(dclient.tmp_path))
    strict = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "strict", "burn_in": True},
    )
    assert strict.status_code == 409, strict.text
    detail = strict.json()["details"]
    assert detail["mode"] == "strict"
    reason = detail["reasons"][0]
    assert reason["gate"] == "materialization"
    assert reason["code"] == "subtitle_burn_in_unsupported"
    assert reason["phase"] == "burn_in"
    checks = {check["check"]: check for check in detail["checks"]}
    assert checks["materialization"]["passed"] is True
    assert checks["video_deliverables"]["passed"] is False
    assert checks["video_deliverables"]["detail"]["burned_in"] is False
    assert (
        checks["video_deliverables"]["detail"]["burn_in_reason"]
        == "subtitle_burn_in_unsupported"
    )

    # Auto mode keeps the documented sidecar fallback and reports the reason.
    auto = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": cut["id"], "mode": "auto", "burn_in": True},
    )
    assert auto.status_code == 200, auto.text
    body = auto.json()
    assert body["degraded"] is False
    assert body["video"]["real"] is True
    assert body["video"]["burned_in"] is False
    assert body["video"]["note"] == "full_subs is the unsubtitled cut; see subtitles sidecars"
    assert body["materialization"]["burn_in"]["reason"] == "subtitle_burn_in_unsupported"
    assert body["deliverables"]["full_subs"]["burned_in"] is False
