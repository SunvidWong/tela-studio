"""Tests for the Resolve bridge script and Delivery API integration.

The bridge script is driven with a deterministic fake Resolve scripting object,
so no DaVinci Resolve installation is required.  The API endpoint is exercised
with an injected fake runner that writes a real receipt JSON file.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    add_review,
    create_approved_cut,
    make_delivery_client,
    make_file,
    seed_audio_asset,
    seed_render,
)

from app.delivery import resolve_bridge as bridge_api
from app.jobs.subprocess_runner import ProcessResult

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PATH = REPO_ROOT / "scripts" / "resolve" / "resolve_bridge.py"


def _load_bridge_script():
    spec = importlib.util.spec_from_file_location(
        "tela_resolve_bridge_script", BRIDGE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = _load_bridge_script()


class FakeMediaPoolItem:
    def __init__(self, name: str):
        self.name = name

    def GetName(self) -> str:
        return self.name


class FakeTimelineItem:
    def __init__(self, name: str):
        self.name = name

    def GetName(self) -> str:
        return self.name


class FakeFolder:
    def __init__(self, clips):
        self.clips = list(clips)

    def GetClipList(self):
        return list(self.clips)


class FakeTimeline:
    def __init__(self, name: str, *, frames: int = 294):
        self.name = name
        self.frames = frames
        self.initial_frames = frames
        self.tracks = {
            "video": [[FakeTimelineItem("intro"), FakeTimelineItem("r1")]],
            "audio": [[FakeTimelineItem("dialogue:d1:v1")]],
            "subtitle": [],
        }
        self.added_tracks = []
        self.delete_track_result = True

    def GetName(self):
        return self.name

    def GetStartFrame(self):
        return 0

    def GetEndFrame(self):
        return self.frames

    def GetTrackCount(self, track_type):
        return len(self.tracks.get(track_type, []))

    def GetItemListInTrack(self, track_type, index):
        return list(self.tracks[track_type][index - 1])

    def AddTrack(self, track_type, subTrackType=None):
        self.added_tracks.append((track_type, subTrackType))
        self.tracks.setdefault(track_type, []).append([])
        return True

    def DeleteTrack(self, track_type, track_index):
        tracks = self.tracks.get(track_type, [])
        if 1 <= track_index <= len(tracks) and self.delete_track_result:
            del tracks[track_index - 1]
            if track_type == "subtitle" and not tracks:
                self.frames = self.initial_frames
            return True
        return False

    def DeleteClips(self, items, rippleDelete=False):
        return True

    def GetSettings(self):
        return {
            "timelineName": self.name,
            "timelineFrameRate": "24",
            "timelineResolutionWidth": "1376",
            "timelineResolutionHeight": "768",
        }


class FakeMediaPool:
    def __init__(self):
        self.import_calls = []
        self.import_media_calls = []
        self.append_calls = []
        self.import_result = "auto"
        self.append_result = True

    def ImportTimelineFromFile(self, file_path, options=None):
        self.import_calls.append((file_path, options))
        if self.import_result != "auto":
            return self.import_result
        name = (options or {}).get("timelineName") or "timeline"
        return FakeTimeline(name)

    def ImportMedia(self, clip_infos):
        self.import_media_calls.append(clip_infos)
        return [FakeMediaPoolItem("EP01.srt")]

    def AppendToTimeline(self, items):
        self.append_calls.append(items)
        if not self.append_result:
            return []
        return [FakeTimelineItem("EP01.srt")]

    def GetRootFolder(self):
        return FakeFolder([FakeMediaPoolItem("intro"), FakeMediaPoolItem("r1")])


class FakeProject:
    def __init__(self, name: str, media_pool: FakeMediaPool | None = None):
        self.name = name
        self.media_pool = media_pool or FakeMediaPool()
        self.timelines = []
        self.current_timeline = None
        self.saved = 0
        self.save_result = True

    def GetMediaPool(self):
        return self.media_pool

    def GetName(self):
        return self.name

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, index):
        return self.timelines[index - 1]

    def SetCurrentTimeline(self, timeline):
        self.current_timeline = timeline
        return True

    def Save(self):
        self.saved += 1
        return self.save_result


class FakeProjectManager:
    def __init__(self, projects=None):
        self.projects = dict(projects or {})
        self.created = []
        self.created_projects = []
        self.loaded = []
        self.deleted = []
        self.closed = []
        self.closed_projects = []
        self.save_calls = 0
        self.save_result = True
        self.exported = None

    def GetProjectListInCurrentFolder(self):
        return list(self.projects)

    def LoadProject(self, name):
        self.loaded.append(name)
        return self.projects.get(name)

    def CreateProject(self, name):
        if name in self.projects:
            return None
        project = FakeProject(name)
        self.projects[name] = project
        self.created.append(name)
        self.created_projects.append(project)
        return project

    def SaveProject(self):
        self.save_calls += 1
        return self.save_result

    def ExportProject(self, project_name, file_path, withStillsAndLUTs=True):
        Path(file_path).write_text("drp-bytes", encoding="utf8")
        self.exported = (project_name, file_path, withStillsAndLUTs)
        return True

    def CloseProject(self, project):
        self.closed.append(project.name)
        self.closed_projects.append(project)
        return True

    def DeleteProject(self, name):
        self.deleted.append(name)
        self.projects.pop(name, None)
        return True

    def GetCurrentProject(self):
        return next(iter(self.projects.values()), None)


class FakeResolve:
    def __init__(self, project_manager=None):
        self.project_manager = project_manager

    def GetVersionString(self):
        return "21.2.0.0005"

    def GetProjectManager(self):
        return self.project_manager


def _write_export(tmp_path: Path, name: str = "EP01.fcpxml", content: str = "<fcpxml/>") -> Path:
    target = tmp_path / name
    target.write_text(content, encoding="utf8")
    return target


def test_bridge_imports_export_and_returns_receipt(tmp_path):
    export = _write_export(tmp_path)
    pm = FakeProjectManager()
    resolve = FakeResolve(pm)
    export_project = tmp_path / "EP01.drp"
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="tela_proj",
        timeline_name="EP01_cut_v1",
        expected_frames=294,
        export_project_path=export_project,
        resolve=resolve,
        install_dir=tmp_path / "fake-resolve",
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is True
    assert receipt["status"] == "pushed"
    assert receipt["schema"] == bridge.SCHEMA
    assert receipt["verification"]["checks"] == {
        "expected_frames_provided": True,
        "frame_count_matches": True,
        "project_saved": True,
        "subtitle_import_ok": True,
        "subtitles_content_imported": True,
    }
    assert receipt["subtitles_imported"] is False
    assert receipt["error"] is None
    assert receipt["resolve"]["version"] == "21.2.0.0005"
    assert receipt["export"]["sha256"] == bridge.sha256_file(export)
    assert receipt["project"]["name"] == "tela_proj"
    assert receipt["project"]["created"] is True
    assert receipt["project"]["saved"] is True
    assert receipt["project"]["exported"] is True
    assert export_project.is_file()
    assert receipt["timeline"]["name"] == "EP01_cut_v1"
    assert receipt["timeline"]["reported_frames"] == 294
    assert receipt["timeline"]["track_counts"] == {"video": 1, "audio": 1, "subtitle": 0}
    assert receipt["verification"]["duration"]["matches"] is True
    assert receipt["media_pool"]["clip_count"] == 2
    project = pm.projects["tela_proj"]
    import_path, options = project.media_pool.import_calls[0]
    assert import_path == str(export)
    assert options == {"timelineName": "EP01_cut_v1", "importSourceClips": True}
    assert project.current_timeline is not None
    assert pm.save_calls == 1


def test_bridge_reuses_project_and_renames_conflicting_timeline(tmp_path):
    export = _write_export(tmp_path, "EP01.edl", "TITLE: EP01\n")
    existing = FakeProject("existing_proj")
    existing.timelines = [FakeTimeline("EP01_cut_v1")]
    pm = FakeProjectManager({"existing_proj": existing})
    receipt = bridge.run_bridge(
        export_path=export,
        fmt="edl",
        project_name="existing_proj",
        timeline_name="EP01_cut_v1",
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["created"] is False
    assert receipt["timeline"]["name"] == "EP01_cut_v1_2"
    assert any("already existed" in item for item in receipt["warnings"])
    assert pm.loaded == ["existing_proj"]


def test_bridge_optional_subtitle_track_and_srt_import(tmp_path):
    export = _write_export(tmp_path)
    subtitle = tmp_path / "EP01.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf8")
    project = FakeProject("proj")
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        subtitle_path=subtitle,
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is True
    assert receipt["subtitles_imported"] is True
    assert receipt["verification"]["checks"]["subtitles_content_imported"] is True
    subtitles = receipt["subtitles"]
    assert subtitles["requested"] is True
    assert subtitles["srt_imported"] is True
    assert subtitles["method"] == "media_pool_append"
    assert subtitles["track_added"] is True
    assert subtitles["track_count_after"] == 1
    pool = project.media_pool
    assert pool.import_media_calls
    assert pool.append_calls
    assert project.current_timeline.added_tracks == [("subtitle", None)]


def test_bridge_empty_subtitle_track_without_srt(tmp_path):
    export = _write_export(tmp_path)
    project = FakeProject("proj")
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        include_subtitle_track=True,
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is True
    assert receipt["subtitles"]["requested"] is True
    assert receipt["subtitles"]["srt_imported"] is False
    assert receipt["subtitles"]["track_added"] is True
    assert receipt["subtitles"]["method"] == "add_track"


def test_bridge_rolls_back_subtitle_import_that_extends_timeline(tmp_path):
    export = _write_export(tmp_path)
    subtitle = tmp_path / "EP01.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:05,000\nHello\n", encoding="utf8")
    project = FakeProject("proj")
    timeline = FakeTimeline("tl", frames=294)

    original_append = project.media_pool.AppendToTimeline

    def extend_then_append(items):
        timeline.tracks["subtitle"].append([FakeTimelineItem("cue")])
        timeline.frames = 558
        return original_append(items)

    project.media_pool.AppendToTimeline = extend_then_append
    project.media_pool.ImportTimelineFromFile = lambda path, options=None: timeline
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        subtitle_path=subtitle,
        include_subtitle_track=True,
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["status"] == "pushed_unverified"
    assert receipt["subtitles_imported"] is False
    assert receipt["verification"]["checks"]["subtitles_content_imported"] is False
    subtitles = receipt["subtitles"]
    assert subtitles["timeline_extended"] is True
    assert subtitles["rolled_back"] is True
    assert subtitles["srt_imported"] is False
    assert subtitles["method"] == "rollback"
    assert subtitles["timeline_end_after_rollback"] == 294
    assert subtitles["track_added"] is True
    assert receipt["timeline"]["reported_frames"] == 294
    assert receipt["verification"]["duration"]["matches"] is True
    assert any("extended the timeline" in item for item in receipt["warnings"])


def test_bridge_verification_fails_on_frame_mismatch_or_save_failure(tmp_path):
    export = _write_export(tmp_path)
    mismatch_project = FakeProject("proj")
    mismatch_project.media_pool.ImportTimelineFromFile = lambda path, options=None: FakeTimeline(
        "tl", frames=300
    )
    mismatch = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": mismatch_project})),
    )
    assert mismatch["ok"] is True
    assert mismatch["verified"] is False
    assert mismatch["status"] == "pushed_unverified"
    assert mismatch["verification"]["checks"]["frame_count_matches"] is False
    assert any("frame count differs" in item for item in mismatch["warnings"])

    save_pm = FakeProjectManager()
    save_pm.save_result = False
    save_project = save_pm.CreateProject("proj")
    save_project.save_result = False
    save_export = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        expected_frames=294,
        resolve=FakeResolve(save_pm),
    )
    assert save_export["ok"] is True
    assert save_export["verified"] is False
    assert save_export["status"] == "pushed_unverified"
    assert save_export["verification"]["checks"]["project_saved"] is False
    assert any("SaveProject" in item for item in save_export["warnings"])


def test_bridge_verification_requires_expected_frames(tmp_path):
    export = _write_export(tmp_path)
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        resolve=FakeResolve(FakeProjectManager()),
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["status"] == "pushed_unverified"
    assert receipt["verification"]["checks"]["expected_frames_provided"] is False
    assert any("expected_frames not provided" in item for item in receipt["warnings"])


def test_bridge_verification_fails_on_srt_rollback_failure(tmp_path):
    export = _write_export(tmp_path)
    subtitle = tmp_path / "EP01.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:05,000\nHello\n", encoding="utf8")
    project = FakeProject("proj")
    timeline = FakeTimeline("tl", frames=294)
    timeline.delete_track_result = False
    original_append = project.media_pool.AppendToTimeline

    def extend_then_append(items):
        timeline.tracks["subtitle"].append([FakeTimelineItem("cue")])
        timeline.frames = 558
        return original_append(items)

    project.media_pool.AppendToTimeline = extend_then_append
    project.media_pool.ImportTimelineFromFile = lambda path, options=None: timeline
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        subtitle_path=subtitle,
        expected_frames=294,
        resolve=FakeResolve(FakeProjectManager({"proj": project})),
    )
    assert receipt["ok"] is True
    assert receipt["verified"] is False
    assert receipt["status"] == "pushed_unverified"
    assert receipt["subtitles"]["rolled_back"] is False
    assert receipt["subtitles"]["timeline_end_restored"] is False
    assert receipt["verification"]["checks"]["subtitle_import_ok"] is False
    assert receipt["verification"]["checks"]["subtitles_content_imported"] is False
    assert any("rollback failed" in item for item in receipt["warnings"])


def test_bridge_existing_project_delete_is_skipped(tmp_path):
    export = _write_export(tmp_path)
    existing = FakeProject("客户正片_终版")
    pm = FakeProjectManager({"客户正片_终版": existing})
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="客户正片_终版",
        timeline_name="tl",
        expected_frames=294,
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["created"] is False
    assert receipt["project"]["deleted"] is False
    assert "already existed" in receipt["project"]["delete_skipped_reason"]
    assert pm.deleted == []
    assert pm.closed == []
    assert "客户正片_终版" in pm.projects


def test_bridge_rejects_invalid_names(tmp_path):
    export = _write_export(tmp_path)
    bad_project = bridge.run_bridge(
        export_path=export,
        project_name="-bad name",
        timeline_name="tl",
        resolve=FakeResolve(FakeProjectManager()),
    )
    assert bad_project["ok"] is False
    assert bad_project["error"]["code"] == "invalid_project_name"
    bad_timeline = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="bad|name",
        resolve=FakeResolve(FakeProjectManager()),
    )
    assert bad_timeline["ok"] is False
    assert bad_timeline["error"]["code"] == "invalid_timeline_name"


def test_launch_resolve_uses_clean_environment(tmp_path):
    install = tmp_path / "resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    captured = {}

    class FakeProc:
        pid = 1234

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProc()

    env = {
        "SYSTEMROOT": r"C:\Windows",
        "PATH": r"C:\Windows\System32",
        "TMP": str(tmp_path),
        "PYTHONPATH": "C:/ProgramData/.../Modules",
        "PYTHONUTF8": "1",
        "RESOLVE_SCRIPT_LIB": "fusionscript.dll",
    }
    proc = bridge.launch_resolve_nogui(install, env, popen=fake_popen)
    assert proc.pid == 1234
    assert captured["argv"][0] == str(install / "Resolve.exe")
    assert captured["argv"][1:] == ["-nogui"]
    assert captured["kwargs"]["cwd"] == str(install)
    launch_env = captured["kwargs"]["env"]
    assert launch_env["SYSTEMROOT"] == r"C:\Windows"
    assert launch_env["PATH"] == r"C:\Windows\System32"
    assert "PYTHONPATH" not in launch_env
    assert "PYTHONUTF8" not in launch_env
    assert "RESOLVE_SCRIPT_LIB" not in launch_env


def _make_macos_install(tmp_path):
    app = tmp_path / "DaVinci Resolve.app"
    contents = app / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True)
    (macos / "Resolve").write_text("exe", encoding="utf8")
    return app, contents


def test_launch_resolve_macos_gui_uses_open(tmp_path, monkeypatch):
    """macOS GUI launches go through `open` (LaunchServices), not the raw
    bundle binary: a directly spawned binary never mounts the project
    database and writes no logs when the shell is not in the GUI session."""

    app, contents = _make_macos_install(tmp_path)
    captured = {}

    class FakeProc:
        pid = 4321

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(sys, "platform", "darwin")
    proc = bridge.launch_resolve_gui(contents, {"PATH": "/usr/bin"}, popen=fake_popen)
    assert proc.pid == 4321
    assert captured["argv"] == ["open", str(app)]
    assert captured["kwargs"]["cwd"] == str(tmp_path)
    assert "PYTHONPATH" not in captured["kwargs"]["env"]


def test_launch_resolve_macos_nogui_runs_executable_directly(tmp_path, monkeypatch):
    """macOS headless launches exec Resolve directly so --stop-resolve can
    terminate the process tree it started; `open` is only for GUI launches."""

    _, contents = _make_macos_install(tmp_path)
    captured = {}

    class FakeProc:
        pid = 8765

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(sys, "platform", "darwin")
    proc = bridge.launch_resolve_nogui(contents, {"PATH": "/usr/bin"}, popen=fake_popen)
    assert proc.pid == 8765
    assert captured["argv"] == [str(contents / "MacOS" / "Resolve"), "-nogui"]
    assert captured["kwargs"]["cwd"] == str(contents)
    assert "PYTHONPATH" not in captured["kwargs"]["env"]


def test_bridge_delete_project_after_receipt(tmp_path):
    export = _write_export(tmp_path)
    pm = FakeProjectManager()
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="ephemeral",
        timeline_name="tl",
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["deleted"] is True
    assert receipt["project"]["delete_verification"] == "delete_api"
    assert pm.deleted == ["ephemeral"]
    assert pm.closed == ["ephemeral"]
    assert pm.closed_projects == pm.created_projects
    assert pm.closed_projects[0] is pm.created_projects[0]


def test_bridge_delete_trusts_folder_listing_over_false(tmp_path):
    """GUI builds can report false from DeleteProject yet delete anyway."""

    export = _write_export(tmp_path)
    pm = FakeProjectManager()

    class QuietDeleteProjectManager(FakeProjectManager):
        def DeleteProject(self, name):
            self.deleted.append(name)
            self.projects.pop(name, None)
            return False

    pm = QuietDeleteProjectManager()
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="gui_quiet_delete",
        timeline_name="tl",
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["deleted"] is True
    assert receipt["project"]["delete_verification"] == "folder_listing"
    assert not any("DeleteProject" in warning for warning in receipt["warnings"])
    assert "gui_quiet_delete" not in pm.projects


def test_bridge_delete_current_project_warns_gui_semantics(tmp_path):
    """GUI instances refuse to delete the currently open project."""

    export = _write_export(tmp_path)
    pm = FakeProjectManager()

    class RefusesDeleteProjectManager(FakeProjectManager):
        def DeleteProject(self, name):
            self.deleted.append(name)
            return False

    pm = RefusesDeleteProjectManager()
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="gui_open_project",
        timeline_name="tl",
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["deleted"] is False
    assert receipt["project"]["delete_verification"] == "still_listed"
    assert "gui_open_project" in pm.projects
    assert any(
        "DeleteProject('gui_open_project') returned false" in warning
        and "Project Manager" in warning
        for warning in receipt["warnings"]
    )


@pytest.mark.parametrize("listing_behavior", ["raises", "none"])
def test_bridge_delete_listing_unavailable_stays_false(tmp_path, listing_behavior):
    """A failed or missing folder listing must not be read as deletion."""

    export = _write_export(tmp_path)

    class NoListingProjectManager(FakeProjectManager):
        def DeleteProject(self, name):
            self.deleted.append(name)
            return False

        def GetProjectListInCurrentFolder(self):
            if listing_behavior == "raises":
                raise RuntimeError("listing failed")
            return None

    pm = NoListingProjectManager()
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="listing_unavailable",
        timeline_name="tl",
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["deleted"] is False
    assert receipt["project"]["delete_verification"] == "unavailable"
    assert "listing_unavailable" in pm.projects
    assert pm.closed == ["listing_unavailable"]
    assert any(
        "DeleteProject('listing_unavailable') returned false" in warning
        for warning in receipt["warnings"]
    )


def test_bridge_delete_does_not_trust_listing_while_project_is_current(tmp_path):
    """Even a listing without the project cannot confirm deletion while the
    project is still the current project."""

    export = _write_export(tmp_path)

    class StaleListingProjectManager(FakeProjectManager):
        def DeleteProject(self, name):
            self.deleted.append(name)
            return False

        def GetProjectListInCurrentFolder(self):
            if self.deleted:
                return []
            return list(self.projects)

    pm = StaleListingProjectManager()
    receipt = bridge.run_bridge(
        export_path=export,
        project_name="still_current",
        timeline_name="tl",
        delete_project=True,
        resolve=FakeResolve(pm),
    )
    assert receipt["ok"] is True
    assert receipt["project"]["deleted"] is False
    assert receipt["project"]["delete_verification"] == "still_current"
    assert "still_current" in pm.projects
    assert pm.closed == ["still_current"]


def test_project_create_failed_reports_database_state(tmp_path):
    export = _write_export(tmp_path)

    class NoDatabaseProjectManager(FakeProjectManager):
        def __init__(self, database):
            super().__init__()
            self._database = database

        def CreateProject(self, name):
            return None

        def GetCurrentDatabase(self):
            return self._database

    unmounted = bridge.run_bridge(
        export_path=export,
        project_name="no_db",
        timeline_name="tl",
        resolve=FakeResolve(NoDatabaseProjectManager(None)),
    )
    assert unmounted["ok"] is False
    assert unmounted["error"]["code"] == "project_create_failed"
    assert unmounted["error"]["details"]["database_mounted"] is False
    assert "Project Manager" in unmounted["error"]["details"]["hint"]

    mounted = bridge.run_bridge(
        export_path=export,
        project_name="with_db",
        timeline_name="tl",
        resolve=FakeResolve(
            NoDatabaseProjectManager({"DbType": "Disk", "DbName": "Local Database"})
        ),
    )
    assert mounted["ok"] is False
    assert mounted["error"]["details"]["database_mounted"] is True
    assert "External scripting using = Local" in mounted["error"]["details"]["hint"]


def test_find_resolve_executable_macos_bundle_layout(tmp_path):
    contents = tmp_path / "DaVinci Resolve.app" / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True)
    binary = macos / "Resolve"
    binary.write_text("exe", encoding="utf8")
    # macOS install detection points install_dir at "<app>.app/Contents".
    assert bridge.find_resolve_executable(contents) == binary
    # The app-root layout still resolves too.
    app_root = tmp_path / "app-root"
    nested = app_root / "DaVinci Resolve.app" / "Contents" / "MacOS"
    nested.mkdir(parents=True)
    binary2 = nested / "Resolve"
    binary2.write_text("exe", encoding="utf8")
    assert bridge.find_resolve_executable(app_root) == binary2
    assert bridge.find_resolve_executable(tmp_path / "empty") is None


def test_external_scripting_macos_preference_candidates(tmp_path, monkeypatch):
    home = tmp_path / "home"
    prefs = home / "Library" / "Preferences" / "Blackmagic Design" / "DaVinci Resolve"
    prefs.mkdir(parents=True)
    (prefs / "config.dat").write_text(
        "ExternalScripting = local\n", encoding="utf8"
    )
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(sys, "platform", "darwin")
    # ``pathlib.Path()`` dispatches on ``os.name``, so the patch above would make
    # it build a ``PosixPath`` -- which cannot be instantiated on Windows
    # (``UnsupportedOperation``).  Pin the bridge's ``Path`` to the native
    # concrete class (``WindowsPath`` on Windows, ``PosixPath`` elsewhere) so the
    # darwin branch stays reachable on every platform and the candidates stay
    # comparable with the ``prefs`` paths built from ``tmp_path``.
    monkeypatch.setattr(bridge, "Path", type(tmp_path))
    candidates = bridge.external_scripting_config_candidates({"HOME": str(home)})
    assert prefs / "config.dat" in candidates
    detected = bridge.detect_external_scripting({"HOME": str(home)})
    assert detected["detected"] == "local"
    assert detected["source"] == "config_file"
    assert detected["ok"] is True


def test_bridge_failure_receipts_are_structured(tmp_path):
    missing = bridge.run_bridge(
        export_path=tmp_path / "missing.fcpxml",
        project_name="proj",
        timeline_name="tl",
        resolve=FakeResolve(FakeProjectManager()),
    )
    assert missing["ok"] is False
    assert missing["error"]["code"] == "export_missing"

    export = _write_export(tmp_path)
    no_pm = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        resolve=FakeResolve(None),
    )
    assert no_pm["ok"] is False
    assert no_pm["error"]["code"] == "resolve_not_running"

    pm = FakeProjectManager()
    project = FakeProject("proj")
    project.media_pool.import_result = None
    pm.projects["proj"] = project
    import_failed = bridge.run_bridge(
        export_path=export,
        project_name="proj",
        timeline_name="tl",
        resolve=FakeResolve(pm),
    )
    assert import_failed["ok"] is False
    assert import_failed["error"]["code"] == "import_failed"


def test_wait_for_resolve_times_out_with_clear_error():
    class NoResolveModule:
        @staticmethod
        def scriptapp(name):
            return None

    ticks = {"now": 0.0}

    def clock():
        return ticks["now"]

    def sleep(seconds):
        ticks["now"] += seconds

    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.wait_for_resolve(
            api_module=NoResolveModule,
            timeout=0.05,
            poll_interval=0.02,
            clock=clock,
            sleep=sleep,
        )
    assert excinfo.value.code == "resolve_not_running"
    assert excinfo.value.exit_code == 2
    assert "hint" in excinfo.value.details


def test_probe_and_cli_receipt_file(tmp_path):
    probe = bridge.run_probe(resolve=FakeResolve(FakeProjectManager()))
    assert probe["ok"] is True
    assert probe["status"] == "probe_ok"
    assert probe["resolve"]["version"] == "21.2.0.0005"

    receipt_file = tmp_path / "receipt.json"
    exit_code = bridge.main(
        [
            "--export",
            str(tmp_path / "missing.fcpxml"),
            "--project",
            "proj",
            "--timeline",
            "tl",
            "--receipt",
            str(receipt_file),
        ]
    )
    assert exit_code == 1
    stored = json.loads(receipt_file.read_text(encoding="utf8"))
    assert stored["ok"] is False
    assert stored["error"]["code"] == "export_missing"


# ---------------------------------------------------------------------------
# Delivery API integration (fake runner, real receipt artifact/event)
# ---------------------------------------------------------------------------


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def _bridge_cut(dclient):
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
    )
    return cut, m1


class _FakeBridgeRunner:
    def __init__(self, receipt_factory=None, *, returncode=0, stdout="", stderr="", timed_out=False):
        self.receipt_factory = receipt_factory
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.receipt_factory is not None:
            receipt_idx = list(argv).index("--receipt") + 1
            receipt_path = Path(argv[receipt_idx])
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(
                json.dumps(self.receipt_factory(receipt_path), ensure_ascii=False),
                encoding="utf8",
            )
        return ProcessResult(
            args=tuple(argv),
            returncode=self.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
            duration=0.25,
            timed_out=self.timed_out,
        )


def _success_receipt(receipt_path: Path, *, verified: bool = True):
    return {
        "schema": "tela.resolve_bridge.receipt.v1",
        "ok": True,
        "verified": verified,
        "subtitles_imported": False,
        "status": "pushed" if verified else "pushed_unverified",
        "generated_at": "2026-12-22T00:00:00Z",
        "duration_sec": 1.2,
        "resolve": {
            "version": "21.2.0.0005",
            "launch_nogui": True,
            "install_dir": r"A:\app\Blackmagic Design\DaVinci Resolve",
        },
        "export": {"path": "/secret/host/EP01.fcpxml", "format": "fcpxml"},
        "project": {
            "name": "tela_proj",
            "created": True,
            "saved": True,
            "deleted": False,
            "export_path": "/secret/host/EP01.drp",
        },
        "timeline": {
            "name": "EP01_tl",
            "reported_frames": 294,
            "frame_span": 293,
            "track_counts": {"video": 1, "audio": 1, "subtitle": 0},
        },
        "subtitles": {
            "requested": False,
            "track_added": False,
            "srt_imported": False,
            "path": "/secret/host/EP01.srt",
        },
        "verification": {
            "expected_frames": 294,
            "duration": {"matches": True},
            "verified": verified,
            "checks": {"frame_count_matches": verified},
        },
        "warnings": [],
        "error": None,
    }


def test_resolve_export_reports_available_needs_resolve_without_resolve(
    dclient, monkeypatch
):
    monkeypatch.setattr(bridge_api, "detect_resolve_install", lambda settings=None: None)
    monkeypatch.setattr(
        bridge_api, "resolve_bridge_script_path", lambda settings=None: BRIDGE_PATH
    )
    for name in (
        "TELA_RESOLVE_INSTALL_DIR",
        "TELA_RESOLVE_BRIDGE_CMD",
        "RESOLVE_SCRIPT_API",
        "RESOLVE_SCRIPT_LIB",
        "TELA_RESOLVE_PYTHON",
    ):
        monkeypatch.delenv(name, raising=False)
    _bridge_cut(dclient)
    body = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    bridge = body["resolve_bridge"]
    assert bridge["status"] == "available_needs_resolve"
    assert bridge["installed"] is False
    assert bridge["verified"] is False
    assert bridge["last_receipt"] is None
    assert "TELA_RESOLVE_INSTALL_DIR" in bridge["note"]
    assert "script_path" not in bridge
    assert "install_dir" not in bridge


def test_resolve_bridge_status_available_with_configured_install(dclient, tmp_path, monkeypatch):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    monkeypatch.delenv("TELA_RESOLVE_BRIDGE_CMD", raising=False)
    _bridge_cut(dclient)
    body = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    bridge = body["resolve_bridge"]
    assert bridge["status"] == "available"
    assert bridge["installed"] is True
    assert "install_dir" not in bridge
    detailed = bridge_api.resolve_bridge_status(
        dclient.app.state.settings, detailed=True
    )
    assert detailed["install_dir"] == str(install)


def test_resolve_bridge_endpoint_records_receipt_artifact_and_event(dclient, tmp_path, monkeypatch):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    runner = _FakeBridgeRunner(_success_receipt)
    dclient.app.state.resolve_bridge_runner = runner
    cut, _m1 = _bridge_cut(dclient)

    response = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={
            "format": "fcpxml",
            "project_name": "tela_proj",
            "timeline_name": "EP01_tl",
            "launch_nogui": True,
            "stop_resolve": True,
            "delete_project": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["episode_id"] == EP
    assert body["cut_id"] == cut["id"]
    assert body["format"] == "fcpxml"
    bridge = body["resolve_bridge"]
    assert bridge["status"] == "available"
    assert bridge["ok"] is True
    assert bridge["verified"] is True
    assert bridge["project"]["name"] == "tela_proj"
    assert bridge["timeline"]["name"] == "EP01_tl"
    assert bridge["receipt_artifact_id"]
    assert bridge["receipt_url"].startswith(f"{BASE}/episodes/{EP}/artifacts/")
    assert "receipt_path" not in bridge
    assert body["receipt"]["ok"] is True
    assert body["receipt"]["verified"] is True
    assert "path" not in body["receipt"]["export"]
    assert "install_dir" not in body["receipt"]["resolve"]
    assert body["events"] == [
        {"type": "resolve_bridge.completed", "cursor": body["events"][0]["cursor"]}
    ]
    assert body["webhook"]["status"] == "not_configured"
    assert "/secret/host" not in response.text
    assert str(dclient.tmp_path) not in response.text
    assert str(install) not in response.text
    argv, kwargs = runner.calls[0]
    assert "--launch-nogui" in argv
    assert "--stop-resolve" in argv
    assert "--delete-project" in argv
    assert "--project" in argv and "tela_proj" in argv
    assert kwargs["inherit_env"] is False
    assert kwargs["base_env"]["TELA_RESOLVE_INSTALL_DIR"] == str(install)
    assert kwargs["base_env"].get("PATH")

    # Receipt artifact is downloadable and carries the receipt in metadata.
    artifact = dclient.get(f"{BASE}/episodes/{EP}/artifacts/{bridge['receipt_artifact_id']}")
    assert artifact.status_code == 200
    artifact_body = artifact.json()
    assert artifact_body["kind"] == "resolve_bridge_receipt"
    assert artifact_body["metadata"]["ok"] is True
    assert artifact_body["metadata"]["verified"] is True
    assert artifact_body["metadata"]["receipt"]["timeline"]["name"] == "EP01_tl"
    content = dclient.get(bridge["receipt_url"])
    assert content.status_code == 200
    assert json.loads(content.text)["project"]["name"] == "tela_proj"

    # Subsequent resolve-export reports the stored receipt as verified.
    export = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    last = export["resolve_bridge"]["last_receipt"]
    assert export["resolve_bridge"]["verified"] is True
    assert last["artifact_id"] == bridge["receipt_artifact_id"]
    assert last["timeline_name"] == "EP01_tl"
    assert last["verified"] is True
    assert "receipt" not in last
    assert "path" not in last

    # Event is visible on the SSE stream and in the event table.
    sse = dclient.get(f"{BASE}/events", params={"since": 0})
    assert sse.status_code == 200 and "resolve_bridge.completed" in sse.text


@pytest.mark.parametrize(
    ("code", "returncode", "timed_out", "expected_status", "expected_code"),
    [
        ("resolve_not_running", 2, False, 503, "resolve_bridge_unavailable"),
        ("resolve_script_api_missing", 2, False, 503, "resolve_bridge_unavailable"),
        ("import_failed", 1, False, 502, "resolve_bridge_failed"),
        ("resolve_bridge_timeout", None, True, 504, "resolve_bridge_timeout"),
    ],
)
def test_resolve_bridge_endpoint_maps_failures_clearly(
    dclient,
    monkeypatch,
    code,
    returncode,
    timed_out,
    expected_status,
    expected_code,
):
    _bridge_cut(dclient)
    failure = {
        "schema": "tela.resolve_bridge.receipt.v1",
        "ok": False,
        "status": "failed",
        "error": {"code": code, "message": f"failure: {code}", "details": {"hint": "x"}},
    }
    runner = _FakeBridgeRunner(
        None,
        returncode=returncode,
        stdout=json.dumps(failure),
        stderr="stack trace tail",
        timed_out=timed_out,
    )
    dclient.app.state.resolve_bridge_runner = runner
    response = dclient.post(f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"})
    assert response.status_code == expected_status, response.text
    body = response.json()
    assert body["code"] == expected_code
    assert body["details"]["bridge_error"] == code
    assert "failure" in body["details"]["message"]
    assert body["details"]["timed_out"] is timed_out
    assert "receipt" not in body["details"]
    assert "stdout_tail" not in body["details"]
    assert "stderr_tail" not in body["details"]
    assert str(dclient.tmp_path) not in response.text


def test_deliver_response_includes_resolve_bridge_status_and_receipt(dclient, tmp_path, monkeypatch):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    dclient.app.state.resolve_bridge_runner = _FakeBridgeRunner(_success_receipt)
    m1 = make_file(dclient, "audio/m1.wav", "music-bytes")
    seed_render(dclient, "r1", path=make_file(dclient, "clips/r1.mp4"))
    cut = create_approved_cut(
        dclient,
        ("r1",),
        tracks=[{"type": "music", "asset_id": "m1", "version": 1, "path": m1}],
    )
    seed_audio_asset(dclient, "m1", license_status="verified", path=m1)
    add_review(dclient, cut["id"], cut["version"], verdict="pass", reviewer="alice")
    push = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "project_name": "tela_proj", "timeline_name": "EP01_tl"},
    )
    assert push.status_code == 200, push.text
    receipt_artifact_id = push.json()["resolve_bridge"]["receipt_artifact_id"]

    delivered = dclient.post(f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]})
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    assert body["resolve_bridge"]["status"] == "available"
    assert body["resolve_bridge"]["verified"] is True
    assert body["resolve_bridge"]["last_receipt"]["artifact_id"] == receipt_artifact_id
    assert body["resolve_bridge"]["last_receipt"]["timeline_name"] == "EP01_tl"
    assert body["webhook"]["status"] == "not_configured"

    # Re-exporting different fcpxml content must invalidate the old receipt on deliver.
    new_clip = make_file(dclient, "clips/r1-deliver-new.mp4")
    with dclient.app.state.db.write() as db:
        db.execute("UPDATE render SET path=? WHERE id=?", (new_clip, "r1"))
    forced = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export",
        params={"format": "fcpxml", "force": "true"},
    )
    assert forced.status_code == 200, forced.text
    replay_deliver = dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={"cut_id": cut["id"]}
    )
    assert replay_deliver.status_code == 200, replay_deliver.text
    replay_bridge = replay_deliver.json()["resolve_bridge"]
    assert replay_bridge["verified"] is False
    assert replay_bridge["last_receipt"] is None

def test_resolve_bridge_idempotency_replay_and_webhook_skip(
    dclient, tmp_path, monkeypatch
):
    import httpx

    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "resolve_bridge.completed")
    monkeypatch.setenv("TELA_WEBHOOK_SECRET", "bridge-secret")
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    dclient.app.state.webhook_transport = httpx.MockTransport(handler)
    runner = _FakeBridgeRunner(_success_receipt)
    dclient.app.state.resolve_bridge_runner = runner
    _bridge_cut(dclient)

    payload = {"format": "fcpxml", "project_name": "tela_proj", "timeline_name": "EP01_tl"}
    first = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json=payload,
        headers={"Idempotency-Key": "rb-1"},
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["webhook"]["status"] == "delivered"
    assert len(runner.calls) == 1
    assert len(sent) == 1
    artifacts = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts", params={"kind": "resolve_bridge_receipt"}
    ).json()
    assert artifacts["count"] == 1

    replay = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json=payload,
        headers={"Idempotency-Key": "rb-1"},
    )
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert replay_body["idempotent_replay"] is True
    assert replay_body["webhook"]["status"] == "skipped_replay"
    assert replay_body["resolve_bridge"]["receipt_artifact_id"] == (
        first_body["resolve_bridge"]["receipt_artifact_id"]
    )
    assert len(runner.calls) == 1
    assert len(sent) == 1
    artifacts = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts", params={"kind": "resolve_bridge_receipt"}
    ).json()
    assert artifacts["count"] == 1
    with dclient.app.state.db.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM event WHERE type='resolve_bridge.completed'"
        ).fetchone()[0] == 1

    conflict = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={**payload, "force": True},
        headers={"Idempotency-Key": "rb-1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"
    assert len(runner.calls) == 1


def test_bridge_file_lock_blocks_second_acquire(tmp_path):
    import os

    settings = bridge_api.Settings(data_root=tmp_path)
    handle = bridge_api.try_acquire_bridge_lock(settings)
    assert handle is not None
    try:
        assert bridge_api.try_acquire_bridge_lock(settings) is None
        lock_path = tmp_path / "temp" / "resolve-bridge" / "bridge.lock"
        assert lock_path.is_file()
        if os.name != "nt":
            import fcntl

            fd = os.open(lock_path, os.O_RDWR)
            try:
                # process thread lock is held; release only thread lock is not
                # exposed, so verify the file lock via a second raw fd.
                with pytest.raises(OSError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
    finally:
        handle.release()
    handle2 = bridge_api.try_acquire_bridge_lock(settings)
    assert handle2 is not None
    handle2.release()


def test_resolve_bridge_busy_returns_409(dclient, tmp_path, monkeypatch):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    dclient.app.state.resolve_bridge_runner = _FakeBridgeRunner(_success_receipt)
    _bridge_cut(dclient)
    lock = bridge_api.bridge_lock_for(dclient.app.state.settings)
    assert lock.acquire(blocking=False)
    try:
        busy = dclient.post(
            f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"}
        )
    finally:
        lock.release()
    assert busy.status_code == 409
    assert busy.json()["code"] == "resolve_bridge_busy"
    ok = dclient.post(f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"})
    assert ok.status_code == 200, ok.text


def test_resolve_bridge_degraded_receipt_not_verified(dclient, tmp_path, monkeypatch):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    dclient.app.state.resolve_bridge_runner = _FakeBridgeRunner(
        lambda receipt_path: _success_receipt(receipt_path, verified=False)
    )
    _bridge_cut(dclient)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["resolve_bridge"]["ok"] is True
    assert body["resolve_bridge"]["verified"] is False
    assert body["receipt"]["status"] == "pushed_unverified"
    artifact = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{body['resolve_bridge']['receipt_artifact_id']}"
    ).json()
    assert artifact["metadata"]["ok"] is True
    assert artifact["metadata"]["verified"] is False
    export = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    assert export["resolve_bridge"]["verified"] is False
    assert export["resolve_bridge"]["last_receipt"]["status"] == "pushed_unverified"


def test_resolve_bridge_srt_path_must_be_inside_episode_output(
    dclient, tmp_path, monkeypatch
):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    runner = _FakeBridgeRunner(_success_receipt)
    dclient.app.state.resolve_bridge_runner = runner
    _bridge_cut(dclient)
    outside = tmp_path / "outside.srt"
    outside.write_text("1\n00:00:00,000 --> 00:00:02,000\nHi\n", encoding="utf8")
    rejected = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "srt_path": str(outside)},
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "invalid_path"
    assert runner.calls == []

    from app.delivery.storage import output_root

    episode_out = output_root(tmp_path, "s1", EP)
    inside = episode_out / "EP01.srt"
    inside.write_text("1\n00:00:00,000 --> 00:00:02,000\nHi\n", encoding="utf8")
    accepted = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "srt_path": str(inside)},
    )
    assert accepted.status_code == 200, accepted.text
    argv, _kwargs = runner.calls[0]
    assert "--subtitle" in argv
    assert argv[argv.index("--subtitle") + 1] == str(inside.resolve())


def test_resolve_bridge_force_reexport_invalidates_old_receipt(
    dclient, tmp_path, monkeypatch
):
    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    dclient.app.state.resolve_bridge_runner = _FakeBridgeRunner(_success_receipt)
    _bridge_cut(dclient)
    pushed = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"}
    )
    assert pushed.status_code == 200, pushed.text
    before = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export", params={"format": "fcpxml"}
    ).json()
    assert before["resolve_bridge"]["verified"] is True
    # Change the clip media path so the forced re-export has different bytes/sha256.
    new_clip = make_file(dclient, "clips/r1-new.mp4")
    with dclient.app.state.db.write() as db:
        db.execute("UPDATE render SET path=? WHERE id=?", (new_clip, "r1"))
    forced = dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export",
        params={"format": "fcpxml", "force": "true"},
    ).json()
    assert forced["resolve_bridge"]["verified"] is False
    assert forced["resolve_bridge"]["last_receipt"] is None


def test_resolve_bridge_invalid_name_rejected(dclient):
    _bridge_cut(dclient)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge",
        json={"format": "fcpxml", "project_name": "-bad name"},
    )
    assert response.status_code == 422

def test_resolve_bridge_webhook_failure_persists_outbox_and_resends(
    dclient, tmp_path, monkeypatch
):
    import httpx

    install = tmp_path / "fake-resolve"
    install.mkdir()
    (install / "Resolve.exe").write_text("exe", encoding="utf8")
    (install / "fusionscript.dll").write_text("dll", encoding="utf8")
    monkeypatch.setenv("TELA_RESOLVE_INSTALL_DIR", str(install))
    monkeypatch.setenv("TELA_WEBHOOK_URL", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("TELA_WEBHOOK_EVENTS", "resolve_bridge.completed")
    monkeypatch.setenv("TELA_WEBHOOK_RETRIES", "0")
    outcomes = {"status": 503}

    def handler(request):
        return httpx.Response(outcomes["status"])

    dclient.app.state.webhook_transport = httpx.MockTransport(handler)
    dclient.app.state.resolve_bridge_runner = _FakeBridgeRunner(_success_receipt)
    _bridge_cut(dclient)
    response = dclient.post(
        f"{BASE}/episodes/{EP}/resolve-bridge", json={"format": "fcpxml"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["webhook"]["status"] == "failed"
    outbox_id = body["webhook"]["outbox_id"]
    listed = dclient.get(
        f"{BASE}/webhooks/outbox",
        params={"status": "failed", "episode_id": EP},
    ).json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == outbox_id
    outcomes["status"] = 200
    resent = dclient.post(f"{BASE}/webhooks/outbox/{outbox_id}/resend")
    assert resent.status_code == 200, resent.text
    assert resent.json()["webhook"]["status"] == "delivered"
