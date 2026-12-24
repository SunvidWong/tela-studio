"""Project health endpoint tests (GET /api/v1/health/project, no GPU/network)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

from app.core.auth import Principal, provision
from app.core.config import Settings
from app.health.service import build_project_health
from app.main import create_app
from app.providers.fake import FakeProvider


class _StubComfy:
    def __init__(self, *, ok=True, base_url="http://127.0.0.1:8188"):
        self.config = type("_Cfg", (), {"base_url": base_url})()
        self.ok = ok

    def system_stats(self, *, timeout=None):
        if not self.ok:
            raise RuntimeError("comfy down")
        return {"system": {"comfyui_version": "0.3.40"}, "devices": [{"name": "RTX"}]}


def _codes(items):
    return [item["code"] for item in items]


def _failed_report():
    return {
        "status": "fail",
        "checks": [
            {
                "id": "loudness_lufs",
                "layer": "L1",
                "status": "fail",
                "hard_fail": True,
                "message": "integrated loudness -43.2 LUFS",
                "actual": {"integrated_lufs": -43.2},
                "expected": {"target_lufs": -16.0},
            }
        ],
    }


def test_project_health_fresh_app_shape_and_static_fallback(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    with TestClient(app) as client:
        holder: dict[str, str] = {}
        with app.state.db.write() as db:
            provision(db, "reader", ["read"], lambda token: holder.update(token=token))
        headers = {"Authorization": "Bearer " + holder["token"]}
        response = client.get("/api/v1/health/project", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["schema"] == "tela.health.project/1"
        assert body["ok"] is True and body["status"] in ("warning", "ready")
        assert set(body) >= {
            "schema",
            "checked_at",
            "status",
            "ok",
            "ready",
            "blocking",
            "warnings",
            "next_steps",
            "summary",
            "scope",
            "counts",
            "last_failure",
            "config_diagnosis",
            "services",
        }
        assert "engine_available" in _codes(body["ready"])
        assert body["blocking"] == []
        warning_codes = _codes(body["warnings"])
        assert "mock_engine_only" in warning_codes
        assert "no_model_provider" in warning_codes
        assert "no_model_routes" in warning_codes
        assert "comfyui_unreachable" in warning_codes
        assert "schema_not_migrated" in warning_codes
        assert all(
            {"code", "area", "message"} <= set(item) for item in body["warnings"]
        )
        assert any(step["priority"] == "warning" for step in body["next_steps"])

        # probe_services=false skips the ComfyUI network probe.
        skipped = client.get(
            "/api/v1/health/project?probe_services=false", headers=headers
        )
        assert skipped.status_code == 200
        skipped_body = skipped.json()
        assert skipped_body["services"]["comfyui"]["status"] == "skipped"
        assert "comfyui_unreachable" not in _codes(skipped_body["warnings"])

        # auth/scope checks
        assert client.get("/api/v1/health/project").status_code == 401
        producer = client.get("/api/v1/health/project", headers=headers)
        assert producer.status_code == 200


def test_project_health_services_assets_episode_queue_and_diagnosis(env):
    env.app.state.image_comfy_client = _StubComfy(ok=True)
    # Initialize module schemas through their own endpoints (health never migrates).
    assert env.get("reader", "/series").status_code == 200
    assert env.get("reader", "/library/characters").status_code == 200
    assert env.get("reader", "/reviews/queue").status_code == 200
    assert env.get("reader", "/providers").status_code == 200
    env.runtime.providers.register(FakeProvider("strata", ["strata-chat"], local=True))

    # seed library cards (one missing reference image) + pending review + draft cut
    with env.app.state.db.write() as db:
        db.execute(
            """INSERT INTO library_character(id,name,reference_images_json,status,series_id)
               VALUES('ch_ollie','Ollie','[]','active','a')"""
        )
        db.execute(
            """INSERT INTO library_scene(id,name,reference_images_json,status,series_id)
               VALUES('sc_garden','Garden','[{"path":"ref.png"}]','active','a')"""
        )
        db.execute(
            """INSERT INTO episode_cut(id,episode_id,status,approved_by,render_ids_json,tracks_json,version)
               VALUES('cut_1','e','draft',NULL,'[]','[]',1)"""
        )
        db.execute(
            """INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,status,series_id,created_at)
               VALUES('rv_1','render','r_missing',1,'Q2',NULL,'pending','a','2026-12-24T00:00:00Z')"""
        )

    # submit a shot render, then flip it to failed with a QA report sidecar so
    # config_diagnosis runs through the existing /jobs/{id}/diagnosis logic.
    submitted = env.post(
        "writer",
        "/shots/s/render",
        key="health-fail-1",
        json={"type": "video", "prompt": "integrated_multimodal_description: [Shot 1] test overall_soundscape: room non_diegetic_music: N/A", "engine": "mock"},
    )
    assert submitted.status_code == 202, submitted.text
    body = submitted.json()
    render_id = body["render_id"]
    job_id = body["job_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    sidecar_path.write_text(
        json.dumps(
            {
                "schema": "tela.render.sidecar/1",
                "render_id": render_id,
                "job_id": job_id,
                "status": "failed",
                "engine": {"id": "tela", "type": "tela"},
                "audio_mode": "generate",
                "audio_present": True,
                "sampling": {"size": "1376x768"},
                "qa_report": _failed_report(),
            }
        ),
        encoding="utf8",
    )
    with env.app.state.db.write() as db:
        db.execute(
            "UPDATE job SET status='failed', error='render failed' WHERE id=?", (job_id,)
        )
        db.execute(
            "UPDATE gen_render SET status='failed', error='render failed', sidecar_path=? WHERE id=?",
            (str(sidecar_path), render_id),
        )

    response = env.get("reader", "/health/project", params={"series_id": "a"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["scope"]["series"] == ["a"] and report["scope"]["episodes"] == ["e"]
    assert report["ok"] is True and report["status"] == "warning"

    ready_codes = _codes(report["ready"])
    assert "strata_reachable" in ready_codes
    assert "model_provider_available" in ready_codes
    assert "comfyui_reachable" in ready_codes
    assert "scenes_have_images" in ready_codes

    warning_codes = _codes(report["warnings"])
    assert "character_missing_image" in warning_codes
    assert "episode_script_missing" in warning_codes
    assert "shots_missing_first_frame" in warning_codes
    assert "shots_missing_video" in warning_codes
    assert "cuts_not_approved" in warning_codes
    assert "reviews_pending" in warning_codes
    assert "job_failed" in warning_codes
    assert "config_diagnosis_suspicion" in warning_codes
    assert report["last_failure"]["kind"] == "job"
    assert report["last_failure"]["id"] == job_id
    assert report["last_failure"]["error"] == "render failed"
    assert any(item["code"] == "audio_near_silent" for item in report["config_diagnosis"])
    assert report["counts"]["jobs"]["failed"] == 1
    assert report["counts"]["reviews"]["pending"] == 1
    assert report["counts"]["cuts"]["not_approved"] == 1
    # next steps have blocking/warning priorities and reference suggestions
    assert any(step["priority"] == "warning" for step in report["next_steps"])
    assert all({"code", "priority", "message"} <= set(step) for step in report["next_steps"])


def test_project_health_blocking_route_and_no_engine(admin_env):
    env = admin_env
    env.app.state.image_comfy_client = _StubComfy(ok=False)
    created = env.post(
        "admin",
        "/model-routes/script.generate",
        json={
            "targets": [{"provider": "missing-provider", "model": "m"}],
            "local_only": True,
            "expected_version": 0,
        },
    )
    assert created.status_code == 200, created.text

    response = env.get("admin_reader", "/health/project", params={"probe_services": "false"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False and body["status"] == "blocked"
    codes = _codes(body["blocking"])
    assert "model_route_target_unavailable" in codes
    assert any(step["priority"] == "blocking" for step in body["next_steps"])

    # Disabling the only enabled engine is blocking too.
    env.runtime.engines.entries["mock"].enabled = False
    env.runtime.engines.adapters.pop("mock", None)
    blocked = env.get("admin_reader", "/health/project", params={"probe_services": "false"})
    assert blocked.status_code == 200
    assert "no_engine_available" in _codes(blocked.json()["blocking"])


def test_project_health_scope_validation(env):
    with env.app.state.db.write() as db:
        db.execute("INSERT INTO series(id,name) VALUES('b','Series B')")
    assert env.get("reader", "/health/project", params={"episode_id": "e"}).status_code == 200
    assert env.get("reader", "/health/project", params={"episode_id": "nope"}).status_code == 404
    assert env.get("reader", "/health/project", params={"series_id": "nope"}).status_code == 404
    mismatch = env.get("reader", "/health/project", params={"series_id": "b", "episode_id": "e"})
    assert mismatch.status_code == 422
    forbidden = env.get("other", "/health/project", params={"series_id": "a"})
    assert forbidden.status_code == 403
    ok = env.get("other", "/health/project", params={"series_id": "b"})
    assert ok.status_code == 200 and ok.json()["scope"]["series"] == ["b"]


def _direct_request(app):
    return SimpleNamespace(app=SimpleNamespace(state=app.state))


def test_project_health_never_writes_or_migrates_schema(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    with TestClient(app):
        with app.state.db.connect() as db:
            before = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        write_calls = 0

        def forbidden_write():
            nonlocal write_calls
            write_calls += 1
            raise AssertionError("health must not call Database.write()")

        app.state.db.write = forbidden_write  # type: ignore[method-assign]
        principal = Principal("id", "reader", None, frozenset({"read"}))
        report = build_project_health(
            _direct_request(app), principal, probe_services=False
        )
        assert write_calls == 0
        assert report["schema"] == "tela.health.project/1"
        codes = _codes(report["warnings"])
        assert "schema_not_migrated" in codes
        with app.state.db.connect() as db:
            after = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        assert after == before
        assert "library_character" not in after
        assert "library_scene" not in after
        assert "script_version" not in after


def test_project_health_does_not_block_on_concurrent_writer(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    with TestClient(app):
        principal = Principal("id", "reader", None, frozenset({"read"}))
        holder = sqlite3.connect(app.state.db.path, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        result: dict[str, object] = {}

        def run() -> None:
            try:
                result["report"] = build_project_health(
                    _direct_request(app), principal, probe_services=False
                )
            except Exception as exc:  # pragma: no cover - failure path assertion
                result["error"] = exc

        started = time.monotonic()
        thread = threading.Thread(target=run)
        try:
            thread.start()
            thread.join(timeout=3.0)
            elapsed = time.monotonic() - started
            assert not thread.is_alive(), "health read blocked behind a writer lock"
            assert "error" not in result, result.get("error")
            assert result["report"]["schema"] == "tela.health.project/1"
            assert elapsed < 2.5
        finally:
            holder.execute("ROLLBACK")
            holder.close()


def test_project_health_provider_probes_are_bounded_and_parallel(env):
    env.app.state.image_comfy_client = _StubComfy(ok=True)

    class SlowProvider(FakeProvider):
        def __init__(self, provider_id: str):
            super().__init__(provider_id, [f"{provider_id}-model"], local=True)
            self.release = threading.Event()

        def list_models(self):
            self.release.wait(5.0)
            return super().list_models()

    slow = SlowProvider("slow-provider")
    env.runtime.providers.register(slow)
    started = time.monotonic()
    try:
        response = env.get("reader", "/health/project", params={"series_id": "a"})
    finally:
        slow.release.set()
    elapsed = time.monotonic() - started
    assert response.status_code == 200, response.text
    assert elapsed < 4.0, f"provider probes exceeded budget: {elapsed:.2f}s"
    report = response.json()
    providers = {item["id"]: item for item in report["services"]["providers"]}
    assert providers["slow-provider"]["ok"] is False
    assert providers["slow-provider"]["error"] == "probe_timeout"
    assert providers["slow-provider"]["probe_timed_out"] is True
    assert "provider_probe_timeout" in _codes(report["warnings"])
    assert "provider_unhealthy" not in _codes(report["warnings"])
    # A timed-out provider is unknown (not treated as a blocking route outage).
    assert report["blocking"] == []
