"""Tests for Resolve render/subtitle/GUI enhancements and deliver auto-trigger.

All Resolve interaction uses deterministic fakes/injected runners; no Resolve
installation, GPU or network is required.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_delivery_resolve_bridge import (
    FakeProject,
    FakeProjectManager,
    FakeResolve,
    FakeTimeline,
    _FakeBridgeRunner,
    _success_receipt,
    bridge,
)
from test_delivery_support import (
    BASE,
    EP,
    add_review,
    create_approved_cut,
    make_delivery_client,
    make_file,
    provision_token,
    seed_audio_asset,
    seed_render,
)

from app.core.config import Settings
from app.delivery import include_delivery_router
from app.delivery import resolve_bridge as bridge_api
from app.delivery.models import ResolveBridgeRequest
from app.jobs.subprocess_runner import ProcessResult
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PATH = REPO_ROOT / "scripts" / "resolve" / "resolve_bridge.py"


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _bridge_ready(dclient, *, render_name="clips/r1.mp4"):
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, render_name))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
    )
    seed_audio_asset(dclient, "m1", license_status="verified", path=m1)
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    return cut


# ---------------------------------------------------------------------------
# Script: subtitle append + MoveItems workaround
# ---------------------------------------------------------------------------


class _CueItem:
    def __init__(self, name: str, start: float, end: float):
        self.name = name
        self.start = start
        self.end = end

    def GetName(self):
        return self.name

    def GetStart(self, subframePrecision=False):
        return self.start

    def GetEnd(self, subframePrecision=False):
        return self.end

    def GetDuration(self, subframePrecision=False):
        return self.end - self.start

    def GetProperties(self):
        return {}


class _MovingTimeline(FakeTimeline):
    """Emulates Resolve 21.2 appending SRT cues at timeline end + MoveItems."""

    def __init__(self, name: str, *, frames: int = 294, cues=None, move_result=True):
        super().__init__(name, frames=frames)
        self.cues = cues if cues is not None else [
            ("Hello Ollie", 0.0, 2.0),
            ("Great work today!", 4.0, 6.5),
        ]
        self.move_result = move_result
        self.move_calls = []
        self.subtitle_cues: list[_CueItem] = []

    def _fps(self):
        return 24.0

    def AppendToTimeline(self, items):  # patched onto the fake media pool
        raise AssertionError("timeline append is routed via FakeMediaPool")

    def add_cues_at_end(self):
        offset = self.frames
        self.subtitle_cues = []
        for name, start_sec, end_sec in self.cues:
            start = offset + round(start_sec * self._fps())
            end = offset + round(end_sec * self._fps())
            self.subtitle_cues.append(_CueItem(name, start, end))
        if self.tracks.get("subtitle"):
            self.tracks["subtitle"][0] = list(self.subtitle_cues)
        else:
            self.tracks["subtitle"] = [list(self.subtitle_cues)]
        self.frames = max(item.end for item in self.subtitle_cues)

    def GetItemListInTrack(self, track_type, index):
        if (
            track_type == "subtitle"
            and index == 1
            and self.subtitle_cues
            and self.tracks.get("subtitle")
        ):
            return list(self.subtitle_cues)
        return super().GetItemListInTrack(track_type, index)

    def DeleteTrack(self, track_type, track_index):
        deleted = super().DeleteTrack(track_type, track_index)
        if deleted and track_type == "subtitle":
            self.subtitle_cues = []
        return deleted

    def MoveItems(self, items, position, moveLinkedItems=True, subframePrecision=False):
        self.move_calls.append((list(items), dict(position), moveLinkedItems))
        if not self.move_result or not items:
            return False
        ordered = sorted(items, key=lambda item: item.GetStart())
        delta = float(position.get("startFrame", 0)) - ordered[0].GetStart()
        for item in ordered:
            item.start = item.GetStart() + delta
            item.end = item.GetEnd() + delta
        self.frames = max(self.initial_frames, max(item.end for item in ordered))
        return True


def _moving_bridge(tmp_path: Path, timeline: _MovingTimeline, srt: Path):
    project = FakeProject("proj")
    project.timelines = [timeline]
    pool = project.media_pool

    def import_timeline(path, options=None):
        return timeline

    def append(items):
        timeline.add_cues_at_end()
        return list(timeline.subtitle_cues)

    pool.ImportTimelineFromFile = import_timeline
    pool.AppendToTimeline = append
    return bridge.run_bridge(
        export_path=_write_export(tmp_path),
        project_name="proj",
        timeline_name=timeline.name,
        subtitle_path=srt,
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
    )


def _write_export(tmp_path: Path) -> Path:
    target = tmp_path / "EP01.fcpxml"
    target.write_text("<fcpxml/>", encoding="utf8")
    return target


def test_bridge_subtitle_append_is_repositioned_with_move_items(tmp_path):
    srt = tmp_path / "EP01.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nHello Ollie\n\n"
        "2\n00:00:04,000 --> 00:00:06,500\nGreat work today!\n",
        encoding="utf8",
    )
    timeline = _MovingTimeline("tl", frames=294)
    receipt = _moving_bridge(tmp_path, timeline, srt)
    assert receipt["ok"] is True
    assert receipt["verified"] is True
    assert receipt["status"] == "pushed"
    assert receipt["subtitles_imported"] is True
    subtitles = receipt["subtitles"]
    assert subtitles["srt_imported"] is True
    assert subtitles["method"] == "append_move_items"
    assert subtitles["timeline_extended"] is True
    assert subtitles["timeline_end_before"] == 294
    assert subtitles["timeline_end_after_append"] == 450
    assert subtitles["timeline_end_after"] == 294
    assert subtitles["timeline_end_restored"] is True
    assert subtitles["moved"] is True
    assert subtitles["cue_count"] == 2
    assert subtitles["cue_count_expected"] == 2
    assert subtitles["cues_match"] is True
    assert [cue["start"] for cue in subtitles["reported_cues"]] == [0, 96]
    assert [cue["end"] for cue in subtitles["reported_cues"]] == [48, 156]
    assert timeline.move_calls and timeline.move_calls[0][1] == {
        "trackIndex": 1,
        "startFrame": 0,
    }
    assert receipt["verification"]["checks"]["subtitle_import_ok"] is True
    assert receipt["verification"]["checks"]["subtitles_content_imported"] is True
    assert not any("rolled back" in warning for warning in receipt["warnings"])


def test_bridge_subtitle_move_failure_rolls_back(tmp_path):
    srt = tmp_path / "EP01.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nHello Ollie\n",
        encoding="utf8",
    )
    timeline = _MovingTimeline(
        "tl", frames=294, cues=[("Hello Ollie", 0.0, 2.0)], move_result=False
    )
    receipt = _moving_bridge(tmp_path, timeline, srt)
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["status"] == "pushed_unverified"
    assert receipt["subtitles_imported"] is False
    subtitles = receipt["subtitles"]
    assert subtitles["method"] == "rollback"
    assert subtitles["rolled_back"] is True
    assert subtitles["timeline_end_restored"] is True
    assert subtitles["moved"] is False
    assert subtitles["timeline_end_after"] == 294
    assert any("MoveItems failed" in warning for warning in receipt["warnings"])
    assert any("extended the timeline" in warning for warning in receipt["warnings"])


# ---------------------------------------------------------------------------
# Script: render API
# ---------------------------------------------------------------------------


class _RenderProject(FakeProject):
    def __init__(
        self,
        name: str,
        *,
        job_state: str = "Complete",
        error_text: str | None = None,
        write_file: bool = True,
    ):
        super().__init__(name)
        self.job_state = job_state
        self.error_text = error_text
        self.write_file = write_file
        self.format_and_codec = ("mov", "")
        self.render_mode = 1
        self.render_settings = None
        self.jobs = []
        self.started = []
        self.render_calls = []
        self.status_calls = 0

    def GetRenderFormats(self):
        return {"MP4": "mp4", "QuickTime": "mov"}

    def GetRenderCodecs(self, fmt):
        if fmt == "MP4":
            return {"H.264": "H264", "H.265": "H265"}
        return {}

    def SetCurrentRenderFormatAndCodec(self, fmt, codec):
        self.render_calls.append(("format", fmt, codec))
        self.format_and_codec = (str(fmt).lower(), codec)
        return True

    def GetCurrentRenderFormatAndCodec(self):
        return {
            "format": self.format_and_codec[0],
            "codec": self.format_and_codec[1],
        }

    def SetCurrentRenderMode(self, mode):
        self.render_mode = mode
        return True

    def GetCurrentRenderMode(self):
        return self.render_mode

    def SetRenderSettings(self, settings):
        self.render_settings = dict(settings)
        return True

    def AddRenderJob(self):
        job_id = "job-1"
        self.jobs.append(
            {
                "JobId": job_id,
                "RenderJobName": "Job 1",
                "TimelineName": "tl",
                "OutputFilename": f"{self.render_settings['CustomName']}.mp4",
                "FormatWidth": 1376,
                "FormatHeight": 768,
                "FrameRate": "24",
                "VideoFormat": "MP4",
                "VideoCodec": "H.264",
                "RenderMode": "Single clip",
            }
        )
        return job_id

    def GetRenderJobList(self):
        return list(self.jobs)

    def StartRendering(self, job_ids):
        self.started.append(list(job_ids))
        if self.job_state == "Complete" and self.write_file:
            target_dir = Path(self.render_settings["TargetDir"])
            target_dir.mkdir(parents=True, exist_ok=True)
            output = target_dir / f"{self.render_settings['CustomName']}.mp4"
            output.write_bytes(b"rendered-mp4-bytes")
        return True

    def GetRenderJobStatus(self, job_id):
        self.status_calls += 1
        if self.status_calls == 1:
            return {"JobStatus": "Rendering", "CompletionPercentage": 50}
        status = {"JobStatus": self.job_state, "CompletionPercentage": 100}
        if self.error_text:
            status["Error"] = self.error_text
        return status

    def IsRenderingInProgress(self):
        return self.status_calls < 2


def test_bridge_render_success_receipt(tmp_path):
    export = _write_export(tmp_path)
    project = _RenderProject("proj")
    output = tmp_path / "render" / "EP01_out.mp4"
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        expected_frames=294,
        render=True,
        render_output=output,
        render_format="MP4",
        render_codec="H264",
        render_subtitle_format="BurnIn",
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
        sleep=lambda _s: None,
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is True
    assert receipt["status"] == "pushed"
    render = receipt["render"]
    assert render["requested"] is True
    assert render["ok"] is True
    assert render["status"] == "complete"
    assert render["job_id"] == "job-1"
    assert render["format"] == "MP4"
    assert render["codec"] == "H264"
    assert render["output_filename"] == "EP01_out.mp4"
    assert render["output_size_bytes"] == len(b"rendered-mp4-bytes")
    assert render["output_sha256"] == bridge.sha256_file(output)
    assert render["file_count"] == 1
    assert render["subtitle_format"] == "BurnIn"
    assert receipt["verification"]["checks"]["render_ok"] is True
    assert project.render_settings["SubtitleFormat"] == "BurnIn"
    assert project.render_settings["ExportSubtitle"] is True
    assert project.render_settings["TargetDir"] == str(output.parent)


def test_bridge_render_failure_marks_unverified(tmp_path):
    export = _write_export(tmp_path)
    project = _RenderProject("proj", job_state="Failed", error_text="disk full")
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        expected_frames=294,
        render=True,
        render_output=tmp_path / "render" / "out.mp4",
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
        sleep=lambda _s: None,
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["status"] == "pushed_unverified"
    render = receipt["render"]
    assert render["requested"] is True
    assert render["ok"] is False
    assert render["status"] == "failed"
    assert render["error"]["code"] == "render_failed"
    assert "disk full" in render["error"]["message"]
    assert receipt["verification"]["checks"]["render_ok"] is False
    assert any("render failed" in warning for warning in receipt["warnings"])


def test_bridge_render_missing_output_marks_unverified(tmp_path):
    export = _write_export(tmp_path)
    project = _RenderProject("proj", job_state="Complete", write_file=False)
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        expected_frames=294,
        render=True,
        render_output=tmp_path / "render" / "out.mp4",
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
        sleep=lambda _s: None,
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["render"]["error"]["code"] == "render_output_missing"


# ---------------------------------------------------------------------------
# Script: GUI launch + external scripting diagnostics
# ---------------------------------------------------------------------------


def test_launch_resolve_gui_uses_gui_argv(tmp_path):
    install = tmp_path / "resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    captured = {}

    class FakeProc:
        pid = 4321

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProc()

    env = {
        "SYSTEMROOT": r"C:\Windows",
        "PYTHONPATH": "C:/ProgramData/.../Modules",
        "RESOLVE_SCRIPT_LIB": "fusionscript.dll",
    }
    proc = bridge.launch_resolve_gui(install, env, popen=fake_popen)
    assert proc.pid == 4321
    assert captured["argv"] == [str(install / "Resolve.exe")]
    assert "PYTHONPATH" not in captured["kwargs"]["env"]
    assert "RESOLVE_SCRIPT_LIB" not in captured["kwargs"]["env"]


def test_bridge_launch_gui_mode_and_mutual_exclusion(tmp_path):
    install = tmp_path / "resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    export = _write_export(tmp_path)
    resolve = FakeResolve(FakeProjectManager())
    state = {"calls": 0}

    class FakeModule:
        @staticmethod
        def scriptapp(name):
            state["calls"] += 1
            # First call (reuse check) sees no running instance; the wait loop
            # after launch sees the instance.
            return None if state["calls"] == 1 else resolve

    captured = {}

    class FakeProc:
        pid = 999

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        api_module=FakeModule,
        install_dir=install,
        launch_gui=True,
        connect_timeout=1.0,
        popen=fake_popen,
        sleep=lambda _s: None,
    )
    assert receipt["ok"] is True
    assert captured["argv"] == [str(install / "Resolve.exe")]
    assert receipt["resolve"]["launch_gui"] is True
    assert receipt["resolve"]["launch_nogui"] is False
    assert receipt["resolve"]["connection_mode"] == "launched_gui"

    both = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        resolve=resolve,
        launch_nogui=True,
        launch_gui=True,
    )
    assert both["ok"] is False
    assert both["error"]["code"] == "invalid_args"


def test_external_scripting_detection_env_config_and_probe_hint(tmp_path, monkeypatch):
    env_only = bridge.detect_external_scripting(
        env={"TELA_RESOLVE_EXTERNAL_SCRIPTING": "Local"}
    )
    assert env_only["detected"] == "local"
    assert env_only["source"] == "env"
    assert env_only["ok"] is True
    assert "External scripting using" in env_only["preference"]

    config = tmp_path / "config.dat"
    config.write_text("ExternalScripting = local\n", encoding="utf8")
    monkeypatch.setattr(
        bridge, "external_scripting_config_candidates", lambda env=None: [config]
    )
    parsed = bridge.detect_external_scripting(env={})
    assert parsed["detected"] == "local"
    assert parsed["source"] == "config_file"
    assert parsed["ok"] is True

    config.write_text("ExternalScripting = none\n", encoding="utf8")
    disabled = bridge.detect_external_scripting(env={})
    assert disabled["detected"] == "none"
    assert disabled["ok"] is False

    config.unlink()
    unknown = bridge.detect_external_scripting(env={})
    assert unknown["detected"] == "unknown"
    assert unknown["ok"] is None
    assert "Local" in unknown["note"]

    class NoResolveModule:
        @staticmethod
        def scriptapp(name):
            return None

    ticks = {"now": 0.0}

    def clock():
        return ticks["now"]

    def sleep(seconds):
        ticks["now"] += seconds

    probe = bridge.run_probe(
        api_module=NoResolveModule,
        env={"TELA_RESOLVE_EXTERNAL_SCRIPTING": "none"},
        clock=clock,
        sleep=sleep,
        connect_timeout=0.05,
    )
    assert probe["ok"] is False
    assert probe["status"] == "probe_failed"
    assert probe["external_scripting"]["detected"] == "none"
    details = probe["error"]["details"]
    assert "External scripting using" in details["hint"]
    assert details["external_scripting"]["detected"] == "none"


# ---------------------------------------------------------------------------
# Backend: status diagnostics + request/command building
# ---------------------------------------------------------------------------


def test_backend_external_scripting_status_and_config_parse(dclient, tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_RESOLVE_EXTERNAL_SCRIPTING", "local")
    status = bridge_api.resolve_bridge_status(dclient.app.state.settings)
    assert status["external_scripting"]["detected"] == "local"
    assert status["external_scripting"]["source"] == "env"
    assert status["external_scripting"]["ok"] is True
    assert "External scripting using" in status["external_scripting"]["preference"]
    assert str(tmp_path) not in json.dumps(status)

    config = tmp_path / "config.dat"
    config.write_text("ExternalScripting = network\n", encoding="utf8")
    monkeypatch.delenv("TELA_RESOLVE_EXTERNAL_SCRIPTING", raising=False)
    monkeypatch.setattr(
        bridge_api,
        "external_scripting_config_candidates",
        lambda env=None: [config],
    )
    parsed = bridge_api.detect_external_scripting(
        dclient.app.state.settings, env={}
    )
    assert parsed["detected"] == "network"
    assert parsed["source"] == "config_file"
    assert parsed["ok"] is True

    config.write_text("no scripting key here\n", encoding="utf8")
    unknown = bridge_api.detect_external_scripting(
        dclient.app.state.settings, env={}
    )
    assert unknown["detected"] == "unknown"
    assert "Local" in unknown["note"]


def test_resolve_bridge_request_validation_launch_and_render(dclient):
    _bridge_ready(dclient)
    both = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"launch_nogui": True, "launch_gui": True},
    )
    assert both.status_code == 422

    bad_render = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"render": True, "render_subtitle_format": "Burned"},
    )
    assert bad_render.status_code == 422

    bad_timeout = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"render": True, "render_timeout": 0},
    )
    assert bad_timeout.status_code == 422

    for payload in (
        {"render": True, "render_format": "-MP4"},
        {"render": True, "render_format": "--delete-project"},
        {"render": True, "render_codec": "--delete-project"},
        {"render": True, "render_codec": "H264\n"},
        {"render": True, "render_codec": "H264;rm"},
        {"render": True, "render_codec": "H264\x00"},
    ):
        bad = dclient.post(f"{BASE}/episodes/{EP}/resolve-bridge", json=payload)
        assert bad.status_code == 422, (payload, bad.text)

    model = ResolveBridgeRequest(
        format="fcpxml",
        launch_gui=True,
        render=True,
        render_output="render/custom.mp4",
        render_format="MP4",
        render_codec="H264",
        render_mode="individual",
        render_subtitle_format="BurnIn",
        render_timeout=120,
    )
    assert model.launch_gui is True and model.launch_nogui is False
    spaced = ResolveBridgeRequest(
        render_format="MXF OP1A", render_codec="H.264 NVIDIA"
    )
    assert spaced.render_format == "MXF OP1A"
    assert spaced.render_codec == "H.264 NVIDIA"


def test_resolve_bridge_endpoint_passes_render_args_and_public_render_block(
    dclient, tmp_path, monkeypatch
):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))

    def receipt_factory(receipt_path: Path):
        receipt = _success_receipt(receipt_path, verified=True)
        receipt["render"] = {
            "requested": True,
            "ok": True,
            "status": "complete",
            "job_id": "job-9",
            "job_status": {"JobStatus": "Complete", "CompletionPercentage": 100},
            "completion_percentage": 100,
            "format": "MP4",
            "format_extension": "mp4",
            "codec": "H264",
            "render_mode": "single",
            "subtitle_format": "BurnIn",
            "target_dir": r"D:\secret\out",
            "custom_name": "EP01_out",
            "output_filename": "EP01_out.mp4",
            "output_path": r"D:\secret\out\EP01_out.mp4",
            "output_size_bytes": 123,
            "output_sha256": "a" * 64,
            "files": [
                {
                    "name": "EP01_out.mp4",
                    "size": 123,
                    "sha256": "a" * 64,
                    "path": r"D:\secret\out\EP01_out.mp4",
                }
            ],
            "duration_sec": 4.0,
            "error": None,
        }
        receipt["resolve"]["connection_mode"] = "launched_nogui"
        receipt["subtitles"].update(
            {
                "method": "append_move_items",
                "moved": True,
                "cue_count": 2,
                "cue_count_expected": 2,
                "cues_match": True,
                "timeline_end_after_append": 450,
                "timeline_start_frame": 0,
                "reported_cues": [
                    {"track": 1, "name": "a", "start": 0, "end": 48, "duration": 48}
                ],
            }
        )
        return receipt

    runner = _FakeBridgeRunner(receipt_factory)
    dclient.app.state.resolve_bridge_runner = runner
    cut = _bridge_ready(dclient)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={
            "format": "fcpxml",
            "render": True,
            "render_output": "resolve/render/custom.mp4",
            "render_format": "MP4",
            "render_codec": "H264",
            "render_mode": "single",
            "render_subtitle_format": "BurnIn",
            "render_timeout": 300,
            "launch_gui": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    argv, kwargs = runner.calls[0]
    assert "--render" in argv
    assert "--render-output" in argv
    render_output_arg = argv[argv.index("--render-output") + 1]
    # The bridge receives a host-native absolute path (backslashes on Windows),
    # so compare with POSIX separators and the exact file suffix.
    render_output_path = Path(render_output_arg)
    assert render_output_path.as_posix().endswith("/resolve/render/custom.mp4")
    assert render_output_path.resolve().is_relative_to(
        Path(dclient.tmp_path).resolve()
    )
    assert argv[argv.index("--render-format") + 1] == "MP4"
    assert argv[argv.index("--render-codec") + 1] == "H264"
    assert argv[argv.index("--render-mode") + 1] == "single"
    assert argv[argv.index("--render-subtitle-format") + 1] == "BurnIn"
    assert argv[argv.index("--render-timeout") + 1] == "300.0"
    assert "--launch-gui" in argv
    assert "--launch-nogui" not in argv
    assert kwargs["timeout"] >= 360.0
    render_block = body["resolve_bridge"]["render"]
    assert render_block["requested"] is True
    assert render_block["ok"] is True
    assert render_block["output_filename"] == "EP01_out.mp4"
    assert render_block["output_sha256"] == "a" * 64
    assert render_block["file_count"] == 1
    assert "output_path" not in render_block
    assert "target_dir" not in render_block
    assert "secret" not in response.text
    subtitles = body["resolve_bridge"]["subtitles"]
    assert subtitles["method"] == "append_move_items"
    assert subtitles["cues_match"] is True
    assert subtitles["moved"] is True
    assert body["resolve_bridge"]["resolve"]["connection_mode"] == "launched_nogui"
    assert body["resolve_bridge"]["verified"] is True
    assert body["cut_id"] == cut["id"]


def test_resolve_bridge_render_output_path_must_stay_in_episode_root(
    dclient, tmp_path, monkeypatch
):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    runner = _FakeBridgeRunner(_success_receipt)
    dclient.app.state.resolve_bridge_runner = runner
    _bridge_ready(dclient)
    escaped = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "render": True, "render_output": "../../evil.mp4"},
    )
    assert escaped.status_code == 422
    assert escaped.json()["code"] == "invalid_path"

    # Default render output lands under the episode output root.
    ok = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "render": True},
    )
    assert ok.status_code == 200, ok.text
    argv = runner.calls[0][0]
    default_output = argv[argv.index("--render-output") + 1]
    assert default_output.endswith(".mp4")
    normalized = default_output.replace("\\", "/")
    assert f"/episodes/{EP}/out/" in normalized
    assert "/resolve/render/" in normalized


def test_resolve_bridge_model_execute_bridge_timeout_for_render(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(tmp_path))
    monkeypatch.delenv("TELA_RESOLVE_BRIDGE_CMD", raising=False)
    monkeypatch.delenv("TELA_RESOLVE_BRIDGE_TIMEOUT", raising=False)
    settings = dclient_settings(tmp_path)
    captured = {}

    def runner(argv, **kwargs):
        captured["argv"] = argv
        captured["timeout"] = kwargs["timeout"]
        return ProcessResult(args=tuple(argv), returncode=1, stdout="", stderr="")

    export = tmp_path / "EP01.fcpxml"
    export.write_text("<fcpxml/>", encoding="utf8")
    outcome = bridge_api.execute_bridge(
        settings,
        export_path=export,
        fmt="fcpxml",
        project_name="proj",
        timeline_name="tl",
        receipt_path=tmp_path / "receipt.json",
        launch_gui=True,
        render=True,
        render_output_path=tmp_path / "out.mp4",
        render_format="MP4",
        render_codec="H264",
        render_subtitle_format="BurnIn",
        render_timeout=900,
        runner=runner,
    )
    assert outcome["ok"] is False
    argv = captured["argv"]
    assert "--launch-gui" in argv
    assert "--render" in argv
    assert argv[argv.index("--render-timeout") + 1] == "900.0"
    assert captured["timeout"] == 960.0


def dclient_settings(tmp_path: Path):
    from app.core.config import Settings

    return Settings(data_root=tmp_path)


# ---------------------------------------------------------------------------
# Backend: deliver auto-trigger
# ---------------------------------------------------------------------------


def _enable_inline(dclient, runner):
    dclient.app.state.resolve_bridge_auto_executor = lambda fn: fn()
    dclient.app.state.resolve_bridge_runner = runner


def _auto_rows(dclient):
    with dclient.app.state.db.connect() as db:
        return list(
            db.execute(
                "SELECT * FROM resolve_bridge_auto_run ORDER BY created_at, rowid"
            )
        )


def test_deliver_auto_bridge_disabled_by_default(dclient):
    _bridge_ready(dclient)
    delivered = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={})
    assert delivered.status_code == 200, delivered.text
    auto = delivered.json()["resolve_bridge_auto"]
    assert auto["enabled"] is False
    assert auto["triggered"] is False
    assert auto["run_id"] is None
    assert _auto_rows(dclient) == []
    listing = dclient.get(f"{BASE}/episodes/{EP}/resolve-bridge/auto")
    assert listing.status_code == 200
    assert listing.json()["auto_enabled"] is False
    assert listing.json()["runs"] == []


def test_deliver_auto_bridge_setting_enabled_succeeds(dclient, monkeypatch):
    monkeypatch.setattr(
        dclient.app.state.settings, "resolve_bridge_auto_on_deliver", True
    )
    runner = _FakeBridgeRunner(_success_receipt)
    _enable_inline(dclient, runner)
    _bridge_ready(dclient)
    delivered = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={})
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    auto = body["resolve_bridge_auto"]
    assert auto["enabled"] is True
    assert auto["source"] == "settings"
    assert auto["triggered"] is True
    assert auto["status"] == "succeeded"
    assert auto["ok"] is True
    assert auto["verified"] is True
    assert auto["run_id"].startswith("rba_")
    assert auto["retry_endpoint"].endswith(f"/resolve-bridge/auto/{auto['run_id']}/retry")
    assert auto["run"]["attempts"] == 1
    assert auto["run"]["result"]["receipt_artifact_id"].startswith("art_")
    assert auto["run"]["result"]["verified"] is True
    assert auto["run"]["result"]["project_name"].startswith(f"tela_{EP}_")
    assert auto["run"]["result"]["timeline_name"] == "EP01_tl"
    assert auto["run"]["result"]["receipt_status"] == "pushed"
    argv = runner.calls[0][0]
    assert "--launch-nogui" in argv
    assert "--stop-resolve" in argv
    assert "--delete-project" not in argv
    rows = _auto_rows(dclient)
    assert len(rows) == 1
    assert rows[0]["status"] == "succeeded"
    assert rows[0]["delivery_id"] == body["delivery_id"]
    with dclient.app.state.db.connect() as db:
        receipt_count = db.execute(
            "SELECT COUNT(*) FROM delivery_artifact WHERE kind='resolve_bridge_receipt'"
        ).fetchone()[0]
        event_count = db.execute(
            "SELECT COUNT(*) FROM event WHERE type='resolve_bridge.completed'"
        ).fetchone()[0]
    assert receipt_count == 1
    assert event_count == 1
    listing = dclient.get(f"{BASE}/episodes/{EP}/resolve-bridge/auto")
    assert listing.status_code == 200
    data = listing.json()
    assert data["auto_enabled"] is True
    assert len(data["runs"]) == 1
    assert data["runs"][0]["run_id"] == auto["run_id"]
    assert data["runs"][0]["status"] == "succeeded"


def test_deliver_auto_bridge_env_switch_loaded(monkeypatch, tmp_path):
    monkeypatch.setenv("TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER", "1")
    with make_delivery_client(tmp_path) as client:
        runner = _FakeBridgeRunner(_success_receipt)
        _enable_inline(client, runner)
        _bridge_ready(client)
        delivered = client.post(f"{BASE}/episodes/{EP}/deliver", json={})
        assert delivered.status_code == 200, delivered.text
        auto = delivered.json()["resolve_bridge_auto"]
        assert auto["enabled"] is True
        assert auto["triggered"] is True
        assert auto["status"] == "succeeded"


def test_deliver_auto_bridge_request_override_failure_and_retry(dclient):
    runner = _FakeBridgeRunner(
        None,
        returncode=2,
        stdout=json.dumps(
            {
                "schema": "tela.resolve_bridge.receipt.v1",
                "ok": False,
                "status": "failed",
                "error": {
                    "code": "resolve_not_running",
                    "message": "DaVinci Resolve is not running",
                    "details": {
                        "hint": "Set Preferences > System > General > External scripting using = Local",
                        "external_scripting": {
                            "required": "local",
                            "preference": "Preferences > System > General > External scripting using",
                            "detected": "none",
                            "source": "env",
                            "ok": False,
                            "note": "disabled",
                        },
                    },
                },
            }
        ),
    )
    _enable_inline(dclient, runner)
    _bridge_ready(dclient)
    delivered = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"auto_resolve_bridge": True},
    )
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    auto = body["resolve_bridge_auto"]
    assert auto["enabled"] is True
    assert auto["source"] == "request"
    assert auto["triggered"] is True
    assert auto["status"] == "failed"
    assert auto["ok"] is False
    assert auto["verified"] is False
    assert auto["error"]["code"] == "resolve_bridge_unavailable"
    assert auto["error"]["details"]["bridge_error"] == "resolve_not_running"
    assert auto["error"]["details"]["external_scripting"]["detected"] == "none"
    assert "External scripting using" in auto["error"]["details"]["hint"]
    assert body["delivery_id"].startswith("dlv_")
    assert body["deliverables"]["manifest"]["path"]
    assert len(_auto_rows(dclient)) == 1

    # Retry with a working bridge runner succeeds and bumps attempts.
    runner_success = _FakeBridgeRunner(_success_receipt)
    dclient.app.state.resolve_bridge_runner = runner_success
    retry = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge/auto/{auto['run_id']}/retry"
    )
    assert retry.status_code == 202, retry.text
    retried = retry.json()["resolve_bridge_auto"]
    assert retried["run_id"] == auto["run_id"]
    assert retried["status"] == "succeeded"
    assert retried["verified"] is True
    assert retried["attempts"] == 2
    assert retried["error"] is None
    rows = _auto_rows(dclient)
    assert len(rows) == 1
    assert rows[0]["attempts"] == 2

    # Setting enabled + explicit false must not trigger a new run.
    dclient.app.state.settings.resolve_bridge_auto_on_deliver = True
    other_cut = _bridge_ready(dclient)
    maybe = dclient.post(
        f"{BASE}/episodes/{EP}/deliver",
        json={"cut_id": other_cut["id"], "auto_resolve_bridge": False},
    )
    assert maybe.status_code == 200, maybe.text
    auto2 = maybe.json()["resolve_bridge_auto"]
    assert auto2["enabled"] is False
    assert auto2["source"] == "request"
    assert auto2["triggered"] is False
    assert len(_auto_rows(dclient)) == 1


def test_deliver_auto_bridge_idempotent_replay_does_not_reschedule(dclient):
    dclient.app.state.settings.resolve_bridge_auto_on_deliver = True
    runner = _FakeBridgeRunner(_success_receipt)
    _enable_inline(dclient, runner)
    _bridge_ready(dclient)
    headers = {"Idempotency-Key": "auto-key-1"}
    first = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"note": "ship"}, headers=headers
    )
    assert first.status_code == 200, first.text
    assert first.json()["resolve_bridge_auto"]["triggered"] is True
    replay = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"note": "ship"}, headers=headers
    )
    assert replay.status_code == 200, replay.text
    auto = replay.json()["resolve_bridge_auto"]
    assert auto["enabled"] is True
    assert auto["triggered"] is False
    assert auto["reason"] == "idempotent_replay"
    assert len(_auto_rows(dclient)) == 1
    assert len(runner.calls) == 1


def test_deliver_auto_bridge_busy_lock_marks_failed_and_retry(dclient):
    runner = _FakeBridgeRunner(_success_receipt)
    _enable_inline(dclient, runner)
    _bridge_ready(dclient)
    lock = bridge_api.try_acquire_bridge_lock(dclient.app.state.settings)
    assert lock is not None
    try:
        delivered = dclient.post(
            f"{BASE}/episodes/{EP}/deliver",
            json={"auto_resolve_bridge": True},
        )
    finally:
        lock.release()
    assert delivered.status_code == 200, delivered.text
    auto = delivered.json()["resolve_bridge_auto"]
    assert auto["triggered"] is True
    assert auto["status"] == "failed"
    assert auto["error"]["code"] == "resolve_bridge_busy"
    assert runner.calls == []
    retry = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge/auto/{auto['run_id']}/retry"
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["resolve_bridge_auto"]["status"] == "succeeded"
    assert len(runner.calls) == 1


def test_resolve_bridge_auto_retry_errors_and_list_scope(dclient):
    cut = _bridge_ready(dclient)
    missing = dclient.post(f"{BASE}/episodes/{EP}/resolve-bridge/auto/rba_missing/retry")
    assert missing.status_code == 404
    from datetime import UTC, datetime

    fresh = datetime.now(UTC).replace(microsecond=0).isoformat()
    stale = "2026-12-22T00:00:00Z"
    with dclient.app.state.db.write() as db:
        for run_id, status, updated in (
            ("rba_running", "running", fresh),
            ("rba_stale", "running", stale),
            ("rba_stale_list", "queued", stale),
        ):
            db.execute(
                """INSERT INTO resolve_bridge_auto_run(
                       id, episode_id, series_id, delivery_id, cut_id, cut_version,
                       status, trigger, attempts, format, request_json,
                       created_by, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    EP,
                    "s1",
                    "dlv_x",
                    cut["id"],
                    cut["version"],
                    status,
                    "deliver",
                    1,
                    "fcpxml",
                    "{}",
                    "tester",
                    updated,
                    updated,
                ),
            )
    running = dclient.post(f"{BASE}/episodes/{EP}/resolve-bridge/auto/rba_running/retry")
    assert running.status_code == 409
    assert running.json()["code"] == "resolve_bridge_auto_running"

    _enable_inline(dclient, _FakeBridgeRunner(_success_receipt))
    stale_retry = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge/auto/rba_stale/retry"
    )
    assert stale_retry.status_code == 202, stale_retry.text
    stale_body = stale_retry.json()["resolve_bridge_auto"]
    assert stale_body["status"] == "succeeded"
    assert stale_body["attempts"] == 2
    assert stale_body["verified"] is True

    not_failed = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge/auto/rba_stale/retry"
    )
    assert not_failed.status_code == 409
    assert not_failed.json()["code"] == "resolve_bridge_auto_not_failed"

    listing = dclient.get(f"{BASE}/episodes/{EP}/resolve-bridge/auto")
    assert listing.status_code == 200, listing.text
    data = listing.json()
    runs = {run["run_id"]: run for run in data["runs"]}
    assert {"rba_running", "rba_stale", "rba_stale_list"} <= set(runs)
    assert runs["rba_running"]["status"] == "running"
    assert runs["rba_stale"]["status"] == "succeeded"
    assert runs["rba_stale_list"]["status"] == "failed"
    assert runs["rba_stale_list"]["error"]["code"] == "interrupted"
    assert runs["rba_stale_list"]["retryable"] is True
    assert data["reaped_interrupted"] == 1
    assert listing.json()["options"]["launch_nogui"] is True
    assert listing.json()["options"]["stop_resolve"] is True


