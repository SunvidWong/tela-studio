"""第二階段整合流程測試：generation API 的幀數/分窗/選項規則/降級重試、
probe API 的 binary hints/evidence，以及 production windowed prompt task 接線。
"""

from __future__ import annotations

import base64
import hashlib
import json

import httpx
from test_agent_e2e_support import (
    create_series_episode,
    rest_env,
    write_valid_script,
)
from test_generation_support import BASE, env  # noqa: F401 (fixture)

from app.engine.tela import TelaAdapter
from app.jobs.models import Job
from app.jobs.scheduler import _spec_for

HEALTH_READY = {"status": "ready", "ready": True, "ok": True, "version": "0.5.20", "abi_version": 5}
DOCTOR_OK = {
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": ["Minimax-h3_ref2va_pruned_int8_convrot.safetensors"],
        "text_encoders": ["text_encoder.safetensors"],
        "vaes": ["video_vae.safetensors"],
        "loras": [],
        "missing_components": [],
    },
}


def _submit(env, body, key=None):
    return env.post("writer", "/shots/s/render", key=key, json=body)


def test_generation_mock_frames_24_is_unchanged(env):
    response = _submit(
        env,
        {"type": "video", "prompt": "x", "frames": 24, "engine": "mock", "audio": "none"},
        key="mock-24",
    )
    assert response.status_code == 202, response.text
    body = response.json()
    render = env.get("reader", f"/renders/{body['render_id']}").json()
    assert render["frames"] == 24
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    sidecar = env.render_sidecar(body["render_id"])
    assert sidecar["frames"] == 24
    assert "frame_plan" not in sidecar


def _mount_tela(env, handler, **adapter_kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TelaAdapter("http://tela.test", client=client, **adapter_kwargs)
    entry = env.runtime.engines.entries["tela"]
    entry._adapter = adapter
    env.runtime.engines.enable("tela", True)
    env.fast_scheduler()
    return adapter


def test_generation_tela_video_snaps_frames_records_rules_and_events(tmp_path, env):
    posted: list[dict] = []

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            posted.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "v1", "status": "completed"})
        if req.method == "GET" and req.url.path == "/v1/videos/v1/content":
            return httpx.Response(200, content=b"MP4DATA")
        return httpx.Response(404)

    _mount_tela(env, handler, doctor_runner=lambda t: DOCTOR_OK)
    response = _submit(
        env,
        {
            "type": "video",
            "prompt": "x",
            "frames": 288,
            "engine": "tela",
            "audio": "none",
            "sampling": {
                "cfg": 2.0,
                "sampler": "euler_ancestral",
                "steps": 20,
                "spectral": "on",
            },
        },
        key="tela-snap",
    )
    assert response.status_code == 202, response.text
    body = response.json()
    render = env.get("reader", f"/renders/{body['render_id']}").json()
    assert render["frames"] == 294  # snapped to 17k+5 for the tela engine
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert posted and posted[0]["frames"] == 294
    assert "spectral" not in posted[0]
    sidecar = env.render_sidecar(body["render_id"])
    assert sidecar["frames"] == 294
    assert sidecar["frame_plan"]["requested_frames"] == 288
    assert sidecar["frame_plan"]["effective_frames"] == 294
    assert sidecar["frame_plan"]["trim_extra_frames"] == 6
    corrections = sidecar["option_validation"]["corrections"]
    assert any(entry["option"] == "spectral" for entry in corrections)
    detail = env.get("reader", f"/jobs/{body['job_id']}").json()
    kinds = [event["type"] for event in detail["events"]]
    assert "job.done" in kinds
    assert "engine.option_correction" in kinds
    correction_event = next(
        event for event in detail["events"] if event["type"] == "engine.option_correction"
    )
    assert correction_event["payload"]["corrections"]


def test_generation_tela_video_windowed_plan_and_conflict_validation(env):
    posted: list[dict] = []

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            posted.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "v2", "status": "completed"})
        if req.method == "GET" and req.url.path == "/v1/videos/v2/content":
            return httpx.Response(200, content=b"MP4DATA")
        return httpx.Response(404)

    _mount_tela(env, handler, doctor_runner=lambda t: DOCTOR_OK)
    response = _submit(
        env,
        {
            "type": "video",
            "prompt": "x",
            "frames": 294,
            "engine": "tela",
            "audio": "none",
            "windowed": True,
            "window_frames": 141,
            "window_overlap_frames": 39,
        },
        key="tela-window",
    )
    assert response.status_code == 202, response.text
    body = response.json()
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert posted[0]["frames"] == 294
    assert posted[0]["window_frames"] == 141
    assert posted[0]["window_overlap"] == 39
    sidecar = env.render_sidecar(body["render_id"])
    assert sidecar["windowing"]["windowed"] is True
    assert sidecar["windowing"]["window_count"] == 3
    assert [w["start_frame"] for w in sidecar["windowing"]["windows"]] == [0, 102, 153]
    assert "vram_gb" not in posted[0]

    bad_window = _submit(
        env,
        {
            "type": "video",
            "prompt": "x",
            "frames": 294,
            "engine": "tela",
            "audio": "none",
            "window_frames": 60,
        },
        key="tela-bad-window",
    )
    assert bad_window.status_code == 422
    assert bad_window.json()["code"] == "invalid_window_plan"

    conflict = _submit(
        env,
        {
            "type": "video",
            "prompt": "x",
            "frames": 294,
            "engine": "tela",
            "audio": "none",
            "sampling": {"controlnet": "/abs/cn.png"},
            "window_frames": 141,
        },
        key="tela-conflict",
    )
    assert conflict.status_code == 422
    assert conflict.json()["code"] == "controlnet_windowed_conflict"


