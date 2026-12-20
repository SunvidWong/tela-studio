import os
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app


def _anchor_entries(directory: Path) -> set[str]:
    try:
        return {entry.name for entry in directory.iterdir()}
    except OSError:
        return set()


@pytest.fixture(autouse=True)
def _cleanup_windows_alias_anchors(tmp_path):
    """Remove ``.tela-path-aliases`` anchors created by a test on Windows.

    The real Windows test host has its TEMP under a non-ASCII data root
    (``<tela-root>\\temp``), so pytest ``tmp_path`` alias roots get an
    ASCII junction anchor on the drive root. Tests must not leave those
    behind when ``TEMP`` changes or the temp dir disappears.
    """
    if sys.platform != "win32":
        yield
        return
    drive = os.path.splitdrive(str(tmp_path))[0]
    if not drive or drive.upper() == "C:":
        yield
        return
    anchor_parent = Path(drive + "\\.tela-path-aliases")
    existed = anchor_parent.exists()
    before = _anchor_entries(anchor_parent)
    yield
    for name in sorted(_anchor_entries(anchor_parent) - before):
        path = anchor_parent / name
        try:
            info = os.lstat(path)
            if not (
                os.path.islink(path)
                or getattr(os.path, "isjunction", lambda _p: False)(path)
                or (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            ):
                continue
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                os.rmdir(path)
            else:
                os.unlink(path)
        except OSError:
            pass
    if not existed:
        try:
            anchor_parent.rmdir()
        except OSError:
            pass


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(data_root=tmp_path))) as client:
        with client.app.state.db.write() as db:
            for table, fields, vals in [
                ("series", "id", "'a'"),
                ("episode", "id,series_id", "'e','a'"),
                ("shot", "id,episode_id", "'s','e'"),
                ("prompt_task", "id,shot_id,type", "'p','s','video'"),
                ("job", "id,series_id", "'j','a'"),
            ]:
                db.execute(f"INSERT INTO {table}({fields}) VALUES({vals})")
            provision(
                db,
                "writer",
                ["produce", "read"],
                lambda t: client.headers.update({"Authorization": "Bearer " + t}),
                ["a"],
            )
        yield client
