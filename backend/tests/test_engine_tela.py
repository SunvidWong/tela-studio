"""TelaAdapter / TelaCliAdapter tests aligned with tela 0.5.20 (M0 probe).

All HTTP is mocked via httpx.MockTransport; CLI via injected runners. No real
network, GPU or tela binary is touched.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from app.engine.base import (
    AudioMode,
    CancelToken,
    EngineAdapter,
    EngineRejected,
    EngineTimeout,
    RenderSpec,
    Tri,
)
from app.engine.mock import MockEngine
from app.engine.registry import EngineRegistry
from app.engine.tela import (
    DEFAULT_URL,
    SSEParser,
    TelaAdapter,
    TelaCliAdapter,
    TelaError,
    build_image_payload,
    build_render_payload,
    build_video_payload,
    classify_sse_event,
    parse_events_sse,
    parse_prometheus,
)

HEALTH_READY = {
    "status": "ready",
    "ready": True,
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
    "jobs_queued": 0,
    "jobs_in_progress": 0,
    "vram_free_mb": 83157,
    "vram_total_mb": 85404,
}
MODEL_TELA = {
    "id": "tela",
    "object": "model",
    "owned_by": "tela",
    "source": "active",
    "format": "safetensors",
    "capabilities": {"audio": False, "controlnet": False, "dials": False, "image": True, "video": False},
}
DOCTOR_OK = {
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
    "gpu": {"name": "NVIDIA RTX 6000D", "support": "supported", "ok": True},
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": ["Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors"],
        "text_encoders": ["text_encoder.safetensors"],
        "vaes": ["video_vae.safetensors"],
        "loras": [],
        "missing_components": [],
    },
}
DOCTOR_MISSING = {
    "ok": False,
    "version": "0.5.20",
    "abi_version": 5,
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": [],
        "text_encoders": [],
        "vaes": [],
        "loras": [],
        "missing_components": ["text_encoders", "vae"],
    },
}


def adapter(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return TelaAdapter("http://tela.test", client=client, **kw)


def router(routes, *, seen=None):
    def handler(req):
        if seen is not None:
            seen.append(req)
        key = (req.method, req.url.path)
        if key in routes:
            value = routes[key]
            if callable(value):
                return value(req)
            if isinstance(value, list):
                return value.pop(0)
            return value
        if req.url.path in routes:
            value = routes[req.url.path]
            return value(req) if callable(value) else value
        return httpx.Response(404, json={"error": {"code": "not_found", "message": f"no route {key}", "param": None, "type": "invalid_request_error"}})

    return handler


SPEC = RenderSpec(prompt="fox", refs=("a.png",), seed=3, lora=(("3dsrx", 0.8),), audio=AudioMode.NONE, output_name="j1")
VIDEO_SPEC = RenderSpec(
    prompt="fox running",
    frames=294,
    seed=3,
    audio=AudioMode.GENERATE,
    output_dir="D:/out",
    output_name="clip",
    extra={"render_type": "video"},
)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(0.0, seconds)


# ---------------------------------------------------------------------------
# basics / health / free / metrics / models
# ---------------------------------------------------------------------------
def test_is_adapter_and_default_url():
    assert isinstance(adapter(lambda r: httpx.Response(200)), EngineAdapter)
    assert DEFAULT_URL == "http://127.0.0.1:8765"
    a = TelaAdapter()
    try:
        assert a.base_url == "http://127.0.0.1:8765"
        assert a.allow_legacy_render is False
    finally:
        a.close()
    custom = adapter(lambda r: httpx.Response(200)).base_url
    assert custom == "http://tela.test"


def test_base_url_env_override(monkeypatch):
    monkeypatch.setenv("TELA_ENGINE_URL", "http://127.0.0.1:18765")
    a = TelaAdapter()
    try:
        assert a.base_url == "http://127.0.0.1:18765"
    finally:
        a.close()


def test_health_requires_ready_true_and_ok_not_false():
    seen = []
    ready = adapter(router({("GET", "/health"): httpx.Response(200, json=HEALTH_READY)}, seen=seen))
    h = ready.health()
    assert h.ok is True and h.status == "ready" and h.detail["version"] == "0.5.20"
    assert h.detail["jobs_queued"] == 0 and h.error is None
    assert seen[0].url.path == "/health"

    # ok=true but ready=false (loading) is NOT usable; raw status is preserved.
    loading = adapter(lambda r: httpx.Response(200, json={"status": "loading", "ready": False, "ok": True}))
    h = loading.health()
    assert h.ok is False and h.status == "loading" and h.detail["ready"] is False
    assert h.error and "not ready" in h.error

    draining = adapter(lambda r: httpx.Response(200, json={"status": "draining", "ready": False, "ok": True}))
    assert draining.health().ok is False and draining.health().status == "draining"

    # ready=true but ok=false is not usable either.
    bad = adapter(lambda r: httpx.Response(200, json={"status": "ready", "ready": True, "ok": False}))
    h = bad.health()
    assert h.ok is False and h.error and "ok=false" in h.error

    # missing ready must not be treated as ok just because HTTP 200 / status ok.
    legacy_shape = adapter(lambda r: httpx.Response(200, json={"status": "ok", "version": "0.5.20"}))
    h = legacy_shape.health()
    assert h.ok is False and "ready" in (h.error or "")

    no_json = adapter(lambda r: httpx.Response(200, text="not json"))
    assert no_json.health().ok is False and no_json.health().status == "bad_response"


def test_health_http_errors_connect_and_timeout():
    down = adapter(
        lambda r: httpx.Response(
            503,
            json={"error": {"code": "service_unavailable", "message": "server is still loading weights", "param": None, "type": "service_unavailable_error"}},
        )
    ).health()
    assert down.ok is False and down.status == "service_unavailable"
    assert "still loading weights" in (down.error or "")

    def boom(req):
        raise httpx.ConnectError("refused")

    def slow(req):
        raise httpx.ReadTimeout("slow")

    assert adapter(boom).health().status == "unavailable"
    assert adapter(slow).health().status == "timeout"


def test_free_handles_success_500_405_and_errors():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"freed_mb": 12000})

    r = adapter(h).free()
    assert r.ok and r.freed_mb == 12000 and seen == [("POST", "/free")]

    r_bytes = adapter(lambda req: httpx.Response(200, json={"freed_bytes": 4 * 1024 * 1024})).free()
    assert r_bytes.ok and r_bytes.freed_mb == 4

    # 500 engine is not loaded while loading: non-fatal, classified & retryable
    r500 = adapter(
        lambda req: httpx.Response(
            500,
            json={"error": {"code": "server_error", "message": "engine is not loaded", "param": None, "type": "server_error"}},
        )
    ).free()
    assert r500.ok is False and r500.code == "server_error" and r500.retryable is True
    assert "engine is not loaded" in (r500.error or "")

    # GET /free -> 405 method_not_allowed
    r405 = adapter(
        lambda req: httpx.Response(
            405,
            json={"error": {"code": "method_not_allowed", "message": "method not allowed", "param": None, "type": "invalid_request_error"}},
        )
    ).free()
    assert r405.ok is False and r405.code == "method_not_allowed" and r405.retryable is False

    def conn(req):
        raise httpx.ConnectError("down")

    rconn = adapter(conn).free()
    assert rconn.ok is False and rconn.code == "unavailable"


def test_prometheus_parsing_and_metrics():
    text = """# HELP tela_ready engine ready
