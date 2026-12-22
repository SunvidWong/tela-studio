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


def test_artifact_delete_active_jobs_block_even_admin_force(env):
    from app.production.migrations import apply as apply_production

    with env.app.state.db.write() as db:
        apply_production(db)
    artifact_file = _file(env, "projects/s1/EP01/deliver/master.mp4", "master")
    _insert_artifact(env, "art_master", kind="assembled_video", path=artifact_file)
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO production_job(
                   id,episode_id,series_id,script_version,status,current_stage,
                   priority,until,review,dry_run,requested_by,request_json,
                   result_json,error,created_at,started_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "prod_running",
                "EP01",
                "s1",
                1,
                "queued",
                "assemble",
                0,
                None,
                None,
                0,
                "producer",
                "{}",
                None,
                None,
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
            ),
        )
        db.execute(
            """INSERT INTO production_stage(
                   production_id,name,position,status,details_json,updated_at)
               VALUES(?,?,?,?,?,?)""",
            (
                "prod_running",
                "assemble",
                4,
                "pending",
                json.dumps({"artifact_id": "art_master"}),
                "2026-01-01T00:00:00",
            ),
        )
    blocked = env.client.delete(
        BASE + "/artifacts/art_master", headers=h(env, "producer")
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "artifact_in_use"
    assert blocked.json()["details"]["reason"] == "active_job"
    assert {
        item["type"] for item in blocked.json()["details"]["active_jobs"]
    } >= {"production_job", "production_stage"}
    # force (admin) cannot bypass an in-flight production job.
    forced_blocked = env.client.delete(
        BASE + "/artifacts/art_master?force=true", headers=h(env, "admin")
    )
    assert forced_blocked.status_code == 409
    assert forced_blocked.json()["details"]["reason"] == "active_job"
    assert artifact_file.is_file()
    # Terminal production job / stage release the guard.
    with env.app.state.db.write() as db:
        db.execute(
            "UPDATE production_job SET status='awaiting_human_review' WHERE id='prod_running'"
        )
        db.execute(
            "UPDATE production_stage SET status='succeeded' WHERE production_id='prod_running'"
        )
        db.execute(
            "INSERT INTO production_job(id,episode_id,series_id,script_version,status,"
            "priority,dry_run,request_json,created_at,updated_at) "
            "VALUES('prod_done','EP01','s1',1,'failed',0,0,'{}',"
            "'2026-01-01T00:00:00','2026-01-01T00:00:00')"
        )
        db.execute(
            "INSERT INTO production_stage(production_id,name,position,status,details_json,updated_at) "
            "VALUES('prod_done','assemble',4,'running',?, '2026-01-01T00:00:00')",
            (json.dumps({"artifact_id": "art_master"}),),
        )
    stage_blocked = env.client.delete(
        BASE + "/artifacts/art_master?force=true", headers=h(env, "admin")
    )
    assert stage_blocked.status_code == 409
    assert stage_blocked.json()["details"]["reason"] == "active_job"
    with env.app.state.db.write() as db:
        db.execute(
            "UPDATE production_stage SET status='failed' WHERE production_id='prod_done'"
        )
        # Core delivery/export job targeting the artifact also blocks.
        db.execute(
            "INSERT INTO job(id,series_id,type,target,priority,status) VALUES(?,?,?,?,?,?)",
            ("job_export", "s1", "export", "art_master", 0, "running"),
        )
    job_blocked = env.client.delete(
        BASE + "/artifacts/art_master?force=true", headers=h(env, "admin")
    )
    assert job_blocked.status_code == 409
    assert job_blocked.json()["details"]["reason"] == "active_job"
    assert any(
        item["type"] == "job" for item in job_blocked.json()["details"]["active_jobs"]
    )
    with env.app.state.db.write() as db:
        db.execute("UPDATE job SET status='succeeded' WHERE id='job_export'")
    ok = env.client.delete(
        BASE + "/artifacts/art_master?force=true", headers=h(env, "admin")
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["forced"] is True
    assert ok.json()["file_deleted"] is True
    assert not artifact_file.exists()


def test_delete_relative_absolute_shared_paths_and_nested_episode_mismatch(env):
    shared_artifact = _file(env, "projects/s1/EP01/shared-rel.bin", "shared-art")
    _insert_artifact(env, "art_abs", kind="text", path=str(shared_artifact))
    _insert_artifact(env, "art_rel", kind="text", path="projects/s1/EP01/shared-rel.bin")
    first = env.client.delete(
        BASE + "/artifacts/art_abs", headers=h(env, "producer")
    )
    assert first.status_code == 200, first.text
    assert first.json()["file_deleted"] is False
    assert first.json()["file_deleted_reason"] == "shared_with_active_artifact"
    assert shared_artifact.is_file()
    second = env.client.delete(
        BASE + "/artifacts/art_rel", headers=h(env, "producer")
    )
    assert second.status_code == 200
    assert second.json()["file_deleted"] is True
    assert not shared_artifact.exists()

    shared_render = _file(env, "projects/s1/EP01/clips/shared-rel.mp4", "shared-render")
    _insert_render(env, "r_abs", output_path=str(shared_render), core=False)
    _insert_render(
        env,
        "r_rel",
        output_path="projects/s1/EP01/clips/shared-rel.mp4",
        core=False,
    )
    r_first = env.client.delete(BASE + "/renders/r_abs", headers=h(env, "producer"))
    assert r_first.status_code == 200, r_first.text
    assert r_first.json()["file_deleted"] is False
    assert any(
        item["reason"] == "shared_with_other_render_or_artifact"
        for item in r_first.json()["files_deleted"]
    )
    assert shared_render.is_file()
    r_second = env.client.delete(BASE + "/renders/r_rel", headers=h(env, "producer"))
    assert r_second.status_code == 200
    assert r_second.json()["file_deleted"] is True
    assert not shared_render.exists()

    # Nested delete must verify artifact belongs to the episode in the URL.
    with env.app.state.db.write() as db:
        db.execute("INSERT INTO episode(id,series_id) VALUES('EP02','s1')")
    other_file = _file(env, "projects/s1/EP01/other.srt", "other")
    _insert_artifact(env, "art_ep01", kind="srt", path=other_file, episode_id="EP01")
    mismatch = env.client.delete(
        BASE + "/episodes/EP02/artifacts/art_ep01", headers=h(env, "producer")
    )
    assert mismatch.status_code == 404
    assert other_file.is_file()


def test_delete_symlink_escape_keeps_outside_file_and_rollback_keeps_file(env):
    outside = env.tmp_path / "outside-secret.txt"
    outside.write_text("outside-secret", encoding="utf8")
    link = env.root / "link-outside.bin"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink not supported")
    _insert_artifact(env, "art_link", kind="text", path=link)
    resp = env.client.delete(BASE + "/artifacts/art_link", headers=h(env, "producer"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["file_deleted"] is False
    assert resp.json()["file_deleted_reason"] == "outside_data_root"
    assert outside.is_file() and outside.read_text(encoding="utf8") == "outside-secret"
    assert link.is_symlink()
    _insert_render(env, "r_link", output_path=link, core=False)
    r_resp = env.client.delete(BASE + "/renders/r_link", headers=h(env, "producer"))
    assert r_resp.status_code == 200
    assert r_resp.json()["file_deleted"] is False
    assert any(
        item["reason"] == "outside_data_root"
        for item in r_resp.json()["files_deleted"]
    )
    assert outside.is_file()

    # If the soft-delete transaction fails, files are not unlinked (unlink runs
    # only after the DB commit).
    rolled = _file(env, "projects/s1/EP01/rollback.txt", "rollback")
    _insert_artifact(env, "art_rollback", kind="text", path=rolled)
    with env.app.state.db.write() as db:
        db.execute(
            """CREATE TRIGGER block_artifact_delete BEFORE UPDATE ON delivery_artifact
               WHEN NEW.id = 'art_rollback'
               BEGIN SELECT RAISE(ABORT, 'blocked'); END"""
        )
    try:
        with pytest.raises(Exception):
            env.client.delete(
                BASE + "/artifacts/art_rollback", headers=h(env, "producer")
            )
    finally:
        with env.app.state.db.write() as db:
            db.execute("DROP TRIGGER IF EXISTS block_artifact_delete")
    assert rolled.is_file()
    with env.app.state.db.connect() as db:
        row = db.execute(
            "SELECT deleted_at FROM delivery_artifact WHERE id='art_rollback'"
        ).fetchone()
        assert row["deleted_at"] is None


def test_orphan_series_none_is_forbidden_for_series_scoped_token(env):
    from app.core.auth import provision

    with env.app.state.db.write() as db:
        provision(
            db,
            "s1_producer",
            ["produce", "read"],
            lambda token: env.tokens.__setitem__("s1_producer", token),
            series=["s1"],
            rate_limit=100_000,
            daily_write_limit=100_000,
        )
    orphan_file = _file(env, "projects/orphan/out.bin", "orphan")
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO delivery_artifact(
                   id,episode_id,series_id,kind,version,path,sha256,size_bytes,
                   metadata_json,created_by)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                "art_orphan",
                "EP_MISSING",
                None,
                "text",
                1,
                str(orphan_file),
                "0" * 64,
                len("orphan"),
                "{}",
                "producer",
            ),
        )
    denied = env.client.delete(
        BASE + "/artifacts/art_orphan", headers=h(env, "s1_producer")
    )
    assert denied.status_code == 403
    assert (
        denied.json()["details"]["reason"]
        == "series_scoped_token_cannot_access_unscoped_resource"
    )
    assert orphan_file.is_file()
    _insert_render(env, "r_orphan", output_path=orphan_file, core=False)
    with env.app.state.db.write() as db:
        db.execute(
            "UPDATE gen_render SET series_id=NULL, shot_id=NULL WHERE id='r_orphan'"
        )
    denied_render = env.client.delete(
        BASE + "/renders/r_orphan", headers=h(env, "s1_producer")
    )
    assert denied_render.status_code == 403
    assert (
        denied_render.json()["details"]["reason"]
        == "series_scoped_token_cannot_access_unscoped_resource"
    )
    assert orphan_file.is_file()


def test_retake_base_excludes_deleted_render(env):
    from app.core.errors import Error
    from app.generation.schemas import RetakeRequest

    live_file = _file(env, "projects/s1/EP01/clips/live.mp4", "live")
    dead_file = _file(env, "projects/s1/EP01/clips/dead.mp4", "dead")
    _insert_render(env, "r_live", output_path=live_file, core=False)
    _insert_render(env, "r_dead", output_path=dead_file, core=False)
    deleted = env.client.delete(BASE + "/renders/r_dead", headers=h(env, "producer"))
    assert deleted.status_code == 200, deleted.text
    service = env.app.state.generation.service
    with env.app.state.db.connect() as db:
        base = service._retake_base(db, "SH01", RetakeRequest())
        assert base["id"] == "r_live"
        with pytest.raises(Error) as exc_info:
            service._retake_base(
                db, "SH01", RetakeRequest(base_render_id="r_dead")
            )
        assert exc_info.value.status == 404


def test_render_delete_production_job_guard_and_cascade_alias(env):
    from app.production.migrations import apply as apply_production

    with env.app.state.db.write() as db:
        apply_production(db)
    output = _file(env, "projects/s1/EP01/clips/prod-used.mp4", "prod-used")
    _insert_render(env, "r_prod", output_path=output, core=False)
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO production_job(
                   id,episode_id,series_id,script_version,status,current_stage,
                   priority,dry_run,request_json,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "prod_render",
                "EP01",
                "s1",
                1,
                "running",
                "renders",
                0,
                0,
                "{}",
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
            ),
        )
    blocked = env.client.delete(
        BASE + "/renders/r_prod?force=true", headers=h(env, "admin")
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["details"]["reason"] == "active_job"
    assert output.is_file()
    with env.app.state.db.write() as db:
        db.execute("UPDATE production_job SET status='failed' WHERE id='prod_render'")
    alias = env.client.delete(
        BASE + "/renders/r_prod?cascade=true", headers=h(env, "admin")
    )
    assert alias.status_code == 200, alias.text
    assert alias.json()["forced"] is True
    assert alias.json()["override_alias"] == "cascade_is_alias_of_force"
    assert not output.exists()


def test_admin_force_unblock_cancels_stuck_production_and_gen_jobs(env):
    from app.production.migrations import apply as apply_production

    with env.app.state.db.write() as db:
        apply_production(db)
    artifact_file = _file(env, "projects/s1/EP01/deliver/stuck.mp4", "stuck")
    _insert_artifact(env, "art_stuck", kind="assembled_video", path=artifact_file)
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO production_job(
                   id,episode_id,series_id,script_version,status,current_stage,
                   priority,dry_run,request_json,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "prod_stuck",
                "EP01",
                "s1",
                1,
                "queued",
                "assemble",
                0,
                0,
                "{}",
                "2026-01-01T00:00:00",
                "2026-01-01T00:00:00",
            ),
        )
        db.execute(
            """INSERT INTO production_stage(
                   production_id,name,position,status,details_json,updated_at)
               VALUES(?,?,?,?,?,?)""",
            (
                "prod_stuck",
                "assemble",
                4,
                "pending",
                json.dumps({"artifact_id": "art_stuck"}),
                "2026-01-01T00:00:00",
            ),
        )
    # Admin force alone still refuses active jobs.
    blocked = env.client.delete(
        BASE + "/artifacts/art_stuck?force=true", headers=h(env, "admin")
    )
    assert blocked.status_code == 409
    assert blocked.json()["details"]["reason"] == "active_job"
    # Non-admin cannot use the unblock path.
    denied = env.client.delete(
        BASE
        + "/artifacts/art_stuck?force=true&force_unblock=true&unblock_reason=stuck",
        headers=h(env, "producer"),
    )
    assert denied.status_code == 403
    # force_unblock requires both force=true and a reason.
    missing_force = env.client.delete(
        BASE
        + "/artifacts/art_stuck?force_unblock=true&unblock_reason=stuck",
        headers=h(env, "admin"),
    )
    assert missing_force.status_code == 422
    assert (
        missing_force.json()["details"]["reason"]
        == "force_required_with_force_unblock"
    )
    missing_reason = env.client.delete(
        BASE + "/artifacts/art_stuck?force=true&force_unblock=true",
        headers=h(env, "admin"),
    )
    assert missing_reason.status_code == 422
    assert missing_reason.json()["details"]["reason"] == "unblock_reason_required"
    assert artifact_file.is_file()

    unblocked = env.client.delete(
        BASE
        + "/artifacts/art_stuck?force=true&force_unblock=true"
        + "&unblock_reason=stuck+production+job",
        headers=h(env, "admin"),
    )
    assert unblocked.status_code == 200, unblocked.text
    body = unblocked.json()
    assert body["forced"] is True
    assert body["file_deleted"] is True
    assert body["unblock_reason"] == "stuck production job"
    types = {(item["type"], item["id"]) for item in body["unblocked_jobs"]}
    assert ("production_job", "prod_stuck") in types
    assert ("production_stage", "prod_stuck:assemble") in types
    assert body["unblock_warning"]
    assert not artifact_file.exists()
    with env.app.state.db.connect() as db:
        job_row = db.execute(
            "SELECT status, error FROM production_job WHERE id='prod_stuck'"
        ).fetchone()
        assert job_row["status"] == "cancelled"
        assert "stuck production job" in job_row["error"]
        stage_row = db.execute(
            "SELECT status FROM production_stage "
            "WHERE production_id='prod_stuck' AND name='assemble'"
        ).fetchone()
        assert stage_row["status"] == "cancelled"
        event_row = db.execute(
            "SELECT payload_json FROM event WHERE type='delivery.artifact.deleted' "
            "AND target='art_stuck'"
        ).fetchone()
        payload = json.loads(event_row["payload_json"])
        assert payload["unblock_reason"] == "stuck production job"
        assert any(
            item["type"] == "production_job"
            for item in payload["unblocked_jobs"]
        )

    # Render blocked by real CoreJobStore jobs (parked + running): admin force
    # alone still refuses, force_unblock cancels both, leaves readable Job
    # documents/versions and unlinks the file.
    from app.generation.store import CoreJobStore
    from app.jobs.models import Job, JobState

    render_file = _file(env, "projects/s1/EP01/clips/stuck-render.mp4", "stuck-render")
    _insert_render(env, "r_stuck", output_path=render_file, core=False)
    store = CoreJobStore(env.app.state.db)
    parked = store.insert(
        Job(
            id="job_parked",
            kind="render",
            payload={
                "render_id": "r_stuck",
                "shot_id": "SH01",
                "series_id": "s1",
                "type": "video",
                "target": "r_stuck",
            },
            state=JobState.PARKED,
        )
    )
    running = store.insert(
        Job(
            id="job_running",
            kind="render",
            payload={
                "render_id": "r_stuck",
                "shot_id": "SH01",
                "series_id": "s1",
                "type": "video",
                "target": "r_stuck",
            },
            state=JobState.RUNNING,
            lease_token="lease-running",
            lease_expires_at=9999999999.0,
        )
    )
    assert parked.version == 1 and running.version == 1
    render_blocked = env.client.delete(
        BASE + "/renders/r_stuck?force=true", headers=h(env, "admin")
    )
    assert render_blocked.status_code == 409
    assert render_blocked.json()["details"]["reason"] == "active_job"
    render_unblocked = env.client.delete(
        BASE
        + "/renders/r_stuck?force=true&force_unblock=true"
        + "&unblock_reason=parked+gen+job",
        headers=h(env, "admin"),
    )
    assert render_unblocked.status_code == 200, render_unblocked.text
    render_body = render_unblocked.json()
    assert render_body["file_deleted"] is True
    assert render_body["unblock_reason"] == "parked gen job"
    unblocked_types = {
        (item["type"], item["id"]) for item in render_body["unblocked_jobs"]
    }
    assert ("gen_job", "job_parked") in unblocked_types
    assert ("job", "job_parked") in unblocked_types
    assert ("gen_job", "job_running") in unblocked_types
    assert ("job", "job_running") in unblocked_types
    assert not render_file.exists()
    # CoreJobStore round-trip must keep working (P0-1: no unknown fields in
    # Job documents) and data_json.version must match the column (P1-1).
    loaded_parked = store.get("job_parked")
    loaded_running = store.get("job_running")
    assert loaded_parked.state is JobState.CANCELLED
    assert loaded_parked.cancel_requested is True
    assert loaded_parked.version == 2
    assert loaded_running.state is JobState.CANCELLED
    assert loaded_running.cancel_requested is True
    assert loaded_running.version == 2
    assert {job.id for job in store.list()} == {"job_parked", "job_running"}
    assert isinstance(loaded_parked.finished_at, float)
    assert "parked gen job" in (loaded_parked.last_error or "")
    assert "parked gen job" in (loaded_running.last_error or "")
    from app.jobs.models import VersionConflict

    with pytest.raises(VersionConflict):
        store.compare_and_set(loaded_parked, expected_version=1)
    with env.app.state.db.connect() as db:
        gen_job = db.execute(
            "SELECT state, version, data_json FROM gen_job WHERE id='job_parked'"
        ).fetchone()
        assert gen_job["state"] == "cancelled"
        assert gen_job["version"] == 2
        gen_doc = json.loads(gen_job["data_json"])
        assert "updated_at" not in gen_doc
        assert gen_doc["version"] == gen_job["version"] == 2
        assert gen_doc["state"] == "cancelled"
        assert gen_doc["cancel_requested"] is True
        assert isinstance(gen_doc["finished_at"], float)
        assert "parked gen job" in gen_doc["last_error"]
        core_job = db.execute(
            "SELECT status, error FROM job WHERE id='job_parked'"
        ).fetchone()
        assert core_job["status"] == "cancelled"
        assert "parked gen job" in core_job["error"]
        core_running = db.execute(
            "SELECT status FROM job WHERE id='job_running'"
        ).fetchone()
        assert core_running["status"] == "cancelled"
        event_row = db.execute(
            "SELECT payload_json FROM event WHERE type='job.failed' AND target='job_running'"
        ).fetchone()
        event_payload = json.loads(event_row["payload_json"])
        assert event_payload["cancelled"] is True


def test_purge_rechecks_shared_paths_after_soft_delete_commit(env, monkeypatch):
    from app.delivery import deletion as delivery_deletion
    from app.generation import deletion as generation_deletion

    artifact_file = _file(env, "projects/s1/EP01/race.bin", "race-artifact")
    _insert_artifact(env, "art_race", kind="text", path=artifact_file)
    original_artifact_purge = delivery_deletion._execute_purge

    def race_artifact_purge(plan, root, database):
        with database.write() as db:
            db.execute(
                """INSERT INTO delivery_artifact(
                       id,episode_id,series_id,kind,version,path,sha256,
                       size_bytes,metadata_json,created_by)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    "art_race_new",
                    "EP01",
                    "s1",
                    "text",
                    1,
                    str(artifact_file),
                    "0" * 64,
                    len("race-artifact"),
                    "{}",
                    "producer",
                ),
            )
        original_artifact_purge(plan, root, database)

    monkeypatch.setattr(delivery_deletion, "_execute_purge", race_artifact_purge)
    response = env.client.delete(
        BASE + "/artifacts/art_race", headers=h(env, "producer")
    )
    assert response.status_code == 200, response.text
    assert response.json()["file_deleted"] is False
    assert response.json()["file_deleted_reason"] == "shared_at_purge"
    assert artifact_file.is_file()
    monkeypatch.setattr(
        delivery_deletion, "_execute_purge", original_artifact_purge
    )

    render_file = _file(env, "projects/s1/EP01/race.mp4", "race-render")
    _insert_render(env, "r_race", output_path=render_file, core=False)
    original_render_purge = generation_deletion._execute_purge

    def race_render_purge(plan, database, root):
        with database.write() as db:
            db.execute(
                """INSERT INTO gen_render(
                       id,shot_id,series_id,type,version,status,output_path,
                       sidecar_path,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    "r_race_new",
                    "SH01",
                    "s1",
                    "video",
                    1,
                    "succeeded",
                    str(render_file),
                    None,
                    "2026-01-01T00:00:00",
                    "2026-01-01T00:00:00",
                ),
            )
        original_render_purge(plan, database, root)

    monkeypatch.setattr(generation_deletion, "_execute_purge", race_render_purge)
    render_response = env.client.delete(
        BASE + "/renders/r_race", headers=h(env, "producer")
    )
    assert render_response.status_code == 200, render_response.text
    render_body = render_response.json()
    assert render_body["file_deleted"] is False
    assert any(
        item["reason"] == "shared_at_purge"
        for item in render_body["files_deleted"]
    )
    assert render_file.is_file()
