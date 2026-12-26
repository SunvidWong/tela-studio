"""Endpoint + workflow-builder tests for ComfyUI video generation (mocked HTTP, no GPU)."""

from __future__ import annotations

import base64
import json
import re
import struct
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.comfyui_video import (
    VideoComfyClient,
    VideoRuntimeConfig,
    build_workflow,
    list_templates,
    load_template,
    resolve_params,
)
from app.comfyui_video.comfyui import REQUIRED_NODES
from app.comfyui_video.service import recover_interrupted_jobs
from app.comfyui_video.template import split_segments, validate_input_image_name
from app.core.auth import provision
from app.core.config import Settings
from app.core.errors import Error
from app.image_api.comfyui import ComfyUIConfig
from app.main import create_app

BASE = "/api/v1"
TOKEN_SCOPES = {
    "reader": ["read"],
    "producer": ["produce", "read"],
    "admin": ["admin", "read"],
}
TEMPLATE_DEFAULTS = load_template("singularityv3")["defaults"]
DEFAULT_UNET = TEMPLATE_DEFAULTS["unet_name"]
DEFAULT_CLIP = TEMPLATE_DEFAULTS["clip_name"]
DEFAULT_VIDEO_VAE = TEMPLATE_DEFAULTS["video_vae"]
DEFAULT_AUDIO_VAE = TEMPLATE_DEFAULTS["audio_vae"]
DEFAULT_UPSCALER = TEMPLATE_DEFAULTS["second_pass_model"]


def png_bytes(width: int = 640, height: int = 360) -> bytes:
    """Build a tiny valid RGB PNG with the requested dimensions."""

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x80\x40\x20" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def object_info_payload() -> dict:
    info: dict = {}
    for node_type in REQUIRED_NODES.values():
        info[node_type] = {"input": {"required": {}}}
    info["UNETLoader"]["input"]["required"]["unet_name"] = [
        [
            DEFAULT_UNET,
            "Minimax-h3_Singularity_ref2va_v3_pruned_int8.safetensors",
            "Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_TurboFusion8s_pruned_int8_convrot.safetensors",
        ]
    ]
    info["CLIPLoader"]["input"]["required"]["clip_name"] = [[DEFAULT_CLIP]]
    info["VAELoader"]["input"]["required"]["vae_name"] = [[DEFAULT_VIDEO_VAE, DEFAULT_AUDIO_VAE]]
    info["UpscaleModelLoader"] = {
        "input": {"required": {"model_name": [[DEFAULT_UPSCALER]]}}
    }
    return info


class FakeVideoComfy:
    """In-memory ComfyUI double for the SingularityV3 video workflow."""

    def __init__(self):
        self.system_stats = {
            "system": {
                "os": "nt",
                "comfyui_version": "0.48.0",
                "python_version": "3.13.12",
                "ram_free": 123456789,
            },
            "devices": [
                {
                    "name": "cuda:0 NVIDIA RTX 6000D",
                    "type": "cuda",
                    "index": 0,
                    "vram_total": 85651,
                    "vram_free": 85000,
                }
            ],
        }
        self.object_info = object_info_payload()
        self.prompts: list[dict] = []
        self.client_ids: dict[str, str] = {}
        self.uploads: list[dict] = []
        self.prompt_counter = 0
        self.history: dict[str, dict] = {}
        self.files: dict[str, bytes] = {}
        self.queue_running: list[str] = []
        self.queue_pending: list[str] = []
        self.queue_error_status: int | None = None
        self.interrupts = 0
        self.interrupt_error_status: int | None = None
        self.interrupt_keeps_running = False
        self.free_calls = 0
        self.free_requests: list[dict] = []
        self.free_sets_free_vram_mb: int | None = None
        self.deleted: list[str] = []
        self.progress_payload: dict | None = None
        self.auto_complete = False
        self.auto_queue_state = "running"
        self.fail_connect = False
        self.submit_error: dict | None = None
        self.submit_hook = None
        self.submit_timeout_before_accept = False
        self.submit_timeout_after_accept = False
        self.history_error: dict | None = None
        self.view_error: int | None = None

    def complete(self, prompt_id: str, *, filename: str | None = None) -> None:
        name = filename or f"SingularityV3_{prompt_id}_00001_.mp4"
        self.files[name] = b"fake-mp4-" + prompt_id.encode()
        self.history[prompt_id] = {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "outputs": {
                "29": {
                    "images": [
                        {"filename": name, "subfolder": "video", "type": "output"}
                    ]
                }
            },
        }
        if prompt_id in self.queue_running:
            self.queue_running.remove(prompt_id)
        if prompt_id in self.queue_pending:
            self.queue_pending.remove(prompt_id)

    def fail_history(self, prompt_id: str, message: str = "CUDA out of memory") -> None:
        self.history[prompt_id] = {
            "status": {
                "status_str": "error",
                "completed": False,
                "messages": [
                    ["execution_error", {"exception_message": message, "node_id": "30"}]
                ],
            },
            "outputs": {},
        }
        if prompt_id in self.queue_running:
            self.queue_running.remove(prompt_id)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.fail_connect:
            raise httpx.ConnectError("connection refused", request=request)
        if path == "/system_stats":
            return httpx.Response(200, json=self.system_stats)
        if path == "/object_info":
            return httpx.Response(200, json=self.object_info)
        if path == "/upload/image" and request.method == "POST":
            self.uploads.append({"len": len(request.content), "content": request.content})
            index = len(self.uploads)
            return httpx.Response(
                200,
                json={
                    "name": f"uploaded_{index}.png",
                    "subfolder": "minimax_h3_timeline_director",
                    "type": "input",
                },
            )
        if path == "/prompt" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            if self.submit_error is not None:
                return httpx.Response(
                    self.submit_error["status"], json=self.submit_error["body"]
                )
            if self.submit_timeout_before_accept:
                raise httpx.ReadTimeout("prompt submit timeout", request=request)
            self.prompt_counter += 1
            prompt_id = f"vpid-{self.prompt_counter}"
            self.prompts.append(payload)
            self.client_ids[prompt_id] = str(payload.get("client_id") or "")
            if self.auto_complete:
                self.complete(prompt_id)
            elif self.auto_queue_state == "running":
                self.queue_running.append(prompt_id)
            elif self.auto_queue_state == "pending":
                self.queue_pending.append(prompt_id)
            if self.submit_timeout_after_accept:
                raise httpx.ReadTimeout("prompt response lost", request=request)
            if self.submit_hook is not None:
                self.submit_hook(prompt_id)
            return httpx.Response(
                200,
                json={
                    "prompt_id": prompt_id,
                    "number": self.prompt_counter,
                    "node_errors": {},
                },
            )
        if path == "/history" and request.method == "GET":
            entries = {}
            for prompt_id, entry in self.history.items():
                entries[prompt_id] = {
                    **entry,
                    "prompt": [
                        0,
                        prompt_id,
                        {},
                        {"client_id": self.client_ids.get(prompt_id)},
                    ],
                }
            return httpx.Response(200, json=entries)
        if path.startswith("/history/"):
            if self.history_error is not None:
                return httpx.Response(
                    self.history_error["status"], json=self.history_error["body"]
                )
            prompt_id = path.rsplit("/", 1)[-1]
            entry = self.history.get(prompt_id)
            return httpx.Response(200, json={prompt_id: entry} if entry else {})
        if path == "/view":
            if self.view_error is not None:
                return httpx.Response(self.view_error, text="missing")
            filename = request.url.params.get("filename", "")
            data = self.files.get(filename)
            if data is None:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, content=data, headers={"Content-Type": "video/mp4"})
        if path == "/queue" and request.method == "GET":
            if self.queue_error_status is not None:
                return httpx.Response(self.queue_error_status, json={"error": "queue failed"})
            return httpx.Response(
                200,
                json={
                    "queue_running": [
                        [0, pid, {}, {"client_id": self.client_ids.get(pid)}]
                        for pid in self.queue_running
                    ],
                    "queue_pending": [
                        [1, pid, {}, {"client_id": self.client_ids.get(pid)}]
                        for pid in self.queue_pending
                    ],
                },
            )
        if path == "/queue" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8") or "{}")
            deleted = [str(item) for item in payload.get("delete", [])]
            self.deleted.extend(deleted)
            self.queue_pending = [pid for pid in self.queue_pending if pid not in deleted]
            self.queue_running = [pid for pid in self.queue_running if pid not in deleted]
            return httpx.Response(200, json={})
        if path == "/interrupt":
            if self.interrupt_error_status is not None:
                return httpx.Response(self.interrupt_error_status, json={"error": "busy"})
            self.interrupts += 1
            if not self.interrupt_keeps_running:
                for pid in list(self.queue_running):
                    self.queue_running.remove(pid)
            return httpx.Response(200, json={})
        if path == "/free" and request.method == "POST":
            self.free_calls += 1
            try:
                payload = json.loads(request.content.decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            self.free_requests.append(payload if isinstance(payload, dict) else {})
            if self.free_sets_free_vram_mb is not None:
                devices = self.system_stats.get("devices") or []
                if devices:
                    devices[0]["vram_free"] = self.free_sets_free_vram_mb
            return httpx.Response(200, json={})
        if path == "/progress" and request.method == "GET":
            if self.progress_payload is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json=self.progress_payload)
        return httpx.Response(404, json={"error": f"unhandled {path}"})


