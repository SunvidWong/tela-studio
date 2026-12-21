"""Shared fixtures/helpers for Delivery API tests (``test_delivery_*.py``)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.delivery import include_delivery_router
from app.main import create_app

BASE = "/api/v1"
SERIES = "s1"
EP = "EP01"
SHOT = "s1-01"
STORYBOARD = {
    "beats": [
        {
            "start_frame": 0,
            "end_frame": 147,
            "text": "Hello Ollie, let us begin.",
            "speaker": "Stella",
            "target": True,
        },
        {
            "start_frame": 147,
            "end_frame": 294,
            "text": "Great work today!",
            "speaker": "Ollie",
        },
    ]
}


def provision_token(
    client, scopes, *, series=None, rate_limit=1000, daily_write_limit=1000
) -> str:
    holder = {}

    def deliver(token):
        holder["token"] = token
        client.headers.update({"Authorization": "Bearer " + token})

    with client.app.state.db.write() as db:
        provision(
            db,
            "tester",
            list(scopes),
            deliver,
            series,
            rate_limit=rate_limit,
            daily_write_limit=daily_write_limit,
        )
    return holder["token"]


@contextmanager
def make_delivery_client(tmp_path):
    app = create_app(Settings(data_root=tmp_path))
    include_delivery_router(app)
    with TestClient(app) as client:
        with app.state.db.write() as db:
            db.execute(
                "INSERT INTO series(id,name,width,height,frame_count,fps,audio_policy) "
                "VALUES(?,?,?,?,?,?,?)",
                (SERIES, "Ollie", 1376, 768, 294, 24, "native"),
            )
            db.execute(
                "INSERT INTO episode(id,series_id,status) VALUES(?,?,?)",
                (EP, SERIES, "planned"),
            )
            db.execute(
                "INSERT INTO shot(id,episode_id,status,storyboard_json) VALUES(?,?,?,?)",
                (SHOT, EP, "ready", json.dumps(STORYBOARD)),
            )
        provision_token(client, ["read", "produce", "review"], series=[SERIES])
        client.tmp_path = tmp_path
        yield client


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def create_cut(
    client,
    render_ids=("r1",),
    *,
    tracks=None,
    clips=None,
    trim=None,
    intro=None,
    outro=None,
    transitions=None,
    overlays=None,
    video_effects=None,
    note=None,
    ep=EP,
    headers=None,
):
    payload = {"render_ids": list(render_ids)}
    if tracks is not None:
        payload["tracks"] = tracks
    if clips is not None:
        payload["clips"] = clips
    if trim is not None:
        payload["trim"] = trim
    if intro is not None:
        payload["intro"] = intro
    if outro is not None:
        payload["outro"] = outro
    if transitions is not None:
        payload["transitions"] = transitions
    if overlays is not None:
        payload["overlays"] = overlays
    if video_effects is not None:
        payload["video_effects"] = video_effects
    if note is not None:
        payload["note"] = note
    response = client.post(
        f"{BASE}/episodes/{ep}/cuts", json=payload, headers=headers or {}
    )
    assert response.status_code == 200, response.text
    return response.json()


def approve_cut(client, cut_id, expected_version, *, headers=None, note=None):
    payload = {"expected_version": expected_version}
    if note is not None:
        payload["note"] = note
    response = client.post(
        f"{BASE}/cuts/{cut_id}/approve", json=payload, headers=headers or {}
    )
    assert response.status_code == 200, response.text
    return response.json()


def create_approved_cut(client, render_ids=("r1",), *, tracks=None, clips=None, **kwargs):
    cut = create_cut(client, render_ids, tracks=tracks, clips=clips, **kwargs)
    return approve_cut(client, cut["id"], cut["version"])


def add_review(
    client,
    subject_id,
    expected_version,
    *,
    gate="Q3",
    verdict="pass",
    reviewer="alice",
    subject_type="cut",
    review_id=None,
):
    review_id = review_id or f"rv_{subject_type}_{gate}_{expected_version}"
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,reviewer)
               VALUES(?,?,?,?,?,?,?)""",
            (
                review_id,
                subject_type,
                subject_id,
                expected_version,
                gate,
                verdict,
                reviewer,
            ),
        )
    return review_id