# TYPE tela_ready gauge
tela_ready 0
tela_jobs_queued 3
tela_jobs_active{kind="video"} 2
tela_requests_total 7 1700000000
not a metric line
"""
    parsed = parse_prometheus(text)
    assert parsed["tela_ready"] == 0.0
    assert parsed["tela_jobs_queued"] == 3.0
    assert parsed["tela_jobs_active{kind=\"video\"}"] == 2.0
    assert parsed["tela_requests_total"] == 7.0
    assert len(parsed) == 4

    seen = []

    def h(req):
        seen.append(req.url.path)
        return httpx.Response(200, text=text)

    assert adapter(h).metrics()["tela_jobs_active{kind=\"video\"}"] == 2.0
    assert seen == ["/metrics"]


def test_metrics_error_raises_tela_error():
    a = adapter(lambda r: httpx.Response(404, json={"error": {"code": "not_found", "message": "no metrics", "param": None, "type": "invalid_request_error"}}))
    with pytest.raises(TelaError) as ei:
        a.metrics()
    assert ei.value.code == "not_found" and ei.value.http_status == 404


def test_list_and_get_models():
    routes = {
        ("GET", "/v1/models"): httpx.Response(200, json={"object": "list", "data": [MODEL_TELA]}),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
        ("GET", "/v1/models/missing"): httpx.Response(
            404,
            json={"error": {"code": "model_not_found", "message": "model not found", "param": "model", "type": "invalid_request_error"}},
        ),
    }
    a = adapter(router(routes))
    models = a.list_models()
    assert models[0]["id"] == "tela" and models[0]["capabilities"]["image"] is True
    assert a.get_model("tela")["id"] == "tela"
    with pytest.raises(TelaError) as ei:
        a.get_model("missing")
    assert ei.value.code == "model_not_found" and ei.value.param == "model"


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------
def test_probe_http_with_doctor_ok_and_capabilities():
    seen = []
    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
    }
    cap = adapter(router(routes, seen=seen), doctor_runner=lambda t: DOCTOR_OK).probe()
    assert cap.version == "0.5.20" and cap.abi_version == "5"
    assert cap.async_render is Tri.YES and cap.progress is Tri.YES and cap.cancel is Tri.YES
    assert cap.sync_render is Tri.NO and cap.verified is True and cap.error is None
    assert cap.missing == ()
    assert cap.features["image"] is Tri.YES and cap.features["video"] is Tri.NO
    assert cap.features["audio_path"] is Tri.NO
    assert cap.features["legacy_render"] is Tri.NO
    assert cap.features["v1_videos"] is Tri.YES and cap.features["metrics"] is Tri.YES
    assert cap.doctor == DOCTOR_OK
    assert any("cancel=yes via DELETE /v1/videos/{id}" in n for n in cap.notes)
    assert any(req.url.path == "/v1/models/tela" for req in seen)


def test_probe_doctor_exit_1_parses_stdout_json_and_reports_missing():
    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
    }
    def runner(t):
        return (1, json.dumps(DOCTOR_MISSING), "checkpoint missing")

    cap = adapter(router(routes), doctor_runner=runner).probe()
    assert cap.version == "0.5.20" and cap.abi_version == "5"
    assert cap.doctor["ok"] is False
    assert set(cap.missing) == {"text_encoders", "vae", "checkpoint"}
    assert cap.verified is False
    assert cap.error and "ok=false" in cap.error
    assert any("doctor exited 1" in n for n in cap.notes)
    assert any("models missing" in n for n in cap.notes)
    # Capabilities are still reported, never pretending models are available.
    assert cap.async_render is Tri.YES and cap.cancel is Tri.YES


def test_probe_doctor_missing_fields_and_failures():
    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
    }
    cap = adapter(router(routes), doctor_runner=lambda t: {"version": "0.5.20"}).probe()
    assert cap.version == "0.5.20" and cap.verified is False
    assert cap.error and "models field" in cap.error
    assert any("missing models field" in n for n in cap.notes)

    def bad_doctor(t):
        raise RuntimeError("no tela")

    cap2 = adapter(router(routes), doctor_runner=bad_doctor).probe()
    assert any("doctor --json failed" in n for n in cap2.notes)
    assert cap2.verified is False
    assert cap2.async_render is Tri.YES

    cap3 = adapter(router(routes), doctor_runner=lambda t: (1, "garbage", "boom")).probe()
    assert any("doctor --json failed" in n for n in cap3.notes)
    assert cap3.verified is False


def test_probe_doctor_cli_injection_parses_json_on_exit_1():
    calls = []

    def cli_runner(args, env, timeout):
        calls.append((list(args), dict(env)))
        return 1, json.dumps(DOCTOR_MISSING), "missing"

    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
    }
    cap = adapter(router(routes), doctor_executable="D:/tela.exe", cli_runner=cli_runner).probe()
    assert calls[0][0] == ["D:/tela.exe", "doctor", "--json"]
    assert calls[0][1]["COMFYUI_MODELS"] == "off"
    assert cap.version == "0.5.20" and cap.doctor["ok"] is False
    assert "checkpoint" in cap.missing


def test_probe_health_loading_and_models_unavailable():
    routes = {
        ("GET", "/health"): httpx.Response(200, json={"status": "loading", "ready": False, "ok": True, "version": "0.5.20"}),
        ("GET", "/v1/models/tela"): httpx.Response(503, json={"error": {"code": "service_unavailable", "message": "server is still loading weights", "param": None, "type": "service_unavailable_error"}}),
    }
    cap = adapter(router(routes), doctor_runner=lambda t: DOCTOR_OK).probe()
    assert cap.verified is False
    assert cap.error and "not ready" in cap.error
    assert any("status=loading" in n for n in cap.notes)
    assert cap.features["image"] is Tri.UNKNOWN and cap.features["video"] is Tri.UNKNOWN
    assert any("models capabilities unavailable" in n for n in cap.notes)

    down = adapter(lambda r: httpx.Response(503, json={"error": {"code": "service_unavailable", "message": "loading", "param": None, "type": "service_unavailable_error"}})).probe()
    assert down.error and not down.verified
    assert down.async_render is Tri.YES and down.cancel is Tri.YES


def test_probe_legacy_opt_in_sets_sync_and_feature():
    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(200, json=MODEL_TELA),
    }
    cap = adapter(router(routes), doctor_runner=lambda t: DOCTOR_OK, allow_legacy_render=True).probe()
    assert cap.sync_render is Tri.YES and cap.features["legacy_render"] is Tri.YES


# ---------------------------------------------------------------------------
# images
# ---------------------------------------------------------------------------
def test_generate_image_payload_n1_no_stream_and_success_parsing(tmp_path):
    seen = []
    b64 = base64.b64encode(b"PNGDATA").decode()

    def h(req):
        seen.append(req)
        body = json.loads(req.content)
        assert req.url.path == "/v1/images/generations"
        assert body["prompt"] == "hero frame" and body["n"] == 1
        assert body["model"] == "tela"
        assert body["input_reference"] == "ref.png"
        assert "stream" not in body
        assert "render_id" not in body and "render_type" not in body
        assert body["size"] == "1376x768"
        return httpx.Response(200, json={"created": 1, "data": [{"b64_json": b64}]})

    spec = RenderSpec(
        prompt="hero frame",
        refs=("ref.png",),
        frames=1,
        output_dir=str(tmp_path),
        output_name="frame",
        extra={"render_type": "first_frame", "size": "1376x768", "render_id": "r1"},
    )
    img = adapter(h).generate_image(spec)
    assert img.ok is True and img.b64_json == b64 and img.status == "completed"
    assert img.raw["created"] == 1 and img.error is None
    assert len(seen) == 1

    res = adapter(h).render(spec)
    assert res.success is True
    assert Path(res.output_path) == tmp_path / "frame.png"
    assert (tmp_path / "frame.png").read_bytes() == b"PNGDATA"
    assert res.frames == 1 and res.audio_present is False
    assert res.metadata["endpoint"] == "/v1/images/generations"
    assert res.metadata["image"]["has_b64_json"] is True


def test_generate_image_n_and_stream_validation_no_http_call():
    def fail(req):
        pytest.fail("must not call HTTP for invalid payload")

    a = adapter(fail)
    bad_n = a.generate_image(RenderSpec(prompt="x", frames=1, extra={"n": 2}))
    assert bad_n.ok is False and bad_n.error_code == "invalid_request" and bad_n.retryable is False
    bad_stream = a.generate_image(RenderSpec(prompt="x", frames=1, extra={"stream": True}))
    assert bad_stream.ok is False and bad_stream.error_code == "invalid_request"
    with pytest.raises(TelaError):
        build_image_payload(RenderSpec(prompt="x", frames=1, extra={"n": 3}))
    assert build_image_payload(RenderSpec(prompt="x", frames=1))["n"] == 1


def test_generate_image_503_loading_and_error_envelope():
    body = {"error": {"code": "service_unavailable", "message": "server is still loading weights", "param": None, "type": "service_unavailable_error"}}
    img = adapter(lambda r: httpx.Response(503, json=body)).generate_image(RenderSpec(prompt="x", frames=1))
    assert img.ok is False and img.error_code == "service_unavailable" and img.retryable is True
    assert "still loading weights" in (img.error or "")
    assert img.raw["error"]["code"] == "service_unavailable"

    rate = {"error": {"code": "rate_limit_exceeded", "message": "slow down", "param": None, "type": "rate_limit_error"}}
    img2 = adapter(lambda r: httpx.Response(429, json=rate)).generate_image(RenderSpec(prompt="x", frames=1))
    assert img2.ok is False and img2.error_code == "rate_limit_exceeded" and img2.retryable is True

    invalid = {"error": {"code": "invalid_request", "message": "bad prompt", "param": "prompt", "type": "invalid_request_error"}}
    img3 = adapter(lambda r: httpx.Response(400, json=invalid)).generate_image(RenderSpec(prompt="x", frames=1))
    assert img3.ok is False and img3.error_code == "invalid_request" and img3.retryable is False


def test_image_render_downloads_by_id_and_reports_no_artifact(tmp_path):
    routes = {
        ("POST", "/v1/images/generations"): httpx.Response(200, json={"id": "img1", "status": "completed"}),
        ("GET", "/v1/images/img1/content"): httpx.Response(200, content=b"IDPNG", headers={"content-type": "image/png"}),
    }
    spec = RenderSpec(prompt="x", frames=1, output_dir=str(tmp_path), output_name="first")
    res = adapter(router(routes)).render(spec)
    assert res.success is True and Path(res.output_path).read_bytes() == b"IDPNG"
    assert res.metadata["image"]["image_id"] == "img1"

    # Response accepted with only status (no b64/url/id/output): never fake success.
    queued = adapter(lambda r: httpx.Response(200, json={"status": "queued"})).render(spec)
    assert queued.success is False and queued.error_code == "no_artifact"

    # id present but content endpoint 404 -> clear error
    routes404 = {
        ("POST", "/v1/images/generations"): httpx.Response(200, json={"id": "img2", "status": "completed"}),
    }
    missing = adapter(router(routes404)).render(spec)
    assert missing.success is False and missing.error_code == "not_found"


def test_image_render_external_url_does_not_leak_api_key(tmp_path):
    seen = []

    def h(req):
        seen.append(req)
        if req.url.path == "/v1/images/generations":
            return httpx.Response(200, json={"data": [{"url": "https://cdn.example.invalid/i.png"}]})
        if str(req.url) == "https://cdn.example.invalid/i.png":
            assert "authorization" not in {k.lower() for k in req.headers}
            assert "x-api-key" not in {k.lower() for k in req.headers}
            return httpx.Response(200, content=b"EXT")
        return httpx.Response(404)

    a = adapter(h, api_key="sk-secret-key-123")
    spec = RenderSpec(prompt="x", frames=1, output_dir=str(tmp_path), output_name="ext")
    res = a.render(spec)
    assert res.success is True and (tmp_path / "ext.png").read_bytes() == b"EXT"
    post = seen[0]
    assert post.headers["authorization"] == "Bearer sk-secret-key-123"


# ---------------------------------------------------------------------------
# videos: submit/get/SSE/cancel/content/delete
# ---------------------------------------------------------------------------
def test_video_payload_and_submit_503_loading():
    spec = RenderSpec(
        prompt="clip",
        refs=("a.png",),
        frames=294,
        seed=7,
        audio=AudioMode.PATH,
        audio_path="D:/a.wav",
        lora=(("3dsrx", 0.8),),
        sampling={"steps": 8},
        extra={"render_type": "video", "render_id": "r1", "lora_modes": {"3dsrx": "fold"}, "window_frames": 60},
    )
    payload = build_video_payload(spec)
    assert payload["prompt"] == "clip" and payload["model"] == "tela"
    assert payload["refs"] == ["a.png"] and payload["seed"] == 7 and payload["frames"] == 294
    assert payload["audio"] == "D:/a.wav"
    # Real 0.5.20 /v1/videos rejects ``lora`` over HTTP (400 invalid_value:
    # option 'lora' is not allowed over HTTP); LoRA is serve-profile only.
    assert "lora" not in payload
    # There is no nested ``sampling`` field ("'sampling' must be a scalar
    # value"); sampling keys are top-level scalars.
    assert payload["steps"] == 8 and "sampling" not in payload
    assert payload["window_frames"] == 60
    assert "render_id" not in payload

    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"id": "vid1", "status": "queued", "progress": 0.0, "created_at": "2026-12-20T00:00:00Z"})

    job = adapter(h).submit_video(RenderSpec(prompt="p", frames=294))
    assert job.job_id == "vid1" and job.status == "queued" and job.progress == 0.0
    assert seen[0].method == "POST" and seen[0].url.path == "/v1/videos"

    loading = {"error": {"code": "service_unavailable", "message": "server is still loading weights", "param": None, "type": "service_unavailable_error"}}
    with pytest.raises(TelaError) as ei:
        adapter(lambda r: httpx.Response(503, json=loading)).submit_video(RenderSpec(prompt="p", frames=294))
    assert ei.value.code == "service_unavailable" and ei.value.retryable is True
    assert "still loading weights" in str(ei.value)
    assert ei.value.type == "service_unavailable_error"


def test_get_video_status_progress_failure_and_bad_response():
    routes = {
        ("GET", "/v1/videos/v1"): httpx.Response(
            200, json={"id": "v1", "status": "in_progress", "progress": 0.42, "created_at": "t0", "elapsed_s": 1.5}
        ),
        ("GET", "/v1/videos/v2"): httpx.Response(
            200, json={"id": "v2", "status": "failed", "error": {"code": "oom", "message": "CUDA out of memory"}, "progress": 0.1}
        ),
        ("GET", "/v1/videos/bad"): httpx.Response(200, json={"id": "bad"}),
        ("GET", "/v1/videos/missing"): httpx.Response(
            404, json={"error": {"code": "not_found", "message": "video job not found: missing", "param": "id", "type": "invalid_request_error"}}
        ),
    }
    a = adapter(router(routes))
    job = a.get_video("v1")
    assert job.status == "in_progress" and job.progress == pytest.approx(0.42)
    assert job.is_terminal is False and job.raw["elapsed_s"] == 1.5
    failed = a.get_video("v2")
    assert failed.failed is True and failed.error_code == "oom" and "out of memory" in (failed.error or "")
    with pytest.raises(TelaError) as bad:
        a.get_video("bad")
    assert bad.value.code == "bad_response"
    with pytest.raises(TelaError) as missing:
        a.get_video("missing")
    assert missing.value.code == "not_found" and missing.value.param == "id" and missing.value.http_status == 404


def test_parse_events_sse_multiline_data_comments_and_heartbeat():
    lines = [
        ": keep-alive comment",
        "event: video_job_progress",
        "data: {\"status\": \"in_progress\",",
        "data:  \"progress\": 0.25}",
        "",
        "event: heartbeat",
        "data: {}",
        "",
        "data: {\"status\": \"completed\"}",
        "",
        "event: video_job_failed",
        "data: {\"error\": \"boom\"}",
        "",
    ]
    events = parse_events_sse(lines)
    assert len(events) == 4
    assert events[0].event == "video_job_progress" and events[0].kind == "progress"
    assert events[0].json == {"status": "in_progress", "progress": 0.25}
    assert events[0].data == "{\"status\": \"in_progress\",\n \"progress\": 0.25}"
    assert events[1].kind == "heartbeat"
    assert events[2].kind == "completed" and events[2].event == "message"
    assert events[3].kind == "failed" and events[3].json == {"error": "boom"}
    # single string convenience + trailing event without blank line
    assert parse_events_sse("event: video_job_completed\ndata: {}\n")[0].kind == "completed"
    assert parse_events_sse("data: plain")[0].data == "plain"
    # incremental parser behaves the same
    parser = SSEParser()
    out = []
    for line in lines:
        out.extend(parser.feed(line))
    out.extend(parser.flush())
    assert [e.kind for e in out] == [e.kind for e in events]
    assert classify_sse_event("video_job_failed", "", {"status": "failed"}) == "failed"


def test_wait_for_video_poll_with_fake_clock_and_progress():
    statuses = [
        {"id": "v1", "status": "queued", "progress": 0.0},
        {"id": "v1", "status": "in_progress", "progress": 0.5},
        {"id": "v1", "status": "completed", "progress": 1.0, "has_audio": True},
    ]

    def h(req):
        assert req.method == "GET" and req.url.path == "/v1/videos/v1"
        return httpx.Response(200, json=statuses.pop(0))

    clock = FakeClock()
    progress = []
    job = adapter(h).wait_for_video(
        "v1",
        timeout=10,
        poll_interval=1,
        use_sse=False,
        on_progress=lambda frac, msg: progress.append((round(frac, 2), msg)),
        clock=clock.clock,
        sleep=clock.sleep,
    )
    assert job.succeeded is True and job.status == "completed" and job.raw["has_audio"] is True
    assert [p[0] for p in progress] == [0.0, 0.5, 1.0]
    assert clock.t == 2.0  # slept between the three polls


def test_wait_for_video_poll_timeout_and_local_cancel():
    clock = FakeClock()
    a = adapter(lambda r: httpx.Response(200, json={"id": "v1", "status": "in_progress"}))
    with pytest.raises(EngineTimeout):
        a.wait_for_video("v1", timeout=3, poll_interval=1, use_sse=False, clock=clock.clock, sleep=clock.sleep)
    assert clock.t >= 3

    token = CancelToken()
    token.cancel()
    job = a.wait_for_video("v1", timeout=3, use_sse=False, cancel=token, clock=clock.clock, sleep=clock.sleep)
    assert job.local_cancelled is True and job.status == "cancelled"


def test_wait_for_video_failed_status_returned():
    job = adapter(lambda r: httpx.Response(200, json={"id": "v9", "status": "failed", "error": "boom"})).wait_for_video(
        "v9", timeout=5, poll_interval=1, use_sse=False, clock=FakeClock().clock, sleep=lambda s: None
    )
    assert job.failed is True and job.error == "boom"


def test_wait_for_video_sse_completed_and_progress():
    seen = []
    sse_body = (
        "event: video_job_progress\n"
        "data: {\"status\": \"in_progress\", \"progress\": 0.5}\n\n"
        "event: heartbeat\n"
        "data: {}\n\n"
        "event: video_job_completed\n"
        "data: {\"id\": \"v1\", \"status\": \"completed\"}\n\n"
    )
    routes = {
        ("GET", "/v1/videos/v1/events"): httpx.Response(
            200, content=sse_body.encode(), headers={"content-type": "text/event-stream"}
        ),
        ("GET", "/v1/videos/v1"): httpx.Response(200, json={"id": "v1", "status": "completed", "progress": 1.0}),
    }
    progress = []
    job = adapter(router(routes, seen=seen)).wait_for_video(
        "v1", timeout=30, on_progress=lambda f, m: progress.append((f, m)), clock=FakeClock().clock, sleep=lambda s: None
    )
    assert job.succeeded is True and job.status == "completed"
    assert any(p[0] == 0.5 for p in progress)
    assert seen[0].url.path == "/v1/videos/v1/events"
    assert seen[0].headers.get("accept") == "text/event-stream"


def test_wait_for_video_sse_404_falls_back_to_poll_and_failed_event():
    # SSE endpoint missing -> poll.
    routes = {
        ("GET", "/v1/videos/v2/events"): httpx.Response(404, json={"error": {"code": "not_found", "message": "x", "param": "id", "type": "invalid_request_error"}}),
        ("GET", "/v1/videos/v2"): httpx.Response(200, json={"id": "v2", "status": "completed"}),
    }
    job = adapter(router(routes)).wait_for_video(
        "v2", timeout=5, poll_interval=0.1, use_sse=True, clock=FakeClock().clock, sleep=lambda s: None
    )
    assert job.succeeded is True

    # Failed SSE event with GET /v1/videos/{id} unavailable -> built from event payload.
    sse = "event: video_job_failed\ndata: {\"id\": \"v3\", \"status\": \"failed\", \"error\": \"bad prompt\"}\n\n"
    routes2 = {("GET", "/v1/videos/v3/events"): httpx.Response(200, content=sse.encode())}
    job2 = adapter(router(routes2)).wait_for_video(
        "v3", timeout=5, use_sse=True, clock=FakeClock().clock, sleep=lambda s: None
    )
    assert job2.failed is True and job2.error == "bad prompt"


def test_content_url_download_and_errors(tmp_path):
    routes = {
        ("GET", "/v1/videos/v1/content"): httpx.Response(200, content=b"MP4BYTES", headers={"content-disposition": "attachment; filename=\"v1.mp4\""}),
        ("GET", "/v1/videos/empty/content"): httpx.Response(200, content=b""),
        ("GET", "/v1/videos/missing/content"): httpx.Response(
            404, json={"error": {"code": "not_found", "message": "video job not found: missing", "param": "id", "type": "invalid_request_error"}}
        ),
    }
    a = adapter(router(routes))
    assert a.content_url("v 1") == "http://tela.test/v1/videos/v%201/content"
    assert a.content_url("v1") == "http://tela.test/v1/videos/v1/content"
    dest = tmp_path / "out" / "clip.mp4"
    path = a.download_content("v1", dest)
    assert Path(path) == dest and dest.read_bytes() == b"MP4BYTES"
    assert dest.with_name(dest.name + ".part").exists() is False
    assert a.download_content("v1", None) == b"MP4BYTES"
    with pytest.raises(TelaError) as empty:
        a.download_content("empty", tmp_path / "e.mp4")
    assert empty.value.code == "bad_response"
    with pytest.raises(TelaError) as missing:
        a.download_content("missing", tmp_path / "m.mp4")
    assert missing.value.code == "not_found" and missing.value.http_status == 404


def test_cancel_video_deletes_in_progress_and_queued_and_maps_conflict():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        if req.method == "GET":
            if req.url.path == "/v1/videos/running":
                return httpx.Response(200, json={"id": "running", "status": "in_progress"})
            if req.url.path == "/v1/videos/queued":
                return httpx.Response(200, json={"id": "queued", "status": "queued"})
            if req.url.path == "/v1/videos/done":
                return httpx.Response(200, json={"id": "done", "status": "completed"})
            if req.url.path == "/v1/videos/conflict":
                return httpx.Response(200, json={"id": "conflict", "status": "in_progress"})
            if req.url.path == "/v1/videos/missing":
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "video job not found: missing", "param": "id", "type": "invalid_request_error"}})
        if req.method == "DELETE":
            if req.url.path in ("/v1/videos/running", "/v1/videos/queued", "/v1/videos/done"):
                jid = req.url.path.rsplit("/", 1)[-1]
                return httpx.Response(200, json={"id": jid, "deleted": True, "object": "video.deleted"})
            if req.url.path == "/v1/videos/conflict":
                return httpx.Response(409, json={"error": {"code": "conflict", "message": "cannot delete a video job while in_progress", "param": None, "type": "invalid_request_error"}})
        return httpx.Response(404)

    a = adapter(h)
    # Real 0.5.20 accepts DELETE for queued and in_progress jobs (verified live).
    r1 = a.cancel_video("running")
    assert r1.ok is True and r1.deleted is True and r1.supported is True
    assert r1.status == "in_progress" and r1.raw == {"id": "running", "deleted": True, "object": "video.deleted"}
    r2 = a.cancel_video("queued")
    assert r2.ok is True and r2.deleted is True and r2.status == "queued"
    assert ("DELETE", "/v1/videos/running") in seen and ("DELETE", "/v1/videos/queued") in seen

    r3 = a.cancel_video("done")
    assert r3.ok is True and r3.deleted is True and r3.supported is True and r3.raw["deleted"] is True
    assert ("DELETE", "/v1/videos/done") in seen
    r4 = a.cancel_video("missing")
    assert r4.ok is False and r4.status == "not_found" and r4.error_code == "not_found"

    r5 = a.cancel_video("conflict")
    assert r5.ok is False and r5.status == "in_progress" and r5.error_code == "conflict"
    assert r5.supported is False and r5.retryable is False


# ---------------------------------------------------------------------------
# render (video async, legacy opt-in)
# ---------------------------------------------------------------------------
def test_render_video_async_flow_downloads_output_and_reports_progress(tmp_path):
    seen = []
    sse = "event: video_job_progress\ndata: {\"status\": \"in_progress\", \"progress\": 0.4}\n\nevent: video_job_completed\ndata: {\"id\": \"v1\", \"status\": \"completed\"}\n\n"
    routes = {
        ("POST", "/v1/videos"): httpx.Response(200, json={"id": "v1", "status": "queued", "progress": 0.0}),
        ("GET", "/v1/videos/v1/events"): httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"}),
        ("GET", "/v1/videos/v1"): httpx.Response(200, json={"id": "v1", "status": "completed", "progress": 1.0, "has_audio": True}),
        ("GET", "/v1/videos/v1/content"): httpx.Response(200, content=b"VIDEODATA"),
    }
    spec = RenderSpec(
        prompt="fox",
        frames=294,
        audio=AudioMode.GENERATE,
        output_dir=str(tmp_path),
        output_name="clip",
        extra={"render_type": "video"},
    )
    progress = []
    res = adapter(router(routes, seen=seen)).render(spec, on_progress=lambda f, m: progress.append(f))
    assert res.success is True and res.output_path == str(tmp_path / "clip.mp4")
    assert (tmp_path / "clip.mp4").read_bytes() == b"VIDEODATA"
    assert res.frames == 294 and res.duration == pytest.approx(12.25)
    assert res.audio_present is True and res.job_id == "v1" and res.status == "completed"
    assert res.metadata["endpoint"] == "/v1/videos" and res.metadata["video"]["id"] == "v1"
    assert any(p == 0.4 for p in progress) and progress[-1] == 1.0
    # default path must never call legacy POST /render
    assert not any(req.url.path == "/render" for req in seen)


def test_render_video_errors_503_failed_cancelled_and_local_cancel(tmp_path):
    loading = {"error": {"code": "service_unavailable", "message": "server is still loading weights", "param": None, "type": "service_unavailable_error"}}
    res = adapter(lambda r: httpx.Response(503, json=loading)).render(RenderSpec(prompt="x", frames=294))
    assert res.success is False and res.error_code == "service_unavailable" and res.retryable is True

    failed_routes = {
        ("POST", "/v1/videos"): httpx.Response(200, json={"id": "v2", "status": "queued"}),
        ("GET", "/v1/videos/v2/events"): httpx.Response(200, content=b"event: video_job_failed\ndata: {\"id\": \"v2\", \"status\": \"failed\", \"error\": \"oom\", \"code\": \"oom\"}\n\n"),
        ("GET", "/v1/videos/v2"): httpx.Response(200, json={"id": "v2", "status": "failed", "error": "oom", "code": "oom"}),
    }
    failed = adapter(router(failed_routes)).render(RenderSpec(prompt="x", frames=294, output_dir=str(tmp_path)))
    assert failed.success is False and failed.error_code == "oom" and failed.retryable is True
    assert failed.job_id == "v2" and failed.status == "failed"

    cancelled = adapter(lambda r: httpx.Response(200, json={"id": "v3", "status": "cancelled"})).render(
        RenderSpec(prompt="x", frames=294, output_dir=str(tmp_path))
    )
    assert cancelled.success is False and cancelled.cancelled is True and cancelled.job_id == "v3"

    token = CancelToken()
    token.cancel()
    pre = adapter(lambda r: pytest.fail("must not call")).render(RenderSpec(prompt="x", frames=294), cancel=token)
    assert pre.cancelled is True and pre.error_code == "cancelled"

    # submit response without job id must not fake success
    no_id = adapter(lambda r: httpx.Response(200, json={"status": "queued"})).render(RenderSpec(prompt="x", frames=294))
    assert no_id.success is False and no_id.error_code == "bad_response"


def test_legacy_render_disabled_by_default_and_opt_in(tmp_path):
    seen = []

    def h(req):
        seen.append(req.url.path)
        if req.url.path == "/v1/videos":
            return httpx.Response(200, json={"id": "v1", "status": "completed"})
        if req.url.path == "/v1/videos/v1/content":
            return httpx.Response(200, content=b"V")
        if req.url.path == "/render":
            return httpx.Response(200, json={"output_path": "D:/out/j1.mp4", "frames": 294, "has_audio": False})
        return httpx.Response(404)

    default = adapter(h)
    res = default.render(RenderSpec(prompt="x", frames=294, output_dir=str(tmp_path), output_name="j1"))
    assert res.success is True and res.output_path == str(tmp_path / "j1.mp4")
    assert "/render" not in seen and "/v1/videos" in seen

    captured = {}

    def h2(req):
        seen.append(req.url.path)
        if req.url.path == "/render":
            captured.update(json.loads(req.content))
            return httpx.Response(200, json={"output_path": "D:/out/j1.mp4", "frames": 294, "has_audio": False})
        return httpx.Response(404)

    seen.clear()
    legacy = adapter(h2, allow_legacy_render=True)
    res2 = legacy.render(SPEC)
    assert res2.success is True and res2.output_path == "D:/out/j1.mp4" and res2.audio_present is False
    assert captured["ref"] == ["a.png"] and captured["seed"] == 3 and captured["audio"] == "none"
    assert captured["lora"] == [{"name": "3dsrx", "weight": 0.8}]
    assert seen == ["/render"]

    # Legacy disabled server reply (404) surfaces as classified error.
    def h404(req):
        return httpx.Response(
            404,
            json={"error": {"code": "not_found", "message": "legacy POST /render is disabled (pass --allow-legacy-render to enable)", "param": None, "type": "invalid_request_error"}},
        )

    res3 = adapter(h404, allow_legacy_render=True).render(SPEC)
    assert res3.success is False and res3.error_code == "not_found"
    assert "legacy POST /render is disabled" in (res3.error or "")


def test_audio_path_in_legacy_payload_and_build_render_payload():
    s = RenderSpec(prompt="x", audio=AudioMode.PATH, audio_path="D:/a.wav")
    assert build_render_payload(s)["audio"] == "D:/a.wav"


# ---------------------------------------------------------------------------
# API key handling / secret hygiene
# ---------------------------------------------------------------------------
def test_api_key_header_injection_and_no_leak_in_repr_or_errors():
    secret = "sk-topsecret-12345"
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(
            401,
            json={"error": {"code": "invalid_api_key", "message": f"invalid key {secret}", "param": None, "type": "authentication_error"}},
        )

    bearer = adapter(h, api_key=secret)
    assert secret not in repr(bearer) and secret not in str(bearer)
    with pytest.raises(TelaError) as ei:
        bearer.metrics()
    assert secret not in str(ei.value)
    assert ei.value.code == "invalid_api_key" and ei.value.retryable is False
    assert seen[0].headers["authorization"] == f"Bearer {secret}"

    seen.clear()
    xkey = adapter(
        lambda req: (seen.append(req), httpx.Response(200, json=HEALTH_READY))[1],
        api_key=secret,
        api_key_header="x-api-key",
    )
    assert xkey.health().ok is True
    assert seen[0].headers["x-api-key"] == secret
    assert "authorization" not in {k.lower() for k in seen[0].headers}

    # no key configured -> no auth headers sent
    seen.clear()
    adapter(lambda req: (seen.append(req), httpx.Response(200, json=HEALTH_READY))[1]).health()
    assert "authorization" not in {k.lower() for k in seen[0].headers}
    assert "x-api-key" not in {k.lower() for k in seen[0].headers}

    with pytest.raises(ValueError):
        TelaAdapter(api_key="k", api_key_header="bogus")


def test_probe_and_health_scrub_keys_in_doctor_and_http_errors():
    secret = "sk-very-secret-999"

    def cli_runner(args, env, timeout):
        return 1, "not json", f"failed with key {secret}"

    a = adapter(
        lambda r: httpx.Response(500, json={"error": {"code": "server_error", "message": f"boom {secret}", "param": None, "type": "server_error"}}),
        api_key=secret,
        doctor_executable="tela",
        cli_runner=cli_runner,
    )
    cap = a.probe()
    blob = json.dumps(cap.to_dict(), default=str)
    assert secret not in blob


def test_video_payload_excludes_lora_and_keeps_sampling_scalars():
    spec = RenderSpec(
        prompt="clip",
        frames=25,
        audio=AudioMode.NONE,
        lora=(("3dsrx", 0.8), ("pika", 0.5)),
        sampling={"steps": 6, "cfg": 1.0, "sampler": "er_sde"},
        extra={"lora_modes": {"3dsrx": "fold"}, "size": "512x512"},
    )
    payload = build_video_payload(spec)
    assert "lora" not in payload and "lora_modes" not in payload
    assert payload["steps"] == 6 and payload["cfg"] == 1.0 and payload["sampler"] == "er_sde"
    assert "sampling" not in payload and payload["size"] == "512x512"


def test_probe_model_caps_falls_back_to_models_list_when_alias_404():
    routes = {
        ("GET", "/health"): httpx.Response(200, json=HEALTH_READY),
        ("GET", "/v1/models/tela"): httpx.Response(
            404,
            json={"error": {"code": "model_not_found", "message": "model not found: tela", "param": "model", "type": "invalid_request_error"}},
        ),
        ("GET", "/v1/models"): httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
                        "object": "model",
                        "owned_by": "tela",
                        "source": "tela",
                        "capabilities": {"audio": True, "controlnet": True, "dials": True, "image": True, "video": True},
                    }
                ],
            },
        ),
    }
    cap = adapter(router(routes), doctor_runner=lambda t: DOCTOR_OK).probe()
    assert cap.verified is True and cap.error is None
    assert cap.features["image"] is Tri.YES and cap.features["video"] is Tri.YES
    assert cap.features["audio_path"] is Tri.YES and cap.features["controlnet"] is Tri.YES
    assert any("/v1/models/tela unavailable" in n and "minimax_h3_fl2va" in n for n in cap.notes)


def test_free_uses_long_timeout_for_weight_unload():
    seen = {}

    class FakeClient:
        def post(self, url, headers=None, timeout=None):
            seen["url"] = url
            seen["timeout"] = timeout
            return httpx.Response(200, json={"ok": True, "status": "ok", "vram_free_mb": 83153, "vram_total_mb": 85404})

    a = TelaAdapter("http://tela.test", client=FakeClient(), control_timeout=10.0)
    r = a.free()
    assert r.ok is True and r.freed_mb is None and r.error is None
    assert seen["url"] == "http://tela.test/free" and seen["timeout"] and seen["timeout"] >= 60


def test_progress_callback_normalizes_integer_percent():
    progress = []
    a = adapter(lambda r: httpx.Response(200, json={}))
    for value in (0, 1, 5, 50, 100, 120):
        a._progress_callback(lambda f, m: progress.append(round(f, 4)), value, "in_progress")
    assert progress == [0.0, 0.01, 0.05, 0.5, 1.0, 1.0]
    progress.clear()
    a._progress_callback(lambda f, m: progress.append(round(f, 4)), 0.4, "in_progress")
    a._progress_callback(lambda f, m: progress.append(round(f, 4)), 40.0, "in_progress")
    assert progress == [0.4, 0.4]


def test_default_cli_runner_merges_parent_environment(monkeypatch):
    from app.engine import tela as tela_module

    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["env"] = kwargs.get("env")

        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""

        return R()

    monkeypatch.setenv("TELA_MODELS", "D:/models/h3")
    monkeypatch.setattr(tela_module.subprocess, "run", fake_run)
    code, out, err = tela_module.default_cli_runner(
        ["tela", "doctor", "--json"], {"COMFYUI_MODELS": "off", "TELA_CACHE": "D:/cache/tela"}, 5.0
    )
    assert (code, out, err) == (0, "ok", "")
    assert seen["env"]["COMFYUI_MODELS"] == "off"
    assert seen["env"]["TELA_CACHE"] == "D:/cache/tela"
    assert seen["env"]["TELA_MODELS"] == "D:/models/h3"
    assert "PATH" in seen["env"] or "Path" in seen["env"] or "SystemRoot" in seen["env"]


# ---------------------------------------------------------------------------
# CLI adapter
# ---------------------------------------------------------------------------
def test_cli_static_image_command_uses_o_frames1_audio_none(tmp_path):
    calls = []

    def runner(args, env, timeout):
        calls.append((list(args), dict(env), timeout))
        return 0, "ok", ""

    cli = TelaCliAdapter(executable="tela.exe", env={"TELA_OUTPUT_DIR": "D:/out", "TELA_MODELS": "D:/m"}, runner=runner, timeout=99)
    spec = RenderSpec(
        prompt="a b; rm -rf /",
        refs=("r.png",),
        frames=1,
        seed=1,
        audio=AudioMode.GENERATE,
        output_dir=str(tmp_path),
        output_name="frame",
    )
    res = cli.render(spec)
    args, env, timeout = calls[0]
    assert res.success is True and res.output_path == str(tmp_path / "frame.png")
    assert args[:2] == ["tela.exe", "render"] and "a b; rm -rf /" in args
    assert args[args.index("--frames") + 1] == "1"
    assert args[args.index("--audio") + 1] == "none"
    assert args[args.index("-o") + 1].endswith("frame.png")
    assert "--fps" not in args and "--output" not in args and "--checkpoint" not in args
    assert env == {"COMFYUI_MODELS": "off", "TELA_OUTPUT_DIR": "D:/out", "TELA_MODELS": "D:/m"}
    assert timeout == 99

    fail = TelaCliAdapter(runner=lambda a, e, t: (3, "", "cuda oom")).render(spec)
    assert not fail.success and fail.error_code == "exit_nonzero"


def test_cli_video_command_audio_lora_window_sampling_quant_and_output(tmp_path):
    spec = RenderSpec(
        prompt="shot",
        refs=("a.png", "b.png"),
        frames=294,
        seed=11,
        audio=AudioMode.PATH,
        audio_path="D:/audio/vo.wav",
        lora=(("3dsrx", 0.8), ("char", 0.5)),
        sampling={"steps": 8, "cfg": 2.5, "sampler": "euler"},
        checkpoint="should-not-be-passed",
        output_dir=str(tmp_path),
        output_name="clip",
        extra={
            "render_type": "video",
            "audio_window": (1, 2.5),
            "lora_modes": {"3dsrx": "fold"},
            "lora_mode": "branch",
            "window_frames": 60,
            "window_overlap": 8,
            "window_rope": "local",
            "window_blend": "auto",
            "preset": "anyflow2-t2va.txt",
            "quant": {"dit": "int8", "text": "auto"},
            "vram_budget": "auto",
            "facefix": True,
            "cli_args": ["--preview", "auto"],
        },
    )
    cli = TelaCliAdapter(executable="tela")
    args = cli.build_command(spec)
    assert args[:2] == ["tela", "render"]
    assert args[args.index("--prompt") + 1] == "shot"
    assert args[args.index("--frames") + 1] == "294"
    assert args.count("--ref") == 2
    assert args[args.index("--seed") + 1] == "11"
    assert args[args.index("--audio") + 1] == "D:/audio/vo.wav:1-2.5"
    loras = [args[i + 1] for i, a in enumerate(args) if a == "--lora"]
    assert loras == ["3dsrx:0.8:fold", "char:0.5:branch"]
    assert args[args.index("--steps") + 1] == "8"
    assert args[args.index("--cfg") + 1] == "2.5"
    assert args[args.index("--sampler") + 1] == "euler"
    assert args[args.index("--window-frames") + 1] == "60"
    assert args[args.index("--window-overlap") + 1] == "8"
    assert args[args.index("--window-rope") + 1] == "local"
    assert args[args.index("--window-blend") + 1] == "auto"
    assert args[args.index("--preset") + 1] == "anyflow2-t2va.txt"
    quants = [args[i + 1] for i, a in enumerate(args) if a == "--quant"]
    assert quants == ["dit=int8", "text=auto"]
    assert args[args.index("--vram-budget") + 1] == "auto"
    assert "--facefix" in args
    assert "--preview" in args and args[args.index("--preview") + 1] == "auto"
    assert args[args.index("-o") + 1] == str(tmp_path / "clip.mp4")
    assert "--fps" not in args and "--output" not in args and "--checkpoint" not in args
    # No shell interpolation: dangerous prompt stays one argv element.
    assert "shot" in args


def test_cli_audio_modes_and_lora_validation():
    base = {"prompt": "x", "frames": 294}
    assert "forced" in TelaCliAdapter().build_command(RenderSpec(**base, audio=AudioMode.FORCED))
    assert "generate" in TelaCliAdapter().build_command(RenderSpec(**base, audio=AudioMode.GENERATE))
    cmd = TelaCliAdapter().build_command(RenderSpec(**base, audio=AudioMode.PATH, audio_path="D:/a.wav"))
    assert cmd[cmd.index("--audio") + 1] == "D:/a.wav"

    bad_lora = TelaCliAdapter(runner=lambda a, e, t: pytest.fail("must not run")).render(
        RenderSpec(**base, lora=(("x", 1.0),), extra={"lora_mode": "nope"})
    )
    assert bad_lora.success is False and bad_lora.error_code == "invalid_request"
    with pytest.raises(TelaError):
        TelaCliAdapter().build_command(RenderSpec(**base, lora=(("x", 1.0),), extra={"lora_mode": "nope"}))


def test_cli_rejects_unsupported_fps():
    spec = RenderSpec(prompt="x", frames=294, fps=30)
    cli = TelaCliAdapter(runner=lambda a, e, t: pytest.fail("must not run"))
    with pytest.raises(EngineRejected):
        cli.build_command(spec)
    res = cli.render(spec)
    assert res.success is False and res.error_code == "unsupported_fps"


def test_preset_is_provenance_and_cli_flag_not_http_payload():
    cli = TelaCliAdapter(executable="tela")
    args = cli.build_command(
        RenderSpec(prompt="x", frames=24, preset="m0-ref2va-pruned-int8.txt")
    )
    assert args[args.index("--preset") + 1] == "m0-ref2va-pruned-int8.txt"
    overridden = cli.build_command(
        RenderSpec(
            prompt="x",
            frames=24,
            preset="m0-ref2va-pruned-int8.txt",
            extra={"preset": "other.txt"},
        )
    )
    assert overridden.count("--preset") == 1
    assert overridden[overridden.index("--preset") + 1] == "other.txt"
    video_payload = build_video_payload(
        RenderSpec(
            prompt="x",
            frames=24,
            preset="m0-ref2va-pruned-int8.txt",
            extra={"preset": "other.txt"},
        )
    )
    assert "preset" not in video_payload
    image_payload = build_image_payload(
        RenderSpec(
            prompt="x",
            frames=1,
            preset="m0-ref2va-pruned-int8.txt",
            extra={"preset": "other.txt"},
        )
    )
    assert "preset" not in image_payload


def test_cli_probe_and_health_parse_doctor_json_even_on_exit_1():
    cli = TelaCliAdapter(runner=lambda a, e, t: (0, json.dumps(DOCTOR_OK), ""))
    cap = cli.probe()
    assert cap.version == "0.5.20" and cap.abi_version == "5"
    assert cap.sync_render is Tri.YES and cap.async_render is Tri.NO
    assert cap.progress is Tri.UNKNOWN and cap.cancel is Tri.UNKNOWN
    assert cap.verified is True and cap.error is None and cap.doctor == DOCTOR_OK

    exiting = TelaCliAdapter(runner=lambda a, e, t: (1, json.dumps(DOCTOR_MISSING), "missing models"))
    cap2 = exiting.probe()
    assert cap2.version == "0.5.20" and cap2.verified is False
    assert set(cap2.missing) == {"text_encoders", "vae", "checkpoint"}
    assert cap2.error and "ok=false" in cap2.error
    assert any("doctor exited 1" in n for n in cap2.notes)

    minimal = TelaCliAdapter(runner=lambda a, e, t: (0, json.dumps({"version": "0.5.20"}), ""))
    cap3 = minimal.probe()
    assert cap3.version == "0.5.20" and cap3.verified is False
    assert any("missing models field" in n for n in cap3.notes)

    garbage = TelaCliAdapter(runner=lambda a, e, t: (0, "garbage", ""))
    assert garbage.probe().error

    health_missing = exiting.health()
    assert health_missing.ok is False and health_missing.status == "unhealthy"
    assert health_missing.detail["ok"] is False and "text_encoders" in (health_missing.error or "")
    assert minimal.health().ok is True and minimal.health().status == "ok"


def test_cli_env_defaults_and_runner_failure():
    seen = {}

    def runner(args, env, timeout):
        seen.update(env)
        return 0, "", ""

    cli = TelaCliAdapter(env={"TELA_MODELS": "D:/m", "TELA_CACHE": "D:/c"}, runner=runner)
    assert cli.render(RenderSpec(prompt="x", frames=294, output_dir="/tmp", output_name="o")).success is True
    assert seen["COMFYUI_MODELS"] == "off"
    assert seen["TELA_MODELS"] == "D:/m" and seen["TELA_CACHE"] == "D:/c"
    assert cli.free().ok is True


# ---------------------------------------------------------------------------
# registry unchanged
# ---------------------------------------------------------------------------
def test_registry_snapshot():
    reg = EngineRegistry(clock=lambda: 100.0)
    good, bad = MockEngine("good"), MockEngine("bad")
    bad.healthy = False
    reg.register("good", good)
    reg.register("bad", bad)
    with pytest.raises(ValueError):
        reg.register("good", good)
    snaps = {d["id"]: d for d in reg.snapshot_dicts(refresh=True)}
    assert snaps["good"]["ok"] and snaps["good"]["capability"]["engine"] == "good"
    assert not snaps["bad"]["ok"] and snaps["bad"]["capability"] is None
    assert reg.ids() == ["bad", "good"] and snaps["good"]["checked_at"] == 100.0
    with pytest.raises(KeyError):
        reg.get("nope")