class FakeVideoMedia:
    """Media double: no ffmpeg; writes a tiny placeholder thumbnail."""

    def __init__(self):
        self.probe_result = {
            "width": 1920,
            "height": 1088,
            "fps": 24.0,
            "frame_count": 396,
            "duration_ms": 16500.0,
            "video_duration_ms": 16500.0,
            "audio_duration_ms": 16500.0,
            "has_audio": True,
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_channels": 2,
            "audio_sample_rate": "32000",
        }
        self.probe_calls: list[str] = []
        self.thumbnail_calls: list[dict] = []
        self.fail_probe = False
        self.fail_thumbnail = False

    def probe(self, path):
        self.probe_calls.append(str(path))
        if self.fail_probe:
            raise RuntimeError("ffprobe failed")
        return dict(self.probe_result)

    def thumbnail(self, path, out_path: Path, *, t_seconds: float = 0.5, height: int = 360):
        self.thumbnail_calls.append(
            {"path": str(path), "out": str(out_path), "t_seconds": t_seconds, "height": height}
        )
        if self.fail_thumbnail:
            raise RuntimeError("ffmpeg failed")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(png_bytes(320, 180))
        return out_path


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Settings(data_root=tmp_path))
    tokens: dict[str, str] = {}
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with app.state.db.write() as db:
            for name, scopes in TOKEN_SCOPES.items():
                provision(
                    db,
                    name,
                    scopes,
                    lambda token, name=name: tokens.__setitem__(name, token),
                    rate_limit=100_000,
                    daily_write_limit=100_000,
                )
        fake = FakeVideoComfy()
        media = FakeVideoMedia()
        app.state.comfyui_video_comfy_client = VideoComfyClient(
            ComfyUIConfig(base_url="http://127.0.0.1:8188", poll_timeout=60.0),
            transport=httpx.MockTransport(fake.handler),
        )
        app.state.comfyui_video_media = media
        app.state.comfyui_video_config = VideoRuntimeConfig(
            poll_timeout=60.0,
            vram_mb=66092,
            gpu_index=None,
            lease_ttl_sec=3600,
            min_free_vram_mb=66092,
        )
        yield SimpleNamespace(
            client=client,
            app=app,
            tokens=tokens,
            tmp_path=tmp_path,
            fake=fake,
            media=media,
        )


def auth(ctx, name: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[name]}


def headers(ctx, name: str, key: str | None = None) -> dict[str, str]:
    result = auth(ctx, name)
    if key:
        result["Idempotency-Key"] = key
    return result


def upload_image(ctx, *, name: str = "ref.png", data: bytes | None = None) -> str:
    payload = data if data is not None else png_bytes(640, 360)
    response = ctx.client.post(
        BASE + "/library/uploads",
        json={
            "filename": name,
            "content_type": "image/png",
            "data_base64": base64.b64encode(payload).decode(),
            "tags": ["comfyui-video-ref"],
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def submit_body(ctx, asset_id: str, **overrides) -> dict:
    body = {
        "prompt": "A photorealistic lakeside transformation, cinematic, no text.",
        "seed": 424242,
        "input_image": asset_id,
        "resolution": "landscape_16_9",
        "segment_count": 2,
    }
    body.update(overrides)
    return body


def active_leases(ctx) -> list[dict]:
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM gpu_lease WHERE state='active' ORDER BY created_at"
        ).fetchall()
    return [dict(row) for row in rows]


def test_status_resources_gpu_and_lease_policy(ctx):
    assert ctx.client.get(BASE + "/comfyui-video/status").status_code == 401
    response = ctx.client.get(BASE + "/comfyui-video/status", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["available"] is True and data["ok"] is True
    assert data["base_url"] == "http://127.0.0.1:8188"
    assert data["server"]["comfyui_version"] == "0.48.0"
    assert data["gpu"]["total_vram_mb"] == 85651
    assert data["gpu"]["free_vram_mb"] == 85000
    assert data["gpu"]["device_count"] == 1
    resources = data["resources"]
    assert resources["node_count"] == 9
    assert all(resources["nodes"].values())
    assert resources["missing_nodes"] == []
    assert DEFAULT_UNET in resources["models"]["unets"]
    assert resources["models"]["defaults"]["unet"]["available"] is True
    assert resources["models"]["defaults"]["clip"]["available"] is True
    assert resources["models"]["defaults"]["video_vae"]["available"] is True
    assert resources["models"]["defaults"]["audio_vae"]["available"] is True
    assert resources["models"]["defaults"]["second_pass_model"]["available"] is True
    policy = data["lease_policy"]
    assert policy["strategy"] == "submit_only"
    assert policy["auto_start_comfyui"] is False
    assert policy["auto_stop_comfyui"] is False
    assert policy["vram_mb"] == 66092
    assert data["template"] == "singularityv3"
    assert data["defaults"]["second_pass_high_steps"] == 2
    assert "ffmpeg" in data["prerequisites"]
    assert "path" not in data["prerequisites"]["ffmpeg"]
    assert "path" not in data["prerequisites"]["ffprobe"]
    assert any(item["id"] == "singularityv3" for item in data["templates"])

    # unreachable ComfyUI still returns 200 with available=false + structured error
    ctx.fake.fail_connect = True
    down = ctx.client.get(BASE + "/comfyui-video/status", headers=auth(ctx, "reader"))
    assert down.status_code == 200
    body = down.json()
    assert body["available"] is False and body["ok"] is False
    assert body["error"]["code"] == "comfyui_unavailable"
    ctx.fake.fail_connect = False

    templates = ctx.client.get(BASE + "/comfyui-video/templates", headers=auth(ctx, "reader"))
    assert templates.status_code == 200
    payload = templates.json()
    assert payload["count"] >= 1
    item = next(entry for entry in payload["templates"] if entry["id"] == "singularityv3")
    assert item["node_count"] == 9
    assert item["defaults"]["segments"] == [
        {"start_frame": 0, "end_frame": 192},
        {"start_frame": 187, "end_frame": 396},
    ]
    assert item["nodes"]["11"]["class_type"] == "MiniMaxH3TimelinePlanner"


def test_zero_free_vram_is_preserved_and_blocks_submission(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.system_stats["devices"][0].update(vram_free=0, torch_vram_free=0)
    status = ctx.client.get(BASE + "/comfyui-video/status", headers=auth(ctx, "reader"))
    assert status.status_code == 200
    assert status.json()["gpu"]["free_vram_mb"] == 0
    blocked = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=8),
        headers=auth(ctx, "producer"),
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "gpu_busy"
    assert blocked.json()["details"]["reason"] == "insufficient_free_vram"
    assert blocked.json()["details"]["free_vram_mb"] == 0
    assert active_leases(ctx) == []
    assert ctx.fake.prompts == []
    assert ctx.fake.free_calls == 1  # tried /free once before rejecting


def test_low_vram_triggers_free_and_retries_before_submit(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.system_stats["devices"][0]["vram_free"] = 12000
    ctx.fake.free_sets_free_vram_mb = 85000
    response = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=10),
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "submitted"
    assert ctx.fake.free_calls == 1
    assert ctx.fake.free_requests[0] == {"unload_models": True, "free_memory": True}
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{response.json()['id']}/cancel",
        headers=auth(ctx, "producer"),
    )


def test_free_vram_guard_uses_configured_gpu_index(ctx, monkeypatch):
    monkeypatch.setenv("TELA_GPU_INDICES", "0,1")
    asset_id = upload_image(ctx)
    ctx.fake.system_stats["devices"] = [
        {"name": "RTX 6000D", "type": "cuda", "index": 0, "vram_total": 85651, "vram_free": 85000},
        {"name": "RTX 4090", "type": "cuda", "index": 1, "vram_total": 24576, "vram_free": 10000},
    ]
    ctx.app.state.comfyui_video_config = VideoRuntimeConfig(
        poll_timeout=60.0,
        vram_mb=66092,
        gpu_index=1,
        lease_ttl_sec=3600,
        min_free_vram_mb=66092,
    )
    status = ctx.client.get(BASE + "/comfyui-video/status", headers=auth(ctx, "reader"))
    assert status.status_code == 200
    assert status.json()["gpu"]["index"] == 1
    assert status.json()["gpu"]["free_vram_mb"] == 10000
    blocked = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=11),
        headers=auth(ctx, "producer"),
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["details"]["free_vram_mb"] == 10000
    assert active_leases(ctx) == []