def test_resolve_bridge_auto_startup_recovery_marks_interrupted_and_retryable(
    tmp_path,
):
    with make_delivery_client(tmp_path) as client1:
        render_path = make_file(client1, "clips/r1.mp4")
        seed_render(client1, "r1", path=render_path)
        cut = create_approved_cut(client1, ("r1",))
        with client1.app.state.db.write() as db:
            for run_id, status in (
                ("rba_orphan_queued", "queued"),
                ("rba_orphan_running", "running"),
            ):
                db.execute(
                    """INSERT INTO resolve_bridge_auto_run(
                           id, episode_id, series_id, delivery_id, cut_id, cut_version,
                           status, trigger, attempts, format, request_json,
                           created_by, created_at, started_at, updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        run_id,
                        EP,
                        "s1",
                        "dlv_orphan",
                        cut["id"],
                        cut["version"],
                        status,
                        "deliver",
                        1,
                        "fcpxml",
                        "{}",
                        "tester",
                        "2026-12-22T00:00:00Z",
                        "2026-12-22T00:00:00Z" if status == "running" else None,
                        "2026-12-22T00:00:00Z",
                    ),
                )
    app2 = create_app(Settings(data_root=tmp_path))
    include_delivery_router(app2)
    with TestClient(app2) as client2:
        with client2.app.state.db.connect() as db:
            rows = {
                row["id"]: dict(row)
                for row in db.execute(
                    "SELECT id,status,error_json,finished_at FROM resolve_bridge_auto_run"
                ).fetchall()
            }
        assert set(rows) == {"rba_orphan_queued", "rba_orphan_running"}
        for row in rows.values():
            assert row["status"] == "failed"
            assert json.loads(row["error_json"])["code"] == "interrupted"
            assert json.loads(row["error_json"])["details"]["recovered_by"] == "startup"
            assert row["finished_at"]
        provision_token(client2, ["read", "produce"], series=["s1"])
        client2.app.state.resolve_bridge_auto_executor = lambda fn: fn()
        client2.app.state.resolve_bridge_runner = _FakeBridgeRunner(_success_receipt)
        retried = client2.post(
            f"{BASE}/episodes/{EP}/resolve-bridge/auto/rba_orphan_queued/retry"
        )
        assert retried.status_code == 202, retried.text
        body = retried.json()["resolve_bridge_auto"]
        assert body["status"] == "succeeded"
        assert body["verified"] is True
        assert body["attempts"] == 2


def test_produce_handoff_advertises_resolve_bridge_auto():
    from app.production import service as production_service

    assert "resolve_bridge" not in production_service.NOT_IMPLEMENTED
    assert "deliver" in production_service.NOT_IMPLEMENTED
    handoff = production_service._build_handoff(
        production_id="prod_test",
        episode_id=EP,
        reviews_summary={},
        cut_summary={},
        assemble_summary={},
        subtitles_summary={},
        dialogue_summary={},
    )
    assert handoff["links"]["resolve_bridge"].endswith(f"/episodes/{EP}/resolve-bridge")
    assert handoff["links"]["resolve_bridge_auto"].endswith(
        f"/episodes/{EP}/resolve-bridge/auto"
    )
    assert handoff["resolve_bridge_auto"]["delivery_field"] == "auto_resolve_bridge"
    assert (
        handoff["resolve_bridge_auto"]["enabled_setting"]
        == "TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER"
    )
