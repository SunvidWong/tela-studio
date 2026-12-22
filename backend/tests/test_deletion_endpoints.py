"""DELETE /artifacts/{id} and DELETE /renders/{id}: guards, permissions, disk release."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.delivery.migrations import ensure_schema as ensure_delivery_schema
from app.main import create_app
from app.training.migrations import ensure_schema as ensure_training_schema

BASE = "/api/v1"


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "tela"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50002)) as client:
        app.state.generation.init()
        ensure_delivery_schema(app.state.db)
        ensure_training_schema(app.state.db)
        with app.state.db.write() as db:
            db.execute("INSERT INTO series(id,name) VALUES('s1','Ollie')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('EP01','s1')")
            db.execute("INSERT INTO shot(id,episode_id) VALUES('SH01','EP01')")
            for name, scopes in {
                "reader": ["read"],
                "reviewer": ["review", "read"],
                "producer": ["produce", "read"],
                "admin": ["admin", "read"],
            }.items():
                provision(
                    db,
                    name,
                    scopes,
                    lambda token, name=name: tokens.__setitem__(name, token),
                    rate_limit=100_000,
                    daily_write_limit=100_000,
                )
        yield SimpleNamespace(
            client=client,
            app=app,
            root=root,
            tokens=tokens,
            tmp_path=tmp_path,
        )


def h(env, role: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + env.tokens[role]}


def _file(env, relative: str, content: str = "payload") -> Path:
    target = env.root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf8")
    return target


def _insert_artifact(
    env,
    artifact_id: str,
    *,
    kind: str = "srt",
    path: Path | str | None = None,
    metadata: dict | None = None,
    episode_id: str = "EP01",
):
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO delivery_artifact(
                   id,episode_id,series_id,cut_id,cut_version,kind,version,path,
                   sha256,size_bytes,metadata_json,created_by)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                artifact_id,
                episode_id,
                "s1",
                "cut1",
                1,
                kind,
                1,
                str(path) if path else None,
                "0" * 64,
                Path(path).stat().st_size if path and Path(path).is_file() else 0,
                json.dumps(metadata or {}),
                "producer",
            ),
        )


def _insert_render(
    env,
    render_id: str,
    *,
    output_path: Path | str | None = None,
    sidecar_path: Path | str | None = None,
    status: str = "succeeded",
    core: bool = True,
):
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO gen_render(
                   id,shot_id,series_id,type,version,status,output_path,
                   sidecar_path,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                render_id,
                "SH01",
                "s1",
                "video",
                1,
                status,
                str(output_path) if output_path else None,
                str(sidecar_path) if sidecar_path else None,
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
            ),
        )
        if core:
            db.execute(
                "INSERT INTO render(id,shot_id,version,path,status) VALUES(?,?,?,?,?)",
                (
                    render_id,
                    "SH01",
                    1,
                    str(output_path) if output_path else None,
                    status,
                ),
            )


def _insert_cut(env, cut_id: str, render_ids, *, status: str = "draft"):
    with env.app.state.db.write() as db:
        db.execute(
            "INSERT INTO episode_cut(id,episode_id,render_ids_json,tracks_json,version,status) "
            "VALUES(?,?,?,?,?,?)",
            (cut_id, "EP01", json.dumps(list(render_ids)), "[]", 1, status),
        )


def test_artifact_delete_unused_soft_deletes_and_reclaims_disk(env):
    file = _file(env, "projects/s1/EP01/resolve/out.fcpxml", "<fcpxml/>")
    _insert_artifact(env, "art_unused", kind="fcpxml", path=file)
    response = env.client.delete(
        BASE + "/artifacts/art_unused", headers=h(env, "producer")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is True
    assert body["already_deleted"] is False
    assert body["soft_deleted"] is True
    assert body["file_deleted"] is True
    assert body["reclaimed_bytes"] == len("<fcpxml/>")
    assert not file.exists()
    with env.app.state.db.connect() as db:
        row = db.execute(
            "SELECT * FROM delivery_artifact WHERE id=?", ("art_unused",)
        ).fetchone()
        assert row is not None  # soft delete keeps audit metadata
        assert row["deleted_at"] is not None
        assert row["deleted_by"] == "producer"
    # Hidden from metadata/detail/list/assets endpoints.
    assert (
        env.client.get(
            BASE + "/episodes/EP01/artifacts/art_unused", headers=h(env, "reader")
        ).status_code
        == 404
    )
    assert (
        env.client.get(BASE + "/episodes/EP01/artifacts", headers=h(env, "reader")).json()[
            "count"
        ]
        == 0
    )
    assets = env.client.get(BASE + "/assets", headers=h(env, "admin")).json()
    assert all(item["id"] != "art_unused" for item in assets)
    # Idempotent second delete.
    again = env.client.delete(
        BASE + "/artifacts/art_unused", headers=h(env, "producer")
    )
    assert again.status_code == 200
    assert again.json()["already_deleted"] is True
    assert again.json()["reclaimed_bytes"] == 0
    # Unknown artifact -> 404; insufficient scope -> 403.
    assert (
        env.client.delete(
            BASE + "/artifacts/art_missing", headers=h(env, "producer")
        ).status_code
        == 404
    )
    for role in ("reader", "reviewer"):
        file2 = _file(env, f"projects/s1/EP01/subs/{role}.srt", "1")
        aid = f"art_{role}"
        _insert_artifact(env, aid, kind="srt", path=file2)
        denied = env.client.delete(BASE + f"/artifacts/{aid}", headers=h(env, role))
        assert denied.status_code == 403, denied.text
        assert file2.is_file()
    # Nested episode-scoped alias also works.
    file3 = _file(env, "projects/s1/EP01/subs/nested.srt", "nested")
    _insert_artifact(env, "art_nested", kind="srt", path=file3)
    nested = env.client.delete(
        BASE + "/episodes/EP01/artifacts/art_nested", headers=h(env, "producer")
    )
    assert nested.status_code == 200, nested.text
    assert not file3.exists()


def test_artifact_used_by_delivery_receipt_requires_admin_force(env):
    file = _file(env, "projects/s1/EP01/deliver/manifest.json", "{}")
    _insert_artifact(env, "art_manifest", kind="delivery_manifest", path=file)
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO delivery_receipt(
                   id,episode_id,cut_id,cut_version,version,manifest_path,
                   audit_report_path,response_json,created_by)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                "dlv_1",
                "EP01",
                "cut1",
                1,
                1,
                str(file),
                None,
                json.dumps({"deliverables": {"manifest": {"artifact_id": "art_manifest"}}}),
                "producer",
            ),
        )
    blocked = env.client.delete(
        BASE + "/artifacts/art_manifest", headers=h(env, "producer")
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "artifact_in_use"
    assert any(
        ref["type"] == "delivery_receipt" and ref["id"] == "dlv_1"
        for ref in blocked.json()["details"]["references"]
    )
    assert file.is_file()
    # Non-admin cannot force.
    denied_force = env.client.delete(
        BASE + "/artifacts/art_manifest?force=true", headers=h(env, "producer")
    )
    assert denied_force.status_code == 403
    assert denied_force.json()["details"]["reason"] == "force_requires_admin"
    assert file.is_file()
    # Admin force deletes the artifact/file but does not rewrite the immutable receipt.
    forced = env.client.delete(
        BASE + "/artifacts/art_manifest?force=true", headers=h(env, "admin")
    )
    assert forced.status_code == 200, forced.text
    body = forced.json()
    assert body["forced"] is True
    assert body["file_deleted"] is True
    assert body["references_at_force"][0]["type"] == "delivery_receipt"
    assert body["warning"]
    assert not file.exists()
    with env.app.state.db.connect() as db:
        receipt = db.execute(
            "SELECT response_json FROM delivery_receipt WHERE id='dlv_1'"
        ).fetchone()
        assert "art_manifest" in receipt["response_json"]


def test_artifact_dependency_cascade_and_shared_path_guard(env):
    export_file = _file(env, "projects/s1/EP01/resolve/export.fcpxml", "<fcpxml/>")
    relink_file = _file(env, "projects/s1/EP01/resolve/export.relink.json", "{}")
    _insert_artifact(env, "art_export", kind="fcpxml", path=export_file)
    _insert_artifact(
        env,
        "art_relink",
        kind="resolve_relink",
        path=relink_file,
        metadata={"export_artifact_id": "art_export"},
    )
    blocked = env.client.delete(
        BASE + "/artifacts/art_export", headers=h(env, "producer")
    )
    assert blocked.status_code == 409
    refs = blocked.json()["details"]["references"]
    assert any(ref["type"] == "artifact" and ref["id"] == "art_relink" for ref in refs)
    assert export_file.is_file()
    assert relink_file.is_file()
    cascaded = env.client.delete(
        BASE + "/artifacts/art_export?cascade=true", headers=h(env, "producer")
    )
    assert cascaded.status_code == 200, cascaded.text
    body = cascaded.json()
    assert body["file_deleted"] is True
    assert [item["id"] for item in body["cascaded"]] == ["art_relink"]
    assert body["reclaimed_bytes"] == len("<fcpxml/>") + len("{}")
    assert not export_file.exists()
    assert not relink_file.exists()
    with env.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT id, deleted_at FROM delivery_artifact WHERE id IN ('art_export','art_relink')"
        ).fetchall()
        assert all(row["deleted_at"] is not None for row in rows)
    # Shared path: deleting the first artifact must not unlink the file.
    shared = _file(env, "projects/s1/EP01/shared.bin", "shared-bytes")
    _insert_artifact(env, "art_shared_a", kind="text", path=shared)
    _insert_artifact(env, "art_shared_b", kind="text", path=shared)
    first = env.client.delete(
        BASE + "/artifacts/art_shared_a", headers=h(env, "producer")
    )
    assert first.status_code == 200, first.text
    assert first.json()["file_deleted"] is False
    assert first.json()["file_deleted_reason"] == "shared_with_active_artifact"
    assert shared.is_file()
    second = env.client.delete(
        BASE + "/artifacts/art_shared_b", headers=h(env, "producer")
    )
    assert second.status_code == 200
    assert second.json()["file_deleted"] is True
    assert not shared.exists()
    # Paths outside data_root are never unlinked.
    outside = env.tmp_path / "outside-artifact.txt"
    outside.write_text("outside", encoding="utf8")
    _insert_artifact(env, "art_outside", kind="text", path=outside)
    resp = env.client.delete(
        BASE + "/artifacts/art_outside", headers=h(env, "producer")
    )
    assert resp.status_code == 200
    assert resp.json()["file_deleted"] is False
    assert resp.json()["file_deleted_reason"] == "outside_data_root"
    assert outside.is_file()


def test_render_delete_soft_deletes_both_tables_and_reclaims_files(env):
    output = _file(env, "projects/s1/EP01/clips/r1.mp4", "video-bytes")
    sidecar = _file(env, "renders/r1.sidecar.json", "{}")
    ref_blob = _file(env, "renders/refs/shared-ref.bin", "ref-bytes")
    _insert_render(env, "r_delete", output_path=output, sidecar_path=sidecar)
    response = env.client.delete(
        BASE + "/renders/r_delete", headers=h(env, "producer")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is True
    assert body["already_deleted"] is False
    assert body["soft_deleted"] is True
    assert body["source"] == "gen_render"
    assert body["file_deleted"] is True
    assert body["reclaimed_bytes"] == len("video-bytes") + len("{}")
    assert not output.exists()
    assert not sidecar.exists()
    with env.app.state.db.connect() as db:
        gen = db.execute("SELECT * FROM gen_render WHERE id='r_delete'").fetchone()
        core = db.execute("SELECT * FROM render WHERE id='r_delete'").fetchone()
        assert gen["deleted_at"] is not None
        assert gen["status"] == "deleted"
        assert core["deleted_at"] is not None
        assert core["status"] == "deleted"
        assert core["path"] is None
    assert (
        env.client.get(BASE + "/renders/r_delete", headers=h(env, "reader")).status_code
        == 404
    )
    assert (
        env.client.get(
            BASE + "/shots/SH01/renders", headers=h(env, "reader")
        ).json()
        == []
    )
    assets = env.client.get(BASE + "/assets", headers=h(env, "admin")).json()
    assert all(item["id"] != "r_delete" for item in assets)
    again = env.client.delete(
        BASE + "/renders/r_delete", headers=h(env, "producer")
    )
    assert again.status_code == 200
    assert again.json()["already_deleted"] is True
    # Shared ref-store blobs are never unlinked even if referenced as output.
    _insert_render(env, "r_ref", output_path=ref_blob)
    ref_resp = env.client.delete(BASE + "/renders/r_ref", headers=h(env, "producer"))
    assert ref_resp.status_code == 200, ref_resp.text
    assert ref_resp.json()["file_deleted"] is False
    ref_result = next(
        item for item in ref_resp.json()["files_deleted"] if item["path"] == str(ref_blob)
    )
    assert ref_result["reason"] == "shared_ref_blob"
    assert ref_blob.is_file()
    # Unknown render + insufficient scope.
    assert (
        env.client.delete(BASE + "/renders/r_missing", headers=h(env, "producer")).status_code
        == 404
    )
    _insert_render(env, "r_scope", output_path=_file(env, "renders/r_scope.mp4", "x"))
    for role in ("reader", "reviewer"):
        denied = env.client.delete(
            BASE + "/renders/r_scope", headers=h(env, role)
        )
        assert denied.status_code == 403
    assert env.client.delete(BASE + "/renders/r_scope", headers=h(env, "admin")).status_code == 200


def test_render_delete_core_only_row_and_shared_output_guard(env):
    core_file = _file(env, "projects/s1/EP01/clips/legacy.mp4", "legacy")
    with env.app.state.db.write() as db:
        db.execute(
            "INSERT INTO render(id,shot_id,version,path,status) VALUES(?,?,?,?,?)",
            ("r_legacy", "SH01", 1, str(core_file), "succeeded"),
        )
    resp = env.client.delete(BASE + "/renders/r_legacy", headers=h(env, "producer"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["source"] == "render"
    assert resp.json()["file_deleted"] is True
    assert not core_file.exists()
    with env.app.state.db.connect() as db:
        row = db.execute("SELECT * FROM render WHERE id='r_legacy'").fetchone()
        assert row["deleted_at"] is not None
        assert row["status"] == "deleted"
        assert row["path"] is None
    # Two live renders sharing one output path: first delete keeps the file.
    shared = _file(env, "projects/s1/EP01/clips/shared.mp4", "shared-render")
    _insert_render(env, "r_s1", output_path=shared, core=False)
    _insert_render(env, "r_s2", output_path=shared, core=False)
    first = env.client.delete(BASE + "/renders/r_s1", headers=h(env, "producer"))
    assert first.status_code == 200
    assert first.json()["file_deleted"] is False
    assert any(
        item["reason"] == "shared_with_other_render_or_artifact"
        for item in first.json()["files_deleted"]
    )
    assert shared.is_file()
    second = env.client.delete(BASE + "/renders/r_s2", headers=h(env, "producer"))
    assert second.status_code == 200
    assert second.json()["file_deleted"] is True
    assert not shared.exists()
    # Path outside data_root is never unlinked.
    outside = env.tmp_path / "outside-render.mp4"
    outside.write_text("outside", encoding="utf8")
    _insert_render(env, "r_outside", output_path=outside, core=False)
    out_resp = env.client.delete(
        BASE + "/renders/r_outside", headers=h(env, "producer")
    )
    assert out_resp.status_code == 200
    assert out_resp.json()["file_deleted"] is False
    assert outside.is_file()


def test_render_in_use_by_cut_review_dataset_job_guards(env):
    output = _file(env, "projects/s1/EP01/clips/used.mp4", "used-video")
    _insert_render(env, "r_used", output_path=output)
    _insert_cut(env, "cut_draft", ["r_used"], status="draft")
    _insert_cut(env, "cut_frozen", ["r_used"], status="frozen")
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,reviewer)
               VALUES(?,?,?,?,?,?,?)""",
            ("rv_r", "render", "r_used", 1, "Q2", "pass", "alice"),
        )
        db.execute(
            "INSERT INTO dataset(id,status) VALUES('ds1','frozen')"
        )
        db.execute(
            """INSERT INTO dataset_item(id,dataset_id,source_type,source_id,status)
               VALUES('di1','ds1','render','r_used','accepted')"""
        )
    blocked = env.client.delete(BASE + "/renders/r_used", headers=h(env, "producer"))
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "render_in_use"
    refs = blocked.json()["details"]["references"]
    assert {ref["type"] for ref in refs} >= {"cut", "review", "dataset_item"}
    assert sum(1 for ref in refs if ref["type"] == "cut") == 2
    assert output.is_file()
    # Non-admin force denied.
    denied = env.client.delete(
        BASE + "/renders/r_used?force=true", headers=h(env, "producer")
    )
    assert denied.status_code == 403
    assert denied.json()["details"]["reason"] == "force_requires_admin"
    # Active job always blocks, even admin force.
    with env.app.state.db.write() as db:
        db.execute(
            "INSERT INTO gen_job(id,state,version,data_json) VALUES(?,?,?,?)",
            (
                "job_running",
                "running",
                1,
                json.dumps({"id": "job_running", "payload": {"render_id": "r_used"}}),
            ),
        )
    active = env.client.delete(
        BASE + "/renders/r_used?force=true", headers=h(env, "admin")
    )
    assert active.status_code == 409
    assert active.json()["details"]["reason"] == "active_job"
    with env.app.state.db.write() as db:
        db.execute("UPDATE gen_job SET state='succeeded' WHERE id='job_running'")
    # Admin force now succeeds; references remain intact as warnings.
    forced = env.client.delete(
        BASE + "/renders/r_used?force=true", headers=h(env, "admin")
    )
    assert forced.status_code == 200, forced.text
    body = forced.json()
    assert body["forced"] is True
    assert body["file_deleted"] is True
    assert body["warnings"]
    assert not output.exists()
    with env.app.state.db.connect() as db:
        cut = db.execute(
            "SELECT render_ids_json FROM episode_cut WHERE id='cut_draft'"
        ).fetchone()
        assert json.loads(cut["render_ids_json"]) == ["r_used"]
    # cascade=true behaves as the admin override alias.
    other = _file(env, "projects/s1/EP01/clips/casc.mp4", "casc")
    _insert_render(env, "r_casc", output_path=other)
    _insert_cut(env, "cut_casc", ["r_casc"], status="draft")
    cascade = env.client.delete(
        BASE + "/renders/r_casc?cascade=true", headers=h(env, "admin")
    )
    assert cascade.status_code == 200, cascade.text
    assert cascade.json()["forced"] is True
    assert not other.exists()