def test_device_vram_units_inferred_from_total_for_small_byte_free(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.system_stats["devices"][0] = {
        "name": "cuda:0 NVIDIA RTX 6000D",
        "type": "cuda",
        "index": 0,
        "vram_total": 85700 * 1024 * 1024,
        "vram_free": 524288,  # 512 KiB in bytes, must not be read as 524288 MiB
    }
    status = ctx.client.get(BASE + "/comfyui-video/status", headers=auth(ctx, "reader"))
    assert status.status_code == 200
    gpu = status.json()["gpu"]
    assert gpu["total_vram_mb"] == 85700
    assert gpu["free_vram_mb"] == 0
    blocked = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=9),
        headers=auth(ctx, "producer"),
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["details"]["reason"] == "insufficient_free_vram"
    assert blocked.json()["details"]["free_vram_mb"] == 0
    assert active_leases(ctx) == []
    assert ctx.fake.prompts == []


def test_workflow_template_and_builder(tmp_path, monkeypatch):
    template = load_template("singularityv3")
    assert sorted(template["workflow"]) == ["1", "11", "13", "2", "29", "3", "30", "8", "9"]
    assert template["defaults"]["second_pass_high_steps"] == 2
    assert template["defaults"]["second_pass_model"] == "minimax_h3_latent_upscaler_3d_bf16.safetensors"
    assert template["defaults"]["segments"] == [
        {"start_frame": 0, "end_frame": 192},
        {"start_frame": 187, "end_frame": 396},
    ]

    from app.comfyui_video.schemas import VideoGenerateRequest

    body = VideoGenerateRequest(
        prompt="first prompt",
        segment_prompts=["segment one prompt", "segment two prompt"],
        seed=42,
        input_image_name="minimax_h3_timeline_director/ref.png",
        input_image_width=1672,
        input_image_height=941,
    )
    params = resolve_params(template, body)
    assert params["width"] == 1920 and params["height"] == 1088
    assert params["segments"] == [
        {"start_frame": 0, "end_frame": 192},
        {"start_frame": 187, "end_frame": 396},
    ]
    assert params["duration_seconds"] == 16.5
    assert params["generation_seconds"] == pytest.approx(8.7083333333)
    workflow = build_workflow(
        template,
        params,
        input_image={
            "id": "img_ref_1",
            "file": "minimax_h3_timeline_director/ref.png",
            "name": "ref.png",
            "width": 1672,
            "height": 941,
        },
    )
    assert len(workflow) == 9
    assert workflow["1"]["class_type"] == "UNETLoader"
    assert workflow["1"]["inputs"]["unet_name"] == DEFAULT_UNET
    assert workflow["2"]["inputs"]["clip_name"] == DEFAULT_CLIP
    assert workflow["3"]["inputs"]["vae_name"] == DEFAULT_VIDEO_VAE
    assert workflow["8"]["inputs"]["vae_name"] == DEFAULT_AUDIO_VAE
    assert workflow["9"]["inputs"]["steps"] == 8
    assert workflow["9"]["inputs"]["denoise"] == 1.0
    assert workflow["13"]["inputs"]["sampler_name"] == "euler"
    assert workflow["30"]["inputs"]["seed"] == 42
    assert workflow["30"]["inputs"]["finite_plan"] == ["11", 2]
    assert workflow["30"]["inputs"]["continue_audio_latent"] is True
    assert workflow["30"]["inputs"]["ref_image_size"] == "match"
    assert workflow["29"]["class_type"] == "SaveVideo"
    assert workflow["29"]["inputs"]["format"] == "mp4"
    assert workflow["11"]["inputs"]["width"] == 1920
    assert workflow["11"]["inputs"]["height"] == 1088
    assert workflow["11"]["inputs"]["generation_seconds"] == pytest.approx(8.7083333333)

    timeline = json.loads(workflow["11"]["inputs"]["timeline_data"])
    assert timeline["version"] == 10
    assert timeline["fps"] == 24
    assert timeline["secondPass"] is True
    assert timeline["secondPassHighSteps"] == 2
    assert timeline["secondPassModel"] == "minimax_h3_latent_upscaler_3d_bf16.safetensors"
    assert timeline["videoAudioEnabled"] is True
    assert timeline["selection"]["start"] == pytest.approx(187 / 24)
    assert timeline["selection"]["duration"] == pytest.approx(209 / 24)
    assert timeline["images"][0]["file"] == "minimax_h3_timeline_director/ref.png"
    assert timeline["images"][0]["width"] == 1672
    segments = timeline["segmentConfig"]["segments"]
    assert timeline["segmentConfig"]["count"] == 2
    assert [(seg["startFrame"], seg["endFrame"]) for seg in segments] == [(0, 192), (187, 396)]
    assert [seg["prompt"] for seg in segments] == ["segment one prompt", "segment two prompt"]
    assert segments[0]["images"] == ["img_ref_1"]

    # explicit custom resolution + single/3-segment layouts
    assert split_segments(396, 1, 5) == [{"start_frame": 0, "end_frame": 396}]
    three = split_segments(396, 3, 5)
    assert len(three) == 3
    assert three[0]["start_frame"] == 0 and three[-1]["end_frame"] == 396
    assert three[1]["start_frame"] < three[0]["end_frame"]
    one_body = VideoGenerateRequest(
        prompt="one segment",
        segment_count=1,
        width=1080,
        height=1919,
        input_image_name="ref.png",
        input_image_width=64,
        input_image_height=64,
        second_pass=False,
    )
    one_params = resolve_params(template, one_body)
    assert one_params["width"] == 1088 and one_params["height"] == 1920
    assert one_params["segments"] == [{"start_frame": 0, "end_frame": 396}]
    one_wf = build_workflow(
        template,
        one_params,
        input_image={"file": "ref.png", "name": "ref.png", "width": 64, "height": 64},
    )
    one_timeline = json.loads(one_wf["11"]["inputs"]["timeline_data"])
    assert one_timeline["segmentConfig"]["count"] == 1
    assert one_timeline["secondPass"] is False

    # Explicit overlap_frames overrides must change the default two-segment layout too.
    no_overlap_body = VideoGenerateRequest(
        prompt="no overlap",
        segment_count=2,
        overlap_frames=0,
        input_image_name="ref.png",
    )
    no_overlap = resolve_params(template, no_overlap_body)
    assert no_overlap["overlap_frames"] == 0
    assert no_overlap["segments"] == [
        {"start_frame": 0, "end_frame": 198},
        {"start_frame": 198, "end_frame": 396},
    ]
    wide_overlap_body = VideoGenerateRequest(
        prompt="wide overlap",
        segment_count=2,
        overlap_frames=30,
        input_image_name="ref.png",
    )
    wide_overlap = resolve_params(template, wide_overlap_body)
    assert wide_overlap["overlap_frames"] == 30
    assert wide_overlap["segments"] == [
        {"start_frame": 0, "end_frame": 198},
        {"start_frame": 168, "end_frame": 396},
    ]
    assert wide_overlap["segments"][0]["end_frame"] - wide_overlap["segments"][1]["start_frame"] == 30
    wide_wf = build_workflow(
        template,
        wide_overlap,
        input_image={"file": "ref.png", "name": "ref.png", "width": 64, "height": 64},
    )
    wide_timeline = json.loads(wide_wf["11"]["inputs"]["timeline_data"])
    assert [
        (seg["startFrame"], seg["endFrame"])
        for seg in wide_timeline["segmentConfig"]["segments"]
    ] == [(0, 198), (168, 396)]

    with pytest.raises(Exception):
        VideoGenerateRequest(prompt="x", width=1920)
    bad_body = VideoGenerateRequest(
        prompt="x", segment_prompts=["only one", "too many", "nope"], segment_count=2
    )
    with pytest.raises(Error) as excinfo:
        resolve_params(template, bad_body)
    assert excinfo.value.code == "invalid_input"

    # data-root override must win for both listing and loading (same precedence)
    base_file = Path(__file__).resolve().parents[2] / "config" / "video-workflows" / "singularityv3.json"
    override = json.loads(base_file.read_text(encoding="utf-8"))
    override["defaults"]["unet_name"] = "DataRootOverride.safetensors"
    target_dir = tmp_path / "config" / "video-workflows"
    target_dir.mkdir(parents=True)
    (target_dir / "singularityv3.json").write_text(json.dumps(override), encoding="utf-8")
    loaded = load_template("singularityv3", tmp_path)
    assert loaded["defaults"]["unet_name"] == "DataRootOverride.safetensors"
    listed = next(item for item in list_templates(tmp_path) if item["id"] == "singularityv3")
    assert listed["defaults"]["unet_name"] == "DataRootOverride.safetensors"

    # TELA_VIDEO_WORKFLOW_DIR has the highest precedence (overrides data_root).
    env_dir = tmp_path / "env-workflows"
    env_dir.mkdir()
    env_override = json.loads(base_file.read_text(encoding="utf-8"))
    env_override["defaults"]["unet_name"] = "EnvOverride.safetensors"
    (env_dir / "singularityv3.json").write_text(json.dumps(env_override), encoding="utf-8")
    monkeypatch.setenv("TELA_VIDEO_WORKFLOW_DIR", str(env_dir))
    assert load_template("singularityv3", tmp_path)["defaults"]["unet_name"] == "EnvOverride.safetensors"
    listed_env = next(
        item for item in list_templates(tmp_path) if item["id"] == "singularityv3"
    )
    assert listed_env["defaults"]["unet_name"] == "EnvOverride.safetensors"