def delivery_audit_report(client, ep=EP):
    """Invoke Delivery's audit-report handler directly.

    In the integrated app the reviews module owns GET /episodes/{ep}/audit-report
    (include_delivery_router keeps the existing route), so delivery tests that
    inspect the delivery audit document call the handler with app.state wired.
    """

    from types import SimpleNamespace

    from app.delivery.routes import audit_report_route

    user = SimpleNamespace(check=lambda _series_id: None)
    request = SimpleNamespace(app=client.app)
    return audit_report_route(request, ep, user)


def seed_render(client, render_id, *, shot_id=SHOT, path=None, version=1, status="rendered"):
    with client.app.state.db.write() as db:
        db.execute(
            "INSERT OR REPLACE INTO render(id,shot_id,version,path,status) VALUES(?,?,?,?,?)",
            (render_id, shot_id, version, path, status),
        )


def seed_audio_asset(
    client,
    asset_id,
    *,
    license_status="verified",
    path=None,
    version=1,
    type="music",
    status="ready",
    voice_id=None,
):
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO audio_asset(id,type,version,path,voice_id,license_status,status)
               VALUES(?,?,?,?,?,?,?)""",
            (asset_id, type, version, path, voice_id, license_status, status),
        )


def seed_voice(client, voice_id, *, revoked_at=None, status="active", expires_at=None):
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO voice_profile(id,name,provider,consent_hash,consent_scope,expires_at,revoked_at,status)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                voice_id,
                voice_id,
                "local",
                "hash",
                "episode",
                expires_at,
                revoked_at,
                status,
            ),
        )


def make_file(client, name: str, content: str = "dummy media") -> str:
    target = Path(client.tmp_path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf8")
    return str(target)


# ---------------------------------------------------------------------------
# Real media helpers (ffmpeg lavfi).  Tests needing them skip when ffmpeg is
# absent so the plan/argv tests still run everywhere.
# ---------------------------------------------------------------------------


def ffmpeg_binary(data_root=None):
    """Locate ffmpeg through the delivery runner discovery order."""

    from app.delivery.ffmpeg_runner import FfmpegRunner

    runner = FfmpegRunner(data_root or Path(__file__).parent)
    return runner.ffmpeg_path, runner.ffprobe_path


def require_ffmpeg(data_root=None):
    import pytest

    ffmpeg, ffprobe = ffmpeg_binary(data_root)
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe not available in this environment")
    return ffmpeg, ffprobe


def _run(argv):
    import subprocess

    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"media generation failed ({argv[0]}): {proc.stderr[-500:]}"
        )
    return proc


def make_clip(
    client,
    name: str,
    *,
    seconds: float = 12.25,
    fps: int = 24,
    size: str = "160x120",
    freq: int = 440,
    with_audio: bool = True,
) -> str:
    """Generate a real, decodable MP4 (testsrc + sine) inside data_root."""

    ffmpeg, _ = require_ffmpeg(client.tmp_path)
    target = Path(client.tmp_path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size={size}:rate={fps}:duration={seconds}",
    ]
    if with_audio:
        argv += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:duration={seconds}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
        ]
    else:
        argv += [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
        ]
    argv.append(str(target))
    _run(argv)
    return str(target)


def make_wav(
    client,
    name: str,
    *,
    seconds: float = 12.25,
    freq: int = 330,
    sample_rate: int = 48000,
) -> str:
    """Generate a real PCM WAV (sine tone) inside data_root."""

    ffmpeg, _ = require_ffmpeg(client.tmp_path)
    target = Path(client.tmp_path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate={sample_rate}:duration={seconds}",
            "-c:a",
            "pcm_s16le",
            str(target),
        ]
    )
    return str(target)


def probe_media(path):
    """ffprobe a produced file through the delivery runner."""

    from app.delivery.ffmpeg_runner import FfmpegRunner

    runner = FfmpegRunner(Path(path).resolve().parent)
    return runner.probe(path).to_dict()


class FakeFfmpegRunner:
    """Deterministic stand-in for FfmpegRunner (argv/flow tests, no binary)."""

    ffmpeg_path = "ffmpeg"
    ffprobe_path = "ffprobe"

    def __init__(
        self,
        *,
        available=True,
        probe_ok=True,
        fail_on=None,
        frames=552,
        duration=23.0,
        has_ass=False,
        has_vidstab=True,
        has_lut3d=True,
        create_outputs=True,
    ):
        self.available = available
        self.ffprobe_available = available
        self.probe_ok = probe_ok
        self.fail_on = fail_on
        self.frames = frames
        self.duration = duration
        self.has_ass = has_ass
        self.has_vidstab = has_vidstab
        self.has_lut3d = has_lut3d
        self.create_outputs = create_outputs
        self.commands = []
        self.probed = []

    def diagnostics(self):
        return {
            "available": self.available,
            "ffmpeg": self.ffmpeg_path if self.available else None,
            "ffprobe": self.ffprobe_path if self.available else None,
            "searched": ["fake"],
        }

    def capabilities(self):
        return {
            "available": self.available,
            "filters_known": True,
            "has_ass": self.has_ass,
            "has_loudnorm": True,
            "has_sidechaincompress": True,
            "has_vidstab": self.has_vidstab,
            "has_lut3d": self.has_lut3d,
            "has_libx264": True,
            "has_aac": True,
            "has_pcm_s16le": True,
        }

    def supports_filter(self, name):
        if name == "ass":
            return self.has_ass
        if name in ("vidstabdetect", "vidstabtransform"):
            return self.has_vidstab
        if name == "lut3d":
            return self.has_lut3d
        return False

    def run(self, argv, timeout=None, cancel_event=None, validate=True):
        from app.delivery.ffmpeg_runner import RunResult

        command = [str(part) for part in argv]
        self.commands.append(command)
        output = command[-1] if command else ""
        failed = bool(self.fail_on and self.fail_on in " ".join(command))
        if failed:
            return RunResult(
                ok=False,
                command=tuple(command),
                returncode=1,
                stderr="fake runner failure",
                error="fake runner failure",
            )
        if self.create_outputs and output and output != "-":
            target = Path(output)
            if not target.is_absolute():
                target = Path.cwd() / target
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"FAKE-MEDIA:" + target.name.encode("utf8"))
        return RunResult(ok=True, command=tuple(command), returncode=0)

    def run_all(self, commands, timeout=None, cancel_event=None):
        results = []
        error = None
        for index, command in enumerate(commands):
            result = self.run(command)
            results.append(result.to_dict())
            if not result.ok:
                error = f"command {index} failed: {result.error}"
                break
        return {
            "ok": error is None,
            "error": error,
            "results": results,
            "executed": len(results),
            "total": len(commands),
        }

    def probe(self, path):
        from app.delivery.ffmpeg_runner import ProbeResult

        self.probed.append(str(path))
        exists = Path(str(path)).is_file()
        if not self.probe_ok or not exists:
            return ProbeResult(
                ok=False,
                path=str(path),
                error="file_missing" if not exists else "fake_probe_failed",
            )
        return ProbeResult(
            ok=True,
            path=str(path),
            format_name="mov,mp4",
            duration_sec=self.duration,
            size_bytes=Path(str(path)).stat().st_size,
            has_video=True,
            has_audio=True,
            video={
                "codec_name": "h264",
                "width": 160,
                "height": 120,
                "fps": 24.0,
                "frame_count": self.frames,
                "duration_sec": self.duration,
            },
            audio={
                "codec_name": "aac",
                "sample_rate": 48000,
                "channels": 2,
                "duration_sec": self.duration,
            },
            stream_count=2,
        )


def sse_events(client, since=0):
    response = client.get(f"{BASE}/events", params={"since": since})
    assert response.status_code == 200
    items = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            items.append(json.loads(line[len("data: ") :]))
    return items
