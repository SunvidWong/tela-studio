import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app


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