def test_submit_progress_complete_assets_and_history(ctx):
    asset_id = upload_image(ctx)
    response = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id),
        headers=headers(ctx, "producer", "video-1"),
    )
    assert response.status_code == 202, response.text
    job = response.json()
    job_id = job["id"]
    assert job_id.startswith("cvid_")
    assert job["status"] == "submitted"
    assert job["comfy_prompt_id"] == "vpid-1"
    assert job["seed"] == 424242
    assert job["width"] == 1920 and job["height"] == 1088
    assert job["segments"] == 2 and job["duration_seconds"] == 16.5
    assert job["model"] == DEFAULT_UNET
    assert job["second_pass_high_steps"] == 2
    assert job["workflow_node_count"] == 9
    assert job["output"] is None
    assert job["gpu_lease_id"].startswith("gl_")

    # reference image uploaded into TimelineDirector input subfolder, prompt uses returned load_name
    assert len(ctx.fake.uploads) == 1
    posted = ctx.fake.prompts[0]["prompt"]
    timeline = json.loads(posted["11"]["inputs"]["timeline_data"])
    assert timeline["images"][0]["file"] == "minimax_h3_timeline_director/uploaded_1.png"
    assert timeline["images"][0]["width"] == 640
    assert timeline["images"][0]["height"] == 360
    assert posted["30"]["inputs"]["seed"] == 424242
    assert posted["29"]["inputs"]["filename_prefix"] == "video/SingularityV3"

    leases = active_leases(ctx)
    assert len(leases) == 1
    token = leases[0]["lease_token"]
    assert token and token != job["gpu_lease_id"]
    assert token not in response.text

    # poll before completion: /progress + /queue info drives progress payload
    ctx.fake.progress_payload = {
        "prompt_id": "vpid-1",
        "value": 2,
        "max": 8,
        "node": "30",
    }
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    running = poll.json()
    assert running["status"] == "running"
    assert running["progress"]["percent"] == 25.0
    assert running["progress"]["value"] == 2 and running["progress"]["max"] == 8
    assert running["progress"]["queue_state"] == "running"
    assert running["progress"]["node"] == "30"
    assert running["output"] is None

    # /progress alias endpoint returns the same shape
    alias = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job_id}/progress", headers=auth(ctx, "reader")
    )
    assert alias.status_code == 200 and alias.json()["id"] == job_id

    # complete in ComfyUI -> job downloads mp4, probes, stores video + thumbnail assets
    ctx.fake.complete("vpid-1")
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    finished = done.json()
    assert finished["status"] == "completed", finished
    assert finished["duration_ms"] is not None and finished["duration_ms"] >= 0
    output = finished["output"]
    assert output["asset_id"].startswith("vid_")
    assert output["content_type"] == "video/mp4"
    assert output["path"] == output["mp4_path"]
    assert output["path"].startswith("library/videos/comfyui_video/")
    assert output["content_url"] == f"/api/v1/library/assets/{output['asset_id']}/content"
    assert output["thumbnail_asset_id"].startswith("vthumb_")
    assert output["thumbnail_url"].endswith("/content")
    assert output["thumbnail_path"].startswith("library/images/comfyui_video/")
    assert output["width"] == 1920 and output["height"] == 1088
    assert output["fps"] == 24.0 and output["frame_count"] == 396
    assert output["has_audio"] is True
    assert output["comfy_filename"] == "SingularityV3_vpid-1_00001_.mp4"
    assert finished["params"]["prompts"] == [submit_body(ctx, asset_id)["prompt"]] * 2
    assert finished["params"]["segments"] == [
        {"start_frame": 0, "end_frame": 192},
        {"start_frame": 187, "end_frame": 396},
    ]
    assert token not in done.text
    assert finished["gpu_lease_id"] == job["gpu_lease_id"]
    assert len(ctx.media.probe_calls) == 1
    assert len(ctx.media.thumbnail_calls) == 1

    # lease released on completion
    assert active_leases(ctx) == []

    # video content + thumbnail content served through library endpoints
    video_resp = ctx.client.get(output["content_url"], headers=auth(ctx, "reader"))
    assert video_resp.status_code == 200
    assert video_resp.headers["content-type"].startswith("video/mp4")
    assert video_resp.content == b"fake-mp4-vpid-1"
    thumb_resp = ctx.client.get(output["thumbnail_url"], headers=auth(ctx, "reader"))
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["content-type"].startswith("image/png")
    assert thumb_resp.content.startswith(b"\x89PNG")

    asset = ctx.client.get(
        BASE + f"/library/assets/{output['asset_id']}", headers=auth(ctx, "reader")
    )
    assert asset.status_code == 200, asset.text
    asset_data = asset.json()
    assert asset_data["kind"] == "video"
    assert asset_data["source"] == "comfyui_video"
    assert asset_data["license_status"] == "unverified"
    meta = asset_data["metadata"]
    assert meta["job_id"] == job_id
    assert meta["comfy_prompt_id"] == "vpid-1"
    assert meta["seed"] == 424242
    assert meta["unet_name"] == DEFAULT_UNET
    assert meta["second_pass"] is True
    assert meta["second_pass_high_steps"] == 2
    assert meta["params"]["segment_count"] == 2
    thumb_asset = ctx.client.get(
        BASE + f"/library/assets/{output['thumbnail_asset_id']}", headers=auth(ctx, "reader")
    )
    assert thumb_asset.status_code == 200
    assert thumb_asset.json()["kind"] == "image"
    assert thumb_asset.json()["source"] == "comfyui_video_thumb"

    # history: includes mp4 path, thumbnail URL and params; omits workflow graph
    hist = ctx.client.get(BASE + "/comfyui-video/history", headers=auth(ctx, "reader"))
    assert hist.status_code == 200, hist.text
    history = hist.json()
    assert history["count"] == 1
    item = history["jobs"][0]
    assert item["id"] == job_id and item["status"] == "completed"
    assert item["output"]["mp4_path"] == output["path"]
    assert item["output"]["thumbnail_url"] == output["thumbnail_url"]
    assert item["params"]["seed"] == 424242
    assert "workflow_api" not in item
    assert "workflow_api" in done.json()
    filtered = ctx.client.get(
        BASE + "/comfyui-video/history",
        params={"status": "failed"},
        headers=auth(ctx, "reader"),
    )
    assert filtered.json()["count"] == 0
    assert (
        ctx.client.get(
            BASE + "/comfyui-video/history",
            params={"status": "bogus"},
            headers=auth(ctx, "reader"),
        ).status_code
        == 422
    )
    assert ctx.client.get(BASE + "/comfyui-video/history").status_code == 401