def test_generation_tela_video_retry_downgrade_event_and_sidecar(env):
    posted: list[dict] = []
    state = {"jobs": 0}

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            posted.append(json.loads(req.content))
            state["jobs"] += 1
            return httpx.Response(200, json={"id": f"v{state['jobs']}", "status": "queued"})
        if req.method == "GET" and req.url.path == "/v1/videos/v1":
            return httpx.Response(
                200,
                json={
                    "id": "v1",
                    "status": "failed",
                    "error": "spectral is incompatible with this configuration",
                },
            )
        if req.method == "GET" and req.url.path == "/v1/videos/v2":
            return httpx.Response(200, json={"id": "v2", "status": "completed"})
        if req.method == "GET" and req.url.path == "/v1/videos/v2/content":
            return httpx.Response(200, content=b"MP4DATA")
        return httpx.Response(404)

    _mount_tela(env, handler, doctor_runner=lambda t: DOCTOR_OK)
    response = _submit(
        env,
        {
            "type": "video",
            "prompt": "x",
            "frames": 294,
            "engine": "tela",
            "audio": "none",
            "sampling": {
                "cfg": 2.0,
                "sampler": "euler",
                "steps": 20,
                "spectral": "on",
            },
        },
        key="tela-retry",
    )
    assert response.status_code == 202, response.text
    body = response.json()
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert len(posted) == 2
    assert "spectral" in posted[0]
    assert "spectral" not in posted[1]
    sidecar = env.render_sidecar(body["render_id"])
    retry = sidecar["retry_downgrade"]
    assert retry["retried"] is True and retry["retry_succeeded"] is True
    assert retry["drop_options"] == ["spectral"]
    detail = env.get("reader", f"/jobs/{body['job_id']}").json()
    retry_events = [
        event for event in detail["events"] if event["type"] == "engine.option_retry_downgrade"
    ]
    assert len(retry_events) == 1
    assert retry_events[0]["payload"]["retry_downgrade"]["rule"] == "spectral"


def test_generation_tela_data_uri_first_frame_reaches_http_as_data_uri(env):
    posted: list[dict] = []

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            posted.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "v1", "status": "completed"})
        if req.method == "GET" and req.url.path == "/v1/videos/v1/content":
            return httpx.Response(200, content=b"MP4DATA")
        return httpx.Response(404)

    _mount_tela(env, handler, doctor_runner=lambda t: DOCTOR_OK)
    first_bytes = b"\x89PNG\r\n\x1a\n" + b"F" * 2048
    first_uri = (
        "data:image/png;name=first.png;base64,"
        + base64.b64encode(first_bytes).decode("ascii")
    )
    response = _submit(
        env,
        {
            "type": "video",
            "prompt": "I2VA data URI first frame",
            "frames": 294,
            "fps": 24,
            "audio": "none",
            "engine": "tela",
            "sampling": {
                "first_frame": first_uri,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "euler",
            },
        },
        key="tela-data-uri-first-frame",
    )
    assert response.status_code == 202, response.text
    body = response.json()

    job_row = env.db_rows(
        "SELECT data_json FROM gen_job WHERE id=?", (body["job_id"],)
    )[0]
    assert "data:image" not in job_row["data_json"]
    stored_spec = json.loads(job_row["data_json"])["payload"]["spec"]
    assert stored_spec["sampling"]["first_frame"].startswith("refstore://")
    assert "first_frame" not in (stored_spec.get("extra") or {})
    stored_job = Job.from_dict(json.loads(job_row["data_json"]))
    worker_spec = _spec_for(stored_job, env.runtime.output_dir)
    assert worker_spec.sampling["first_frame"] == first_uri

    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert len(posted) == 1
    assert posted[0]["first_frame"] == first_uri
    assert "refstore://" not in json.dumps(posted[0])
    sidecar = env.render_sidecar(body["render_id"])
    assert "retry_downgrade" not in sidecar
    assert (
        sidecar["sampling"]["first_frame"]["sha256"]
        == hashlib.sha256(first_bytes).hexdigest()
    )