def test_free_memory_called_before_lease_release_on_complete_and_cancel(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=14),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.complete(job["comfy_prompt_id"])
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert ctx.fake.free_calls >= 1
    assert ctx.fake.free_requests[-1] == {"unload_models": True, "free_memory": True}
    assert active_leases(ctx) == []

    cancel_job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=15),
        headers=auth(ctx, "producer"),
    ).json()
    before_cancel = ctx.fake.free_calls
    cancelled = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{cancel_job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert ctx.fake.free_calls == before_cancel + 1
    assert active_leases(ctx) == []

    # The /free hook can be disabled by env/state override.
    ctx.app.state.comfyui_video_free_on_release = False
    disabled_job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=16),
        headers=auth(ctx, "producer"),
    ).json()
    before_disabled = ctx.fake.free_calls
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{disabled_job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert ctx.fake.free_calls == before_disabled


def test_progress_falls_back_to_queue_when_progress_endpoint_missing(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=7),
        headers=auth(ctx, "producer"),
    ).json()
    assert ctx.fake.progress_payload is None
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    data = poll.json()
    assert data["status"] == "running"
    assert data["progress"]["queue_state"] == "running"
    assert data["progress"]["percent"] is None

    # pending prompt keeps submitted status but reports queue position
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending[:] = ["vpid-1"]
    poll2 = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    # already running -> stays running, progress still reports pending queue state
    assert poll2.status_code == 200
    assert poll2.json()["progress"]["queue_state"] == "pending"
    assert poll2.json()["progress"]["position"] == 0
    ctx.client.post(BASE + f"/comfyui-video/jobs/{job['id']}/cancel", headers=auth(ctx, "producer"))


def test_cancel_running_interrupts_and_pending_deletes_queue(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=11),
        headers=auth(ctx, "producer"),
    ).json()
    cancelled = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"]["code"] == "cancelled"
    assert body["error"]["details"]["method"] == "interrupt"
    assert body["error"]["details"]["prompt_id"] == "vpid-1"
    assert body["error"]["details"]["cancelled_by"] == "producer"
    assert ctx.fake.interrupts == 1
    assert active_leases(ctx) == []

    # repeated cancel is idempotent
    again = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert again.status_code == 200 and again.json()["status"] == "cancelled"

    # pending prompt is deleted from queue, not interrupted
    ctx.fake.auto_queue_state = "pending"
    pending_job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=12),
        headers=auth(ctx, "producer"),
    ).json()
    pending_cancel = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{pending_job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending_cancel.status_code == 200
    details = pending_cancel.json()["error"]["details"]
    assert details["method"] == "queue_delete"
    assert details["prompt_id"] == "vpid-2"
    assert "vpid-2" in ctx.fake.deleted
    assert ctx.fake.interrupts == 1
    assert active_leases(ctx) == []

    # completed job cannot be cancelled
    ctx.fake.auto_queue_state = "running"
    complete_job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=13),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.complete(complete_job["comfy_prompt_id"])
    ctx.client.get(BASE + f"/comfyui-video/jobs/{complete_job['id']}", headers=auth(ctx, "reader"))
    blocked = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{complete_job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert blocked.status_code == 409 and blocked.json()["code"] == "job_not_cancellable"


def test_auth_idempotency_validation_and_gpu_lease_gate(ctx):
    asset_id = upload_image(ctx)
    body = submit_body(ctx, asset_id)
    assert ctx.client.post(BASE + "/comfyui-video/jobs", json=body).status_code == 401
    assert (
        ctx.client.post(
            BASE + "/comfyui-video/jobs", json=body, headers=auth(ctx, "reader")
        ).status_code
        == 403
    )
    first = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=body,
        headers=headers(ctx, "producer", "same-video-key"),
    )
    assert first.status_code == 202, first.text
    replay = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=body,
        headers=headers(ctx, "producer", "same-video-key"),
    )
    assert replay.status_code == 202 and replay.json()["id"] == first.json()["id"]
    assert len(ctx.fake.prompts) == 1
    conflict = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json={**body, "seed": 99},
        headers=headers(ctx, "producer", "same-video-key"),
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"

    # active video job holds the ~66 GB lease -> a second job is gpu_busy (409)
    second = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=2),
        headers=headers(ctx, "producer", "second-job"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "gpu_busy"
    assert len(ctx.fake.prompts) == 1
    assert len(active_leases(ctx)) == 1

    # release the active job lease and verify a Tela render lease blocks submission
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{first.json()['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert active_leases(ctx) == []
    render_lease = ctx.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP01",
            "vram_mb": 14336,
            "mode": "shared",
            "preemptible": True,
            "ttl_sec": 120,
        },
        headers=auth(ctx, "producer"),
    )
    assert render_lease.status_code == 201, render_lease.text
    blocked = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=3),
        headers=auth(ctx, "producer"),
    )
    assert blocked.status_code == 409 and blocked.json()["code"] == "gpu_busy"
    ctx.client.delete(
        BASE + f"/gpu/leases/{render_lease.json()['id']}", headers=auth(ctx, "producer")
    )

    # free-VRAM guard rejects when another process (e.g. daily routine) uses the GPU
    ctx.fake.system_stats["devices"][0]["vram_free"] = 12000
    low_vram = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=4),
        headers=auth(ctx, "producer"),
    )
    assert low_vram.status_code == 409
    assert low_vram.json()["details"]["reason"] == "insufficient_free_vram"
    assert len(ctx.fake.prompts) == 1
    assert active_leases(ctx) == []
    ctx.fake.system_stats["devices"][0]["vram_free"] = 85000

    # ComfyUI queue not empty -> comfyui_busy without submitting
    ctx.fake.queue_pending[:] = ["someone-else"]
    busy = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=5),
        headers=auth(ctx, "producer"),
    )
    assert busy.status_code == 409 and busy.json()["code"] == "comfyui_busy"
    ctx.fake.queue_pending.clear()

    # validation errors
    missing_prompt = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json={"input_image": asset_id},
        headers=auth(ctx, "producer"),
    )
    assert missing_prompt.status_code == 422
    mismatch = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(
            ctx, asset_id, segment_prompts=["one", "two", "three"], segment_count=2
        ),
        headers=auth(ctx, "producer"),
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["details"]["reason"] == "segment_prompt_count_mismatch"
    no_image = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json={"prompt": "no input image"},
        headers=auth(ctx, "producer"),
    )
    assert no_image.status_code == 422
    bad_prefix = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, filename_prefix="../escape"),
        headers=auth(ctx, "producer"),
    )
    assert bad_prefix.status_code == 422
    missing_asset = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, "asset_missing"),
        headers=auth(ctx, "producer"),
    )
    assert missing_asset.status_code == 404
    extra_field = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json={**submit_body(ctx, asset_id), "unknown": True},
        headers=auth(ctx, "producer"),
    )
    assert extra_field.status_code == 422
    unknown_template = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, template="nope"),
        headers=auth(ctx, "producer"),
    )
    assert unknown_template.status_code == 404


def test_submit_failure_and_workflow_failure_release_lease(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.submit_error = {
        "status": 400,
        "body": {
            "error": {"message": "Prompt outputs failed validation"},
            "node_errors": {"30": {"errors": ["bad seed"]}},
        },
    }
    failed = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id),
        headers=headers(ctx, "producer", "retry-key"),
    )
    assert failed.status_code == 502, failed.text
    payload = failed.json()
    assert payload["code"] == "comfyui_workflow_error"
    assert payload["details"]["job_id"].startswith("cvid_")
    assert active_leases(ctx) == []
    # submit failure is not cached by idempotency: same key can retry
    ctx.fake.submit_error = None
    retry = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id),
        headers=headers(ctx, "producer", "retry-key"),
    )
    assert retry.status_code == 202, retry.text
    job_id = retry.json()["id"]
    assert len(active_leases(ctx)) == 1

    # ComfyUI execution OOM -> job failed with a dedicated code + lease released
    ctx.fake.fail_history("vpid-1", "CUDA out of memory. Tried to allocate 4.00 GiB")
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    failed_job = poll.json()
    assert failed_job["status"] == "failed"
    assert failed_job["error"]["code"] == "comfyui_out_of_memory"
    assert failed_job["error"]["details"]["prompt_id"] == "vpid-1"
    assert active_leases(ctx) == []


def test_unknown_submit_outcome_retains_lease_and_reconciles_accepted_prompt(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.submit_timeout_after_accept = True
    response = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=71),
        headers=headers(ctx, "producer", "unknown-accepted"),
    )
    assert response.status_code == 202, response.text
    pending = response.json()
    job_id = pending["id"]
    assert pending["status"] == "queued"
    assert pending["comfy_prompt_id"] is None
    assert pending["progress"]["stage"] == "submit_unknown"
    assert pending["error"] is None
    assert len(ctx.fake.prompts) == 1
    submitted_client_id = ctx.fake.prompts[0]["client_id"]
    assert submitted_client_id == f"tela-video-{job_id}"
    assert len(active_leases(ctx)) == 1

    # A failed /queue probe must not be mistaken for "prompt absent".
    ctx.fake.queue_error_status = 500
    probe_failed = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader")
    )
    assert probe_failed.status_code == 200, probe_failed.text
    still_pending = probe_failed.json()
    assert still_pending["status"] == "queued"
    assert still_pending["progress"]["stage"] == "submit_unknown"
    assert still_pending["error"] is None
    assert len(active_leases(ctx)) == 1
    ctx.fake.queue_error_status = None

    # A restart while the submit outcome is still unknown preserves the job for reconciliation
    # and restores the in-memory GPU reservation before any poll.
    ctx.app.state.generation.gpu_manager.active.clear()
    with ctx.app.state.db.write() as db:
        assert recover_interrupted_jobs(db, state=ctx.app.state) == 0
    with ctx.app.state.db.connect() as db:
        preserved = db.execute(
            "SELECT status,result_json,progress_json FROM comfyui_video_job WHERE id=?",
            (job_id,),
        ).fetchone()
    assert preserved["status"] == "queued"
    assert json.loads(preserved["progress_json"])["stage"] == "recovering"
    assert json.loads(preserved["result_json"])["submit_pending"] is True
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # same idempotency key replay must not submit a second prompt
    replay = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=71),
        headers=headers(ctx, "producer", "unknown-accepted"),
    )
    assert replay.status_code == 202 and replay.json()["id"] == job_id
    assert len(ctx.fake.prompts) == 1

    ctx.fake.submit_timeout_after_accept = False
    # reconciliation finds our client_id in /queue: prompt id persisted, lease still held
    recovered = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert recovered.status_code == 200, recovered.text
    body = recovered.json()
    assert body["status"] == "submitted"
    assert body["comfy_prompt_id"] == "vpid-1"
    assert body["result"]["submit_recovered"] is True
    assert body["result"]["prompt_location"] == "queue_running"
    assert len(active_leases(ctx)) == 1

    ctx.fake.complete("vpid-1")
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    assert done.json()["output"] is not None
    assert active_leases(ctx) == []


def test_unknown_submit_outcome_not_found_fails_frees_lease_and_idempotency(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.submit_timeout_before_accept = True
    response = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=72),
        headers=headers(ctx, "producer", "unknown-dropped"),
    )
    assert response.status_code == 202, response.text
    pending = response.json()
    job_id = pending["id"]
    assert pending["progress"]["stage"] == "submit_unknown"
    assert len(active_leases(ctx)) == 1
    assert ctx.fake.prompts == []

    ctx.fake.submit_timeout_before_accept = False
    reconciled = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert reconciled.status_code == 200, reconciled.text
    failed = reconciled.json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "comfyui_submit_unknown"
    assert failed["error"]["details"]["reconciled"] == "not_found"
    assert active_leases(ctx) == []

    # idempotency key was released so the same request can be retried safely
    retry = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=72),
        headers=headers(ctx, "producer", "unknown-dropped"),
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["id"] != job_id
    assert retry.json()["status"] == "submitted"
    assert len(ctx.fake.prompts) == 1
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{retry.json()['id']}/cancel",
        headers=auth(ctx, "producer"),
    )


def test_submit_intent_is_persisted_before_post_prompt(ctx):
    asset_id = upload_image(ctx)
    started = threading.Event()
    release = threading.Event()

    def hook(_prompt_id: str) -> None:
        started.set()
        release.wait(5)

    ctx.fake.submit_hook = hook
    result: dict = {}

    def do_submit() -> None:
        response = ctx.client.post(
            BASE + "/comfyui-video/jobs",
            json=submit_body(ctx, asset_id, seed=73),
            headers=auth(ctx, "producer"),
        )
        result["status"] = response.status_code
        result["body"] = response.json()

    thread = threading.Thread(target=do_submit)
    thread.start()
    assert started.wait(5), "submit hook was not reached"
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT id,status,comfy_prompt_id,result_json,progress_json "
            "FROM comfyui_video_job ORDER BY created_at DESC, id DESC LIMIT 1"
        ).fetchone()
    job_id = row["id"]
    assert row["status"] == "queued"
    assert row["comfy_prompt_id"] is None
    intent = json.loads(row["result_json"])
    assert intent["submit_pending"] is True
    assert intent["submit_client_id"] == f"tela-video-{job_id}"
    assert json.loads(row["progress_json"])["stage"] == "submitting"

    release.set()
    thread.join(5)
    assert result["status"] == 202, result
    submitted = result["body"]
    assert submitted["status"] == "submitted"
    assert submitted["comfy_prompt_id"] == "vpid-1"
    assert submitted["result"].get("submit_pending") is False or "submit_pending" not in submitted["result"]
    ctx.fake.submit_hook = None
    ctx.fake.complete("vpid-1")
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert done.status_code == 200 and done.json()["status"] == "completed"


def test_timeout_marks_failed_cancels_prompt_and_releases_lease(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=21),
        headers=auth(ctx, "producer"),
    ).json()
    assert len(active_leases(ctx)) == 1
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    time.sleep(0.08)
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "comfyui_timeout"
    assert ctx.fake.interrupts == 1
    assert active_leases(ctx) == []


def test_timeout_with_unconfirmed_cancel_retains_lease_until_prompt_stops(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=22),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    ctx.fake.interrupt_error_status = 500
    time.sleep(0.08)
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    pending = poll.json()
    assert pending["status"] not in ("completed", "failed", "cancelled")
    assert pending["error"] is None
    assert pending["progress"]["stage"] == "timeout_pending_cancel"
    assert pending["progress"]["cancel"]["method"] == "interrupt_failed"
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # Next poll retries cancellation; once /interrupt succeeds, timeout fails and lease releases
    ctx.fake.interrupt_error_status = None
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    failed = done.json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "comfyui_timeout"
    assert failed["error"]["details"]["cancel"]["method"] == "interrupt"
    assert active_leases(ctx) == []
    assert ctx.app.state.generation.gpu_manager.active == {}


def test_cancel_failure_keeps_job_pending_and_retains_gpu_lease_until_confirmed(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=41),
        headers=auth(ctx, "producer"),
    ).json()
    assert len(active_leases(ctx)) == 1

    # /interrupt rejected -> cancellation is NOT confirmed; job stays active and lease retained
    ctx.fake.interrupt_error_status = 500
    pending = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["status"] in ("submitted", "running")
    assert body["cancel_requested"] is True
    assert body["progress"]["stage"] == "cancelling"
    assert body["progress"]["cancel"]["method"] == "interrupt_failed"
    assert body["error"] is None
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # next poll retries the cancel; once /interrupt succeeds the job terminalizes + releases lease
    ctx.fake.interrupt_error_status = None
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    cancelled = done.json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"]["code"] == "cancelled"
    assert cancelled["error"]["details"]["method"] == "interrupt"
    assert active_leases(ctx) == []
    assert ctx.app.state.generation.gpu_manager.active == {}

    # ComfyUI unreachable during cancel -> also pending + lease retained; recovered poll confirms
    job2 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=42),
        headers=auth(ctx, "producer"),
    ).json()
    assert len(active_leases(ctx)) == 1
    ctx.fake.fail_connect = True
    pending2 = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job2['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending2.status_code == 200
    assert pending2.json()["status"] != "cancelled"
    assert pending2.json()["cancel_requested"] is True
    assert pending2.json()["progress"]["cancel"]["method"] == "error"
    assert len(active_leases(ctx)) == 1
    ctx.fake.fail_connect = False
    recovered = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job2['id']}", headers=auth(ctx, "reader")
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "cancelled"
    assert active_leases(ctx) == []


def test_async_interrupt_keeps_cancel_pending_until_prompt_leaves_queue(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=43),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.interrupt_keeps_running = True
    pending = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["status"] in ("submitted", "running")
    assert body["cancel_requested"] is True
    assert body["progress"]["stage"] == "cancelling"
    assert body["progress"]["cancel"]["method"] == "interrupt_pending"
    assert body["progress"]["cancel"]["confirmation"] == "still_queued"
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # Once the prompt actually leaves queue_running, next poll confirms + releases.
    ctx.fake.interrupt_keeps_running = False
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    cancelled = done.json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"]["code"] == "cancelled"
    assert cancelled["error"]["details"]["confirmation"] in ("queue_absent", "queue_absent_and_history_empty")
    assert active_leases(ctx) == []