def test_generation_tela_chain_first_frame_downgrade_is_not_succeeded(env):
    posted: list[dict] = []
    state = {"jobs": 0}

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            posted.append(json.loads(req.content))
            state["jobs"] += 1
            return httpx.Response(
                200, json={"id": f"v{state['jobs']}", "status": "queued"}
            )
        if req.method == "GET" and req.url.path == "/v1/videos/v1":
            return httpx.Response(
                200,
                json={
                    "id": "v1",
                    "status": "failed",
                    "error": "first frame conditioning failed to load",
                },
            )
        if req.method == "GET" and req.url.path == "/v1/videos/v2":
            return httpx.Response(200, json={"id": "v2", "status": "completed"})
        if req.method == "GET" and req.url.path == "/v1/videos/v2/content":
            return httpx.Response(200, content=b"MP4DATA")
        return httpx.Response(404)

    _mount_tela(env, handler, doctor_runner=lambda t: DOCTOR_OK)
    response = _submit(
        env,
        {
            "type": "video",
            "prompt": "I2VA chain first frame failure",
            "frames": 294,
            "fps": 24,
            "audio": "none",
            "engine": "tela",
            "sampling": {"first_frame": "/abs/frame.png", "steps": 8, "cfg": 1.0},
        },
        key="tela-chain-first-frame-downgrade",
    )
    assert response.status_code == 202, response.text
    body = response.json()
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "failed"
    assert len(posted) == 2
    assert posted[0]["first_frame"] == "/abs/frame.png"
    assert "first_frame" not in posted[1]
    sidecar_path = env.runtime.output_dir / f"{body['render_id']}.sidecar.json"
    assert not sidecar_path.exists()
    detail = env.get("reader", f"/jobs/{body['job_id']}").json()
    assert detail["status"] == "failed"
    assert "first_frame_dropped" in (detail["last_error"] or "")
    assert detail["render_status"] == "failed"
    kinds = [event["type"] for event in detail["events"]]
    assert "job.done" not in kinds
    assert "job.failed" in kinds
    retry_events = [
        event
        for event in detail["events"]
        if event["type"] == "engine.option_retry_downgrade"
    ]
    assert len(retry_events) == 1
    retry = retry_events[0]["payload"]["retry_downgrade"]
    assert retry["rule"] == "chain_first_frame"
    assert retry["retry_succeeded"] is True
    assert retry["accepted"] is False
    assert retry["downgrade_rejected"] is True


def test_tela_probe_api_returns_binary_hints_and_evidence_without_secrets(tmp_path, env):
    binary = tmp_path / "tela.exe"
    binary.write_bytes(b"fake tela --controlnet --window-frames liteca --spectral h264_nvenc")
    secret = "sk-probe-secret-99999"

    def handler(req):
        if req.url.path == "/health":
            return httpx.Response(200, json=HEALTH_READY)
        if req.url.path == "/v1/models/tela":
            return httpx.Response(
                200,
                json={"data": {"id": "tela", "capabilities": {"video": True, "image": True}}},
            )
        return httpx.Response(404)

    adapter = _mount_tela(
        env,
        handler,
        doctor_runner=lambda t: DOCTOR_OK,
        doctor_executable=str(binary),
        capability_cache={},
        api_key=secret,
    )
    env.runtime.engines._tela_api_key = secret
    probed = env.post("producer", "/engines/tela/probe")
    assert probed.status_code == 200, probed.text
    assert secret not in probed.text
    body = probed.json()
    capability = body["capability"]
    assert capability["verified"] is True
    features = capability["features"]
    assert features["windowed"] == "yes"
    assert features["spectral"] == "yes"
    assert features["step_cache"] == "yes"
    binary_probe = capability["doctor"]["binary_probe"]
    assert binary_probe["source"] == "binary_probe"
    assert binary_probe["cuda_version"] == "unknown"
    assert any("--window-frames" in hit for hit in binary_probe["evidence"]["windowed"])
    assert adapter._doctor_executable == str(binary)


def test_produce_windowed_prompt_tasks_write_windowing_payload(tmp_path):
    with rest_env(tmp_path) as prod_env:
        base = create_series_episode(prod_env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            prod_env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        response = prod_env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={
                "until": "prompt_tasks",
                "windowed": True,
                "window_frames": 141,
                "window_overlap_frames": 39,
            },
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        items = doc["prompt_tasks"]["items"]
        assert items and all(item.get("windowing", {}).get("windowed") for item in items)
        assert items[0]["windowing"]["window_count"] == 3
        with prod_env.app.state.db.connect() as db:
            rows = db.execute(
                "SELECT * FROM prompt_task WHERE shot_id IN (?,?) ORDER BY shot_id",
                tuple(base["shots"]),
            ).fetchall()
        assert len(rows) == 2
        payloads = [json.loads(row["payload_json"]) for row in rows]
        for payload in payloads:
            windowing = payload["windowing"]
            assert windowing["windowed"] is True
            assert windowing["window_count"] == 3
            assert len(windowing["segments"]) == 3
            assert windowing["contract"]["ok"] is True
            assert "windowing" in payload["validation"]