def test_cancel_not_found_with_history_probe_error_stays_pending(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=50),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending.clear()
    ctx.fake.history_error = {"status": 500, "body": {"error": "history unavailable"}}
    pending = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["status"] != "cancelled"
    assert body["cancel_requested"] is True
    assert body["progress"]["cancel"]["confirmation"] == "history_probe_failed"
    assert len(active_leases(ctx)) == 1

    ctx.fake.history_error = None
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "cancelled"
    assert active_leases(ctx) == []


def test_admin_force_cancel_skips_upstream_confirmation_and_releases_lease(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=49),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.interrupt_error_status = 500
    non_admin = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        params={"force": "true"},
        headers=auth(ctx, "producer"),
    )
    assert non_admin.status_code == 403
    assert len(active_leases(ctx)) == 1
    forced = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        params={"force": "true"},
        headers=auth(ctx, "admin"),
    )
    assert forced.status_code == 200, forced.text
    body = forced.json()
    assert body["status"] == "cancelled"
    assert body["error"]["code"] == "cancelled"
    assert body["error"]["details"]["method"] == "admin_force"
    assert body["error"]["details"]["forced"] is True
    assert active_leases(ctx) == []
    assert ctx.app.state.generation.gpu_manager.active == {}


def test_prompt_lost_after_comfyui_restart_clears_queue_and_history(ctx):
    asset_id = upload_image(ctx)
    ctx.app.state.comfyui_video_lost_grace = 0.0
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=44),
        headers=auth(ctx, "producer"),
    ).json()
    assert len(active_leases(ctx)) == 1
    # Simulate ComfyUI restart: in-memory queue and history are empty.
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending.clear()
    ctx.fake.history.clear()
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    failed = poll.json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "comfyui_prompt_lost"
    assert failed["error"]["details"]["queue_state"] == "unknown"
    assert active_leases(ctx) == []

    # Cancel path on a lost prompt also terminalizes as cancelled and frees the lease.
    job2 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=45),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending.clear()
    ctx.fake.history.clear()
    cancelled = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job2['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["error"]["details"]["method"] == "prompt_lost"
    assert active_leases(ctx) == []

    # Background keeper detects the lost prompt without any GET/poll.
    job3 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=46),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending.clear()
    ctx.fake.history.clear()
    counts = ctx.app.state.comfyui_video_lease_keeper.renew_once()
    assert counts["lost"] == 1
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT status,error_json FROM comfyui_video_job WHERE id=?", (job3["id"],)
        ).fetchone()
    assert row["status"] == "failed"
    assert json.loads(row["error_json"])["code"] == "comfyui_prompt_lost"
    assert active_leases(ctx) == []


def test_comfyui_unreachable_past_timeout_and_grace_fails_and_releases_lease(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=47),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    ctx.app.state.comfyui_video_unreachable_grace = 0.01
    ctx.fake.fail_connect = True
    time.sleep(0.08)
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    # get_job cannot reach ComfyUI; the upstream history probe fails and elapsed > timeout+grace.
    assert poll.status_code == 200, poll.text
    failed = poll.json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "comfyui_unreachable"
    assert failed["error"]["details"]["reason"] == "history_unreachable_past_grace"
    assert active_leases(ctx) == []

    # Background keeper also fails/releases an unreachable job past timeout+grace.
    ctx.fake.fail_connect = False
    ctx.fake.queue_running.clear()
    job2 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=48),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    ctx.app.state.comfyui_video_unreachable_grace = 0.01
    ctx.fake.fail_connect = True
    time.sleep(0.08)
    counts = ctx.app.state.comfyui_video_lease_keeper.renew_once()
    assert counts["lost"] == 1
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT status,error_json FROM comfyui_video_job WHERE id=?", (job2["id"],)
        ).fetchone()
    assert row["status"] == "failed"
    assert json.loads(row["error_json"])["code"] == "comfyui_unreachable"
    assert active_leases(ctx) == []
    ctx.fake.fail_connect = False


def test_submit_unknown_unreachable_past_grace_fails_and_releases_lease(ctx):
    asset_id = upload_image(ctx)
    ctx.fake.submit_timeout_before_accept = True
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=57),
        headers=auth(ctx, "producer"),
    ).json()
    assert job["progress"]["stage"] == "submit_unknown"
    ctx.fake.submit_timeout_before_accept = False
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    ctx.app.state.comfyui_video_unreachable_grace = 0.01
    ctx.fake.fail_connect = True
    time.sleep(0.08)
    failed = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader")
    )
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "comfyui_unreachable"
    assert body["error"]["details"]["reason"] == "submit_unknown_unreachable_past_grace"
    assert active_leases(ctx) == []
    ctx.fake.fail_connect = False


def test_timeout_with_reachable_queue_but_unconfirmed_cancel_hits_hard_grace(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=58),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.interrupt_keeps_running = True
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    ctx.app.state.comfyui_video_unreachable_grace = 0.01
    time.sleep(0.08)
    poll = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "comfyui_timeout"
    assert body["error"]["details"]["reason"] == "timeout_cancel_unconfirmed_past_grace"
    assert body["error"]["details"]["cancel"]["confirmation"] == "still_queued"
    assert active_leases(ctx) == []


def test_cancel_during_inflight_submit_retains_lease_and_persists_prompt_id(ctx):
    asset_id = upload_image(ctx)
    started = threading.Event()
    release = threading.Event()

    def hook(_prompt_id: str) -> None:
        started.set()
        release.wait(5)

    ctx.fake.submit_hook = hook
    result: dict = {}

    def do_submit() -> None:
        response = ctx.client.post(
            BASE + "/comfyui-video/jobs",
            json=submit_body(ctx, asset_id, seed=61),
            headers=headers(ctx, "producer", "inflight-cancel"),
        )
        result["status"] = response.status_code
        result["body"] = response.json()

    thread = threading.Thread(target=do_submit)
    thread.start()
    assert started.wait(5), "submit hook was not reached"
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT id FROM comfyui_video_job ORDER BY created_at DESC, id DESC LIMIT 1"
        ).fetchone()
    job_id = row["id"]
    assert len(active_leases(ctx)) == 1

    # Cancel arrives while POST /prompt is still blocked in flight and upstream cancel will fail.
    ctx.fake.interrupt_error_status = 500
    pending = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job_id}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending.status_code == 200, pending.text
    pending_body = pending.json()
    assert pending_body["status"] == "queued"
    assert pending_body["cancel_requested"] is True
    assert pending_body["progress"]["stage"] == "cancelling"
    assert pending_body["error"] is None
    assert len(active_leases(ctx)) == 1

    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert result["status"] == 202, result
    submitted = result["body"]
    # submission resolved: prompt id persisted, job still non-terminal (cancel unconfirmed), lease held
    assert submitted["comfy_prompt_id"] == "vpid-1"
    assert submitted["status"] == "submitted"
    assert submitted["cancel_requested"] is True
    assert submitted["error"] is None
    assert submitted["progress"]["stage"] == "cancelling"
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # Once ComfyUI accepts /interrupt, the next poll terminalizes as cancelled and releases the lease.
    ctx.fake.interrupt_error_status = None
    ctx.fake.submit_hook = None
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    cancelled = done.json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["comfy_prompt_id"] == "vpid-1"
    assert cancelled["error"]["code"] == "cancelled"
    assert active_leases(ctx) == []


def test_completed_history_is_finalized_even_after_lease_ttl_expired(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=51),
        headers=auth(ctx, "producer"),
    ).json()
    # Simulate the lease TTL elapsing while nobody polled Tela (ComfyUI kept running).
    ctx.app.state.generation.gpu_manager.active.clear()
    ctx.fake.complete(job["comfy_prompt_id"])
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    finished = done.json()
    assert finished["status"] == "completed", finished
    assert finished["output"] is not None
    assert finished["output"]["asset_id"].startswith("vid_")
    assert active_leases(ctx) == []

    # Still running with an expired/lost lease re-acquires the lease when the GPU is free
    # and keeps the job alive instead of aborting a generation that is still progressing.
    job2 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=52),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.app.state.generation.gpu_manager.active.clear()
    continued = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job2['id']}", headers=auth(ctx, "reader")
    )
    assert continued.status_code == 200, continued.text
    assert continued.json()["status"] in ("submitted", "running")
    assert continued.json()["error"] is None
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1
    ctx.fake.complete(job2["comfy_prompt_id"])
    done2 = ctx.client.get(BASE + f"/comfyui-video/jobs/{job2['id']}", headers=auth(ctx, "reader"))
    assert done2.status_code == 200, done2.text
    assert done2.json()["status"] == "completed"
    assert done2.json()["output"] is not None
    assert active_leases(ctx) == []


def test_background_lease_keeper_renews_and_releases_without_polling(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=53),
        headers=auth(ctx, "producer"),
    ).json()
    keeper = ctx.app.state.comfyui_video_lease_keeper
    assert keeper is not None
    assert keeper.interval >= 1.0
    assert len(active_leases(ctx)) == 1

    # Keeper heartbeats the active lease without any frontend GET/poll.
    counts = keeper.renew_once()
    assert counts["checked"] == 1 and counts["heartbeat"] == 1
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # After a restart drops in-memory tokens (no browser poll), keeper re-acquires the lease.
    ctx.app.state.generation.gpu_manager.active.clear()
    counts = keeper.renew_once()
    assert counts["reacquired"] == 1
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1

    # Once ComfyUI finishes, keeper finalizes/downloads and releases the reservation
    # without waiting for any frontend GET/poll.
    ctx.fake.complete(job["comfy_prompt_id"])
    free_before = ctx.fake.free_calls
    counts = keeper.renew_once()
    assert counts["finished"] == 1
    assert active_leases(ctx) == []
    assert ctx.app.state.generation.gpu_manager.active == {}
    assert ctx.fake.free_calls > free_before
    with ctx.app.state.db.connect() as db:
        keeper_row = db.execute(
            "SELECT status,output_json FROM comfyui_video_job WHERE id=?", (job["id"],)
        ).fetchone()
    assert keeper_row["status"] == "completed"
    assert json.loads(keeper_row["output_json"])["asset_id"].startswith("vid_")
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    assert done.json()["output"] is not None


def test_keeper_does_not_reacquire_cancel_requested_or_expired_jobs(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=55),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.interrupt_error_status = 500
    pending = ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert pending.status_code == 200
    assert pending.json()["cancel_requested"] is True
    ctx.app.state.generation.gpu_manager.active.clear()
    counts = ctx.app.state.comfyui_video_lease_keeper.renew_once()
    assert counts["reacquired"] == 0
    assert counts["missed"] >= 1
    assert ctx.app.state.generation.gpu_manager.active == {}

    # Expired job also must not re-acquire a lease in the background keeper.
    ctx.fake.interrupt_error_status = None
    ctx.fake.queue_running.clear()
    ctx.fake.queue_pending.clear()
    job2_resp = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=56),
        headers=auth(ctx, "producer"),
    )
    assert job2_resp.status_code == 202, job2_resp.text
    ctx.app.state.comfyui_video_poll_timeout = 0.05
    time.sleep(0.08)
    ctx.app.state.generation.gpu_manager.active.clear()
    counts = ctx.app.state.comfyui_video_lease_keeper.renew_once()
    assert counts["reacquired"] == 0
    assert ctx.app.state.generation.gpu_manager.active == {}
    assert active_leases(ctx) == []


def test_reacquire_lease_serializes_and_reuses_restored_token(ctx):
    from app.comfyui_video import service as video_service

    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=54),
        headers=auth(ctx, "producer"),
    ).json()
    with ctx.app.state.db.connect() as db:
        stale_row = dict(
            db.execute(
                "SELECT * FROM comfyui_video_job WHERE id=?", (job["id"],)
            ).fetchone()
        )
    ctx.app.state.generation.gpu_manager.active.clear()
    config = ctx.app.state.comfyui_video_config
    results: list[bool] = []

    def run_reacquire() -> None:
        results.append(video_service._reacquire_lease(ctx.app.state, stale_row, config))

    threads = [threading.Thread(target=run_reacquire) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert results == [True, True]
    # Exactly one replacement lease exists (the loser reuses the restored token).
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1
    with ctx.app.state.db.connect() as db:
        row = dict(
            db.execute(
                "SELECT status,gpu_lease_id FROM comfyui_video_job WHERE id=?", (job["id"],)
            ).fetchone()
        )
        active_rows = db.execute(
            "SELECT id FROM gpu_lease WHERE state='active' AND job_type='comfyui_video'"
        ).fetchall()
    assert row["status"] == "submitted"
    assert len(active_rows) == 1
    assert active_rows[0]["id"] == row["gpu_lease_id"]
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert active_leases(ctx) == []


def test_recover_interrupted_jobs_marks_failed_and_releases_lease(ctx):
    asset_id = upload_image(ctx)
    job = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=31),
        headers=auth(ctx, "producer"),
    ).json()
    assert len(active_leases(ctx)) == 1
    # simulate a crashed process: job still running + lease row still active
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE comfyui_video_job SET status='running', finished_at=NULL WHERE id=?",
            (job["id"],),
        )
        recovered = recover_interrupted_jobs(db)
    # Job has an upstream prompt id: preserved for /history reconciliation, not failed.
    assert recovered == 0
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT status,error_json,progress_json FROM comfyui_video_job WHERE id=?",
            (job["id"],),
        ).fetchone()
        lease = db.execute(
            "SELECT state,lease_token FROM gpu_lease WHERE id=?", (job["gpu_lease_id"],)
        ).fetchone()
    assert row["status"] == "running"
    assert row["error_json"] is None
    assert json.loads(row["progress_json"])["stage"] == "recovering"
    assert lease["state"] == "active"

    # ComfyUI completed while Tela was down: next poll downloads/registers output.
    ctx.fake.complete(job["comfy_prompt_id"])
    done = ctx.client.get(BASE + f"/comfyui-video/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    assert done.json()["output"] is not None
    assert active_leases(ctx) == []

    # Still running after a restart (manager lost its in-memory token): lease is re-acquired.
    job2 = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=33),
        headers=auth(ctx, "producer"),
    ).json()
    ctx.app.state.generation.gpu_manager.active.clear()
    with ctx.app.state.db.write() as db:
        assert recover_interrupted_jobs(db, state=ctx.app.state) == 0
    # reservation is restored in the fresh manager before any poll
    assert len(ctx.app.state.generation.gpu_manager.active) == 1
    assert len(active_leases(ctx)) == 1
    still_running = ctx.client.get(
        BASE + f"/comfyui-video/jobs/{job2['id']}", headers=auth(ctx, "reader")
    )
    assert still_running.status_code == 200, still_running.text
    assert still_running.json()["status"] in ("submitted", "running")
    assert len(active_leases(ctx)) == 1
    assert len(ctx.app.state.generation.gpu_manager.active) == 1
    ctx.client.post(
        BASE + f"/comfyui-video/jobs/{job2['id']}/cancel",
        headers=auth(ctx, "producer"),
    )
    assert active_leases(ctx) == []

    # A job that never reached upstream submission is still failed + lease released.
    orphan = ctx.client.post(
        BASE + "/comfyui-video/jobs",
        json=submit_body(ctx, asset_id, seed=34),
        headers=auth(ctx, "producer"),
    ).json()
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE comfyui_video_job SET comfy_prompt_id=NULL, status='queued', "
            "progress_json='{}', result_json='{}' WHERE id=?",
            (orphan["id"],),
        )
        recovered_failed = recover_interrupted_jobs(db)
    assert recovered_failed == 1
    with ctx.app.state.db.connect() as db:
        orphan_row = db.execute(
            "SELECT status,error_json FROM comfyui_video_job WHERE id=?", (orphan["id"],)
        ).fetchone()
        orphan_lease = db.execute(
            "SELECT state FROM gpu_lease WHERE id=?", (orphan["gpu_lease_id"],)
        ).fetchone()
    assert orphan_row["status"] == "failed"
    assert json.loads(orphan_row["error_json"])["code"] == "interrupted_by_restart"
    assert orphan_lease["state"] == "released"


def test_template_file_has_no_internal_paths():
    path = Path(__file__).resolve().parents[2] / "config" / "video-workflows" / "singularityv3.json"
    text = path.read_text(encoding="utf-8")
    assert re.search(r"[A-Za-z]:[\\/]", text) is None
    assert "/Users/" not in text
    assert "\\\\Users\\\\" not in text
    docs = (
        Path(__file__).resolve().parents[2] / "docs" / "COMFYUI_VIDEO_GENERATION.md"
    ).read_text(encoding="utf-8")
    for forbidden in ("Strata", "每天英語", "gpu_lease.ps1"):
        assert forbidden not in docs
    for image_path in ("C:/Windows/a.png", "C:\\Windows\\a.png", "//server/share/a.png", "../a.png"):
        with pytest.raises(ValueError):
            validate_input_image_name(image_path)
    assert validate_input_image_name("minimax_h3_timeline_director/ref.png") == (
        "minimax_h3_timeline_director/ref.png"
    )
