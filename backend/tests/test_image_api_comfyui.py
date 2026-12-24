"""Tests for the ComfyUI local image generation API (mocked HTTP, no real GPU)."""

from __future__ import annotations

import json
import struct
import threading
import zlib
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.image_api import (
    ComfyUIClient,
    ComfyUIConfig,
    build_workflow,
    load_preset,
    validate_base_url,
)
from app.main import create_app

BASE = "/api/v1"
TOKEN_SCOPES = {
    "reader": ["read"],
    "producer": ["produce", "read"],
    "admin": ["admin", "read"],
}


def png_bytes(width: int = 4, height: int = 6) -> bytes:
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
    return {
        "CheckpointLoaderSimple": {
            "input": {
                "required": {
                    "ckpt_name": [
                        [
                            "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors",
                            "qwen-image-2.1.safetensors",
                        ]
                    ]
                }
            }
        },
        "LoraLoaderModelOnly": {
            "input": {
                "required": {
                    "lora_name": [
                        [
                            "krea2\\breast_size_v2_krea2_loraholic.safetensors",
                            "KREA2-胸部滑块.safetensors",
                            "krea2/breast_size_v2_krea2_loraholic.safetensors",
                        ]
                    ],
                    "strength_model": ["FLOAT", {"default": 1.0}],
                }
            }
        },
        "KSampler": {
            "input": {
                "required": {
                    "sampler_name": [["euler", "dpmpp_2m"]],
                    "scheduler": [["simple", "beta"]],
                }
            }
        },
        "SeedVR2LoadDiTModel": {
            "input": {
                "required": {
                    "model": [
                        "COMBO",
                        {"options": ["seedvr2_ema_3b_fp8_e4m3fn.safetensors"]},
                    ]
                }
            }
        },
        "SeedVR2LoadVAEModel": {
            "input": {
                "required": {
                    "model": ["COMBO", {"options": ["ema_vae_fp16.safetensors"]}]
                }
            }
        },
        "SeedVR2VideoUpscaler": {"input": {"required": {}}},
        "PathchSageAttentionKJ": {"input": {"required": {}}},
        "LayerColor: Brightness & Contrast": {"input": {"required": {}}},
        "LayerFilter: AddGrain": {"input": {"required": {}}},
        "UpscaleModelLoader": {
            "input": {"required": {"model_name": [["RealESRGAN_x4plus.pth"]]}}
        },
    }


class FakeComfy:
    """In-memory ComfyUI HTTP double driven through ``httpx.MockTransport``."""

    def __init__(self):
        self.system_stats = {
            "system": {
                "os": "nt",
                "comfyui_version": "0.3.78",
                "python_version": "3.13.12",
                "ram_free": 123456789,
            },
            "devices": [{"name": "cuda:0 NVIDIA RTX 6000D", "vram_total": 85651}],
        }
        self.object_info = object_info_payload()
        self.prompts: list[dict] = []
        self.prompt_counter = 0
        self.history: dict[str, dict] = {}
        self.images: dict[str, bytes] = {}
        self.fail_connect = False
        self.fail_timeout = False
        self.submit_error: dict | None = None
        self.history_error: dict | None = None
        self.view_error_status: int | None = None
        self.cancelled: list[str] = []
        self.interrupts = 0
        self.queue_running: list[str] = []
        self.queue_pending: list[str] = []
        self.submit_hook = None

    def complete(
        self,
        prompt_id: str,
        *,
        filename: str = "krea2-white-marble_00001_.png",
        image: bytes | None = None,
    ):
        self.images[filename] = image if image is not None else png_bytes(64, 128)
        self.history[prompt_id] = {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "outputs": {
                "85": {
                    "images": [
                        {
                            "filename": filename,
                            "subfolder": "Tela",
                            "type": "output",
                        }
                    ]
                }
            },
        }

    def fail_history(self, prompt_id: str, message: str = "CUDA out of memory"):
        self.history[prompt_id] = {
            "status": {
                "status_str": "error",
                "completed": False,
                "messages": [
                    [
                        "execution_error",
                        {"exception_message": message, "node_id": "70"},
                    ]
                ],
            },
            "outputs": {},
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.fail_connect:
            raise httpx.ConnectError("connection refused", request=request)
        if self.fail_timeout:
            raise httpx.ReadTimeout("timed out", request=request)
        if path == "/system_stats":
            return httpx.Response(200, json=self.system_stats)
        if path == "/object_info":
            return httpx.Response(200, json=self.object_info)
        if path == "/prompt" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            if self.submit_error is not None:
                return httpx.Response(self.submit_error["status"], json=self.submit_error["body"])
            self.prompt_counter += 1
            prompt_id = f"pid-{self.prompt_counter}"
            self.prompts.append(payload)
            if self.submit_hook is not None:
                self.submit_hook(payload)
            return httpx.Response(
                200, json={"prompt_id": prompt_id, "number": self.prompt_counter, "node_errors": {}}
            )
        if path.startswith("/history/"):
            prompt_id = path.rsplit("/", 1)[-1]
            if self.history_error is not None:
                return httpx.Response(self.history_error["status"], json=self.history_error["body"])
            entry = self.history.get(prompt_id)
            return httpx.Response(200, json={prompt_id: entry} if entry else {})
        if path == "/view":
            if self.view_error_status is not None:
                return httpx.Response(self.view_error_status, text="missing")
            filename = request.url.params.get("filename", "")
            data = self.images.get(filename)
            if data is None:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, content=data, headers={"Content-Type": "image/png"})
        if path == "/queue" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "queue_running": [[0, pid] for pid in self.queue_running],
                    "queue_pending": [[0, pid] for pid in self.queue_pending],
                },
            )
        if path == "/queue" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8") or "{}")
            deleted = [str(item) for item in payload.get("delete", [])]
            self.cancelled.extend(deleted)
            self.queue_pending = [pid for pid in self.queue_pending if pid not in deleted]
            self.queue_running = [pid for pid in self.queue_running if pid not in deleted]
            return httpx.Response(200, json={})
        if path == "/interrupt":
            self.interrupts += 1
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": f"unhandled {path}"})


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
        fake = FakeComfy()
        app.state.image_comfy_client = ComfyUIClient(
            ComfyUIConfig(base_url="http://127.0.0.1:8188", poll_timeout=60.0),
            transport=httpx.MockTransport(fake.handler),
        )
        yield SimpleNamespace(client=client, app=app, tokens=tokens, tmp_path=tmp_path, fake=fake)


def auth(ctx, name: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[name]}


def headers(ctx, name: str, key: str | None = None) -> dict[str, str]:
    result = auth(ctx, name)
    if key:
        result["Idempotency-Key"] = key
    return result


def test_comfyui_status_resources_and_unreachable(ctx):
    response = ctx.client.get(BASE + "/images/comfyui/status", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["available"] is True and data["ok"] is True
    assert data["base_url"] == "http://127.0.0.1:8188"
    assert data["server"]["comfyui_version"] == "0.3.78"
    assert data["system"]["os"] == "nt"
    assert data["system"]["comfyui_version"] == "0.3.78"
    resources = data["resources"]
    assert resources["checkpoints"] == [
        "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors",
        "qwen-image-2.1.safetensors",
    ]
    assert "krea2\\breast_size_v2_krea2_loraholic.safetensors" in resources["loras"]
    assert "KREA2-胸部滑块.safetensors" in resources["loras"]
    assert resources["samplers"] == ["euler", "dpmpp_2m"]
    assert resources["schedulers"] == ["simple", "beta"]
    assert resources["seedvr2_dit_models"] == ["seedvr2_ema_3b_fp8_e4m3fn.safetensors"]
    assert resources["seedvr2_vae_models"] == ["ema_vae_fp16.safetensors"]
    assert resources["upscale_models"] == ["RealESRGAN_x4plus.pth"]
    assert resources["nodes"]["seedvr2_upscaler"] is True
    assert resources["nodes"]["layer_color"] is True
    assert data["error"] is None

    # missing token -> 401; unreachable server still returns 200 with available=false
    assert ctx.client.get(BASE + "/images/comfyui/status").status_code == 401
    ctx.fake.fail_connect = True
    down = ctx.client.get(BASE + "/images/comfyui/status", headers=auth(ctx, "reader"))
    assert down.status_code == 200
    body = down.json()
    assert body["available"] is False and body["ok"] is False
    assert body["error"]["code"] == "comfyui_unavailable"


def test_presets_endpoint_and_workflow_builder(ctx):
    response = ctx.client.get(BASE + "/images/presets", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["count"] >= 1
    preset = next(p for p in payload["presets"] if p["id"] == "krea2-white-marble-t2i")
    assert preset["defaults"]["checkpoint"] == "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors"
    assert preset["defaults"]["steps"] == 8 and preset["defaults"]["cfg"] == 1.0
    assert (
        preset["defaults"]["lora_name"]
        == "krea2\\breast_size_v2_krea2_loraholic.safetensors"
    )
    assert any(item["id"] == "portrait_9_16" and item["width"] == 1088 for item in preset["resolutions"])

    loaded = load_preset("krea2-white-marble-t2i", ctx.tmp_path)
    params = {
        "checkpoint": preset["defaults"]["checkpoint"],
        "lora_name": "KREA2-胸部滑块.safetensors",
        "lora_weight": 1.0,
        "prompt": "test prompt",
        "negative_prompt": "",
        "width": 1088,
        "height": 1920,
        "steps": 8,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "simple",
        "denoise": 1.0,
        "batch_size": 1,
        "seed": 4242,
        "upscale": {"enabled": False},
        "postprocess": {"enabled": False},
        "sage_attention": "auto",
        "filename_prefix": "Tela/test",
    }
    workflow = build_workflow(loaded, params)
    assert workflow["73"]["class_type"] == "CheckpointLoaderSimple"
    assert workflow["73"]["inputs"]["ckpt_name"] == params["checkpoint"]
    assert workflow["77"]["inputs"]["lora_name"] == "KREA2-胸部滑块.safetensors"
    assert workflow["77"]["inputs"]["strength_model"] == 1.0
    assert workflow["76"]["class_type"] == "PathchSageAttentionKJ"
    assert workflow["70"]["inputs"]["seed"] == 4242
    assert workflow["70"]["inputs"]["model"] == ["76", 0]
    assert workflow["67"]["inputs"]["text"] == "test prompt"
    assert workflow["74"]["class_type"] == "ConditioningZeroOut"
    assert workflow["75"]["inputs"] == {"width": 1088, "height": 1920, "batch_size": 1}
    assert workflow["85"]["class_type"] == "SaveImage"
    assert workflow["85"]["inputs"]["images"] == ["65", 0]
    assert "81" not in workflow and "78" not in workflow

    # negative prompt -> real CLIPTextEncode negative node
    neg = dict(params, negative_prompt="blurry")
    workflow_neg = build_workflow(loaded, neg)
    assert workflow_neg["68"]["class_type"] == "CLIPTextEncode"
    assert workflow_neg["68"]["inputs"]["text"] == "blurry"
    assert workflow_neg["70"]["inputs"]["negative"] == ["68", 0]
    assert "74" not in workflow_neg

    # LoRA disabled + sage off -> checkpoint feeds KSampler directly
    no_lora = dict(params, lora_name="", sage_attention=None)
    workflow_no_lora = build_workflow(loaded, no_lora)
    assert "77" not in workflow_no_lora and "76" not in workflow_no_lora
    assert workflow_no_lora["70"]["inputs"]["model"] == ["73", 0]

    # upscale + postprocess chain
    fancy = dict(
        params,
        upscale={
            "enabled": True,
            "resolution": 2160,
            "max_resolution": 6000,
            "dit_model": "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
            "vae_model": "ema_vae_fp16.safetensors",
        },
        postprocess={"enabled": True, "brightness": 1.1, "contrast": 0.95},
    )
    workflow_fancy = build_workflow(loaded, fancy)
    assert workflow_fancy["89"]["class_type"] == "ImageScaleToTotalPixels"
    assert workflow_fancy["81"]["class_type"] == "SeedVR2LoadDiTModel"
    assert workflow_fancy["82"]["class_type"] == "SeedVR2LoadVAEModel"
    assert workflow_fancy["90"]["inputs"]["resolution"] == 2160
    assert workflow_fancy["90"]["inputs"]["seed"] == 4242
    assert workflow_fancy["90"]["inputs"]["image"] == ["89", 0]
    assert workflow_fancy["78"]["inputs"]["image"] == ["90", 0]
    assert workflow_fancy["79"]["inputs"]["image"] == ["78", 0]
    assert workflow_fancy["85"]["inputs"]["images"] == ["79", 0]

    # SeedVR2VideoUpscaler seed input max is 2**32-1; fold defensively.
    folded = build_workflow(loaded, dict(fancy, seed=2**32 + 7))
    assert folded["70"]["inputs"]["seed"] == 2**32 + 7
    assert folded["90"]["inputs"]["seed"] == 7


def test_seed_cap_and_upscale_seed(ctx):
    # max schema seed works with upscale on both KSampler and SeedVR2
    max_seed = 2**32 - 1
    body = {
        "prompt": "seed cap",
        "seed": max_seed,
        "upscale": {"enabled": True, "resolution": 1440},
    }
    response = ctx.client.post(
        BASE + "/images/generate", json=body, headers=auth(ctx, "producer")
    )
    assert response.status_code == 202, response.text
    assert response.json()["seed"] == max_seed
    workflow = ctx.fake.prompts[-1]["prompt"]
    assert workflow["70"]["inputs"]["seed"] == max_seed
    assert workflow["90"]["inputs"]["seed"] == max_seed

    # omitted seed -> random seed is within the unified 2**32-1 cap
    random_job = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "random seed + upscale", "upscale": {"enabled": True, "resolution": 1440}},
        headers=auth(ctx, "producer"),
    )
    assert random_job.status_code == 202, random_job.text
    seed = random_job.json()["seed"]
    assert isinstance(seed, int) and 0 <= seed <= max_seed
    wf = ctx.fake.prompts[-1]["prompt"]
    assert wf["70"]["inputs"]["seed"] == seed
    assert wf["90"]["inputs"]["seed"] == seed

    # seed above 2**32-1 -> 422 (not a ComfyUI 502)
    too_big = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "too big", "seed": 2**32, "upscale": {"enabled": True}},
        headers=auth(ctx, "producer"),
    )
    assert too_big.status_code == 422


def test_generate_poll_completes_artifacts_and_history(ctx):
    body = {
        "prompt": "一位亚洲女性，雨夜修表铺门口",
        "negative_prompt": "low quality",
        "seed": 123456,
        "lora_name": "KREA2-胸部滑块.safetensors",
        "lora_weight": 0.7,
        "width": 1088,
        "height": 1920,
        "steps": 8,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "simple",
        "batch_size": 1,
    }
    response = ctx.client.post(
        BASE + "/images/generate",
        json=body,
        headers=headers(ctx, "producer", "gen-1"),
    )
    assert response.status_code == 202, response.text
    data = response.json()
    assert data["id"].startswith("imggen_")
    assert data["status"] == "submitted"
    assert data["comfy_prompt_id"] == "pid-1"
    assert data["seed"] == 123456
    assert data["checkpoint"] == "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors"
    assert data["lora"] == {"name": "KREA2-胸部滑块.safetensors", "weight": 0.7}
    assert data["images"] == []
    assert data["workflow_node_count"] >= 8

    posted = ctx.fake.prompts[0]
    assert posted["prompt"]["70"]["inputs"]["seed"] == 123456
    assert posted["prompt"]["77"]["inputs"]["strength_model"] == 0.7
    assert posted["prompt"]["68"]["inputs"]["text"] == "low quality"
    assert posted["prompt"]["75"]["inputs"]["width"] == 1088

    # history does not have the prompt yet -> running, no artifact yet
    poll = ctx.client.get(BASE + f"/images/jobs/{data['id']}", headers=auth(ctx, "reader"))
    assert poll.status_code == 200, poll.text
    assert poll.json()["status"] == "running"
    assert poll.json()["images"] == []

    # ComfyUI finishes -> job polls, downloads /view image, stores library asset
    ctx.fake.complete("pid-1", filename="krea2-white-marble_00001_.png", image=png_bytes(64, 128))
    done = ctx.client.get(BASE + f"/images/jobs/{data['id']}", headers=auth(ctx, "reader"))
    assert done.status_code == 200, done.text
    job = done.json()
    assert job["status"] == "completed"
    assert job["duration_ms"] is not None and job["duration_ms"] >= 0
    assert len(job["images"]) == 1
    image = job["images"][0]
    assert image["asset_id"].startswith("img_")
    assert image["content_type"] == "image/png"
    assert image["width"] == 64 and image["height"] == 128
    assert image["size_bytes"] > 0 and len(image["sha256"]) == 64
    assert job["image_urls"] == [image["content_url"]]

    # image bytes served through the shared library artifact content endpoint
    content = ctx.client.get(image["content_url"], headers=auth(ctx, "reader"))
    assert content.status_code == 200, content.text
    assert content.headers["content-type"].startswith("image/png")
    assert content.content == png_bytes(64, 128)

    asset = ctx.client.get(BASE + f"/library/assets/{image['asset_id']}", headers=auth(ctx, "reader"))
    assert asset.status_code == 200, asset.text
    asset_data = asset.json()
    assert asset_data["kind"] == "image"
    assert asset_data["source"] == "comfyui"
    assert asset_data["license_status"] == "unverified"
    metadata = asset_data["metadata"]
    assert metadata["seed"] == 123456
    assert metadata["workflow"] == "krea2-white-marble-t2i"
    assert metadata["checkpoint"] == "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors"
    assert metadata["prompt"] == body["prompt"]
    assert metadata["steps"] == 8 and metadata["cfg"] == 1.0
    assert metadata["duration_ms"] is not None
    assert metadata["job_id"] == data["id"]
    assert metadata["comfy_prompt_id"] == "pid-1"

    library = ctx.client.get(
        BASE + "/library/assets",
        params={"source": "comfyui", "kind": "image"},
        headers=auth(ctx, "reader"),
    )
    assert library.status_code == 200
    rows = library.json()
    assert any(row["id"] == image["asset_id"] for row in rows)

    hist = ctx.client.get(BASE + "/images/history", headers=auth(ctx, "reader"))
    assert hist.status_code == 200
    history = hist.json()
    assert history["count"] == 1
    assert history["jobs"][0]["id"] == data["id"]
    assert history["jobs"][0]["status"] == "completed"
    assert "workflow_api" not in history["jobs"][0]
    assert done.json()["workflow_api"]
    filtered = ctx.client.get(
        BASE + "/images/history", params={"status": "failed"}, headers=auth(ctx, "reader")
    )
    assert filtered.json()["count"] == 0
    assert ctx.client.get(
        BASE + "/images/history", params={"status": "bogus"}, headers=auth(ctx, "reader")
    ).status_code == 422
    assert ctx.client.get(BASE + "/images/history").status_code == 401


def test_generate_idempotency_auth_and_validation(ctx):
    body = {"prompt": "a portrait", "seed": 7}
    assert ctx.client.post(BASE + "/images/generate", json=body).status_code == 401
    assert (
        ctx.client.post(BASE + "/images/generate", json=body, headers=auth(ctx, "reader")).status_code
        == 403
    )
    first = ctx.client.post(
        BASE + "/images/generate", json=body, headers=headers(ctx, "producer", "same-key")
    )
    assert first.status_code == 202, first.text
    replay = ctx.client.post(
        BASE + "/images/generate", json=body, headers=headers(ctx, "producer", "same-key")
    )
    assert replay.status_code == 202 and replay.json()["id"] == first.json()["id"]
    assert len(ctx.fake.prompts) == 1
    conflict = ctx.client.post(
        BASE + "/images/generate",
        json=body | {"prompt": "different"},
        headers=headers(ctx, "producer", "same-key"),
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    other = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "a portrait"}, headers=headers(ctx, "producer", "other-key")
    )
    assert other.status_code == 202 and other.json()["id"] != first.json()["id"]
    assert len(ctx.fake.prompts) == 2

    # preset defaults fill width/height/steps/cfg/sampler; random seed when omitted
    workflow = ctx.fake.prompts[-1]["prompt"]
    assert workflow["75"]["inputs"]["width"] == 1088
    assert workflow["75"]["inputs"]["height"] == 1920
    assert workflow["70"]["inputs"]["steps"] == 8
    assert workflow["70"]["inputs"]["cfg"] == 1.0
    assert workflow["70"]["inputs"]["sampler_name"] == "euler"
    assert workflow["70"]["inputs"]["scheduler"] == "simple"
    assert isinstance(workflow["70"]["inputs"]["seed"], int)
    assert 0 <= workflow["70"]["inputs"]["seed"] <= 2**32 - 1
    assert workflow["70"]["inputs"]["seed"] != 7

    # resolution preset + custom resolution + upscale scale
    res = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "landscape", "resolution": "landscape_16_9", "seed": 1},
        headers=auth(ctx, "producer"),
    )
    assert res.status_code == 202, res.text
    assert ctx.fake.prompts[-1]["prompt"]["75"]["inputs"]["width"] == 1376
    assert ctx.fake.prompts[-1]["prompt"]["75"]["inputs"]["height"] == 768
    custom = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "custom", "width": 768, "height": 1280, "seed": 1},
        headers=auth(ctx, "producer"),
    )
    assert custom.status_code == 202
    assert custom.json()["resolution"] == "custom"
    snapped = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "snap", "width": 1080, "height": 1920, "seed": 1},
        headers=auth(ctx, "producer"),
    )
    assert snapped.status_code == 202
    assert snapped.json()["width"] == 1088 and snapped.json()["height"] == 1920
    assert snapped.json()["params"]["requested_width"] == 1080
    assert ctx.fake.prompts[-1]["prompt"]["75"]["inputs"]["width"] == 1088
    scaled = ctx.client.post(
        BASE + "/images/generate",
        json={
            "prompt": "upscale",
            "width": 768,
            "height": 1280,
            "seed": 1,
            "upscale": {"enabled": True, "scale": 2.0},
            "postprocess": {"enabled": True},
        },
        headers=auth(ctx, "producer"),
    )
    assert scaled.status_code == 202, scaled.text
    assert scaled.json()["upscale"]["resolution"] == 2560
    assert scaled.json()["upscale"]["effective_scale"] == 2.0
    wf = ctx.fake.prompts[-1]["prompt"]
    assert wf["90"]["inputs"]["resolution"] == 2560
    assert wf["78"]["class_type"] == "LayerColor: Brightness & Contrast"

    # validation errors -> 422; unknown preset -> 404
    bad_cases = [
        body | {"width": 512},
        body | {"width": 10, "height": 10},
        body | {"steps": 0},
        body | {"cfg": 99},
        body | {"batch_size": 99},
        body | {"negative_prompt": "x" * 4001},
        body | {"filename_prefix": "../evil"},
        body | {"resolution": "nope"},
        body | {"unexpected": True},
        body | {"prompt": ""},
    ]
    for bad in bad_cases:
        response = ctx.client.post(
            BASE + "/images/generate", json=bad, headers=auth(ctx, "producer")
        )
        assert response.status_code == 422, (bad, response.status_code, response.text)
    unknown = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "x", "preset": "missing-preset"},
        headers=auth(ctx, "producer"),
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "preset_not_found"


def test_job_errors_timeouts_and_submit_failures(ctx):
    # workflow node errors returned by /prompt -> 502 with node_errors details
    ctx.fake.submit_error = {
        "status": 400,
        "body": {
            "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
            "node_errors": {"77": {"errors": [{"message": "LoRA not found"}]}},
        },
    }
    bad = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "x", "seed": 1},
        headers=headers(ctx, "producer", "retry-after-failure"),
    )
    assert bad.status_code == 502, bad.text
    assert bad.json()["code"] == "comfyui_workflow_error"
    assert "node_errors" in bad.json()["details"]
    assert "LoRA not found" in json.dumps(bad.json()["details"])
    failed_history = ctx.client.get(
        BASE + "/images/history", params={"status": "failed"}, headers=auth(ctx, "reader")
    ).json()
    assert failed_history["count"] >= 1
    assert failed_history["jobs"][0]["error"]["code"] == "comfyui_workflow_error"
    ctx.fake.submit_error = None
    # A failed submit releases the idempotency reservation so the same key can retry.
    retried = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "x", "seed": 1},
        headers=headers(ctx, "producer", "retry-after-failure"),
    )
    assert retried.status_code == 202, retried.text
    assert retried.json()["id"] != bad.json().get("id")

    # unreachable / timeout on submit -> 503 / 504
    ctx.fake.fail_connect = True
    down = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "x", "seed": 1}, headers=auth(ctx, "producer")
    )
    assert down.status_code == 503 and down.json()["code"] == "comfyui_unavailable"
    ctx.fake.fail_connect = False
    ctx.fake.fail_timeout = True
    timed = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "x", "seed": 1}, headers=auth(ctx, "producer")
    )
    assert timed.status_code == 504 and timed.json()["code"] == "comfyui_timeout"
    ctx.fake.fail_timeout = False

    # history execution_error -> job failed with error details
    ctx.fake.prompt_counter = 10
    created = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "oom", "seed": 2}, headers=auth(ctx, "producer")
    ).json()
    ctx.fake.fail_history(created["comfy_prompt_id"], "CUDA out of memory")
    failed = ctx.client.get(BASE + f"/images/jobs/{created['id']}", headers=auth(ctx, "reader"))
    assert failed.status_code == 200
    body = failed.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "comfyui_workflow_error"
    assert "CUDA out of memory" in body["error"]["message"]
    assert body["images"] == []

    # polling a pending job while ComfyUI is down -> 503 with job id
    pending = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "pending", "seed": 3}, headers=auth(ctx, "producer")
    ).json()
    ctx.fake.fail_connect = True
    poll_down = ctx.client.get(BASE + f"/images/jobs/{pending['id']}", headers=auth(ctx, "reader"))
    assert poll_down.status_code == 503
    assert poll_down.json()["code"] == "comfyui_unavailable"
    assert poll_down.json()["details"]["job_id"] == pending["id"]
    ctx.fake.fail_connect = False

    # poll timeout -> job failed comfyui_timeout (and safe prompt cancel)
    ctx.fake.queue_pending = [pending["comfy_prompt_id"]]
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE image_job SET submitted_ts=? WHERE id=?",
            (0.0, pending["id"]),
        )
    expired = ctx.client.get(BASE + f"/images/jobs/{pending['id']}", headers=auth(ctx, "reader"))
    assert expired.status_code == 200
    expired_body = expired.json()
    assert expired_body["status"] == "failed"
    assert expired_body["error"]["code"] == "comfyui_timeout"
    assert pending["comfy_prompt_id"] in ctx.fake.cancelled
    assert ctx.fake.interrupts == 0

    # completed without outputs -> failed comfyui_no_output
    empty = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "empty", "seed": 4}, headers=auth(ctx, "producer")
    ).json()
    ctx.fake.history[empty["comfy_prompt_id"]] = {
        "status": {"status_str": "success", "completed": True, "messages": []},
        "outputs": {},
    }
    no_output = ctx.client.get(BASE + f"/images/jobs/{empty['id']}", headers=auth(ctx, "reader"))
    assert no_output.status_code == 200
    assert no_output.json()["status"] == "failed"
    assert no_output.json()["error"]["code"] == "comfyui_no_output"

    # /view failure while finalizing keeps a clear 502 and job still pending
    view_fail = ctx.client.post(
        BASE + "/images/generate", json={"prompt": "viewfail", "seed": 5}, headers=auth(ctx, "producer")
    ).json()
    ctx.fake.complete(view_fail["comfy_prompt_id"], filename="missing.png")
    ctx.fake.view_error_status = 500
    broken = ctx.client.get(BASE + f"/images/jobs/{view_fail['id']}", headers=auth(ctx, "reader"))
    assert broken.status_code == 502
    assert broken.json()["code"] == "comfyui_upstream_error"
    ctx.fake.view_error_status = None

    assert ctx.client.get(BASE + "/images/jobs/missing", headers=auth(ctx, "reader")).status_code == 404


def test_generate_submit_runs_outside_db_write_lock(ctx):
    """POST /prompt must not run while SQLite BEGIN IMMEDIATE is held."""

    probe: dict = {}

    def hook(_payload):
        def worker():
            try:
                with ctx.app.state.db.write() as db:
                    db.execute(
                        "INSERT INTO event(type,target,payload_json) VALUES(?,?,?)",
                        ("lock.probe", "image", "{}"),
                    )
                probe["ok"] = True
            except Exception as exc:  # pragma: no cover - only on lock regression
                probe["error"] = repr(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=1.5)
        probe["joined"] = not thread.is_alive()

    ctx.fake.submit_hook = hook
    try:
        response = ctx.client.post(
            BASE + "/images/generate",
            json={"prompt": "lock probe", "seed": 1},
            headers=auth(ctx, "producer"),
        )
    finally:
        ctx.fake.submit_hook = None
    assert response.status_code == 202, response.text
    assert probe.get("joined") is True, probe
    assert probe.get("ok") is True, probe


def test_history_reconciles_pending_jobs(ctx):
    created = ctx.client.post(
        BASE + "/images/generate",
        json={"prompt": "reconcile me", "seed": 11},
        headers=auth(ctx, "producer"),
    ).json()
    ctx.fake.complete(
        created["comfy_prompt_id"],
        filename="reconcile.png",
        image=png_bytes(32, 64),
    )
    # No GET /images/jobs/{id}; GET /images/history advances pending jobs.
    history = ctx.client.get(BASE + "/images/history", headers=auth(ctx, "reader"))
    assert history.status_code == 200, history.text
    item = history.json()["jobs"][0]
    assert item["id"] == created["id"]
    assert item["status"] == "completed"
    assert len(item["images"]) == 1
    assert item["images"][0]["width"] == 32 and item["images"][0]["height"] == 64
    assert "workflow_api" not in item
    detail = ctx.client.get(BASE + f"/images/jobs/{created['id']}", headers=auth(ctx, "reader"))
    assert detail.status_code == 200
    assert detail.json()["workflow_api"]
    content = ctx.client.get(item["images"][0]["content_url"], headers=auth(ctx, "reader"))
    assert content.status_code == 200 and content.content == png_bytes(32, 64)


def test_cancel_job_and_safe_interrupt(ctx):
    assert ctx.client.post(BASE + "/images/jobs/x/cancel").status_code == 401

    def create(prompt: str) -> dict:
        response = ctx.client.post(
            BASE + "/images/generate",
            json={"prompt": prompt, "seed": 1},
            headers=auth(ctx, "producer"),
        )
        assert response.status_code == 202, response.text
        return response.json()

    # pending prompt -> /queue delete only, no /interrupt
    job1 = create("cancel pending")
    pid1 = job1["comfy_prompt_id"]
    ctx.fake.queue_pending = [pid1]
    cancelled = ctx.client.post(
        BASE + f"/images/jobs/{job1['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"]["code"] == "cancelled"
    assert body["error"]["details"]["method"] == "queue_delete"
    assert pid1 in ctx.fake.cancelled
    assert ctx.fake.interrupts == 0
    # idempotent second cancel
    again = ctx.client.post(
        BASE + f"/images/jobs/{job1['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert again.status_code == 200 and again.json()["status"] == "cancelled"

    # another prompt is running -> never blind /interrupt
    job2 = create("cancel other running")
    ctx.fake.queue_running = ["someone-elses-prompt"]
    ctx.fake.queue_pending = []
    other = ctx.client.post(
        BASE + f"/images/jobs/{job2['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert other.status_code == 200
    assert other.json()["status"] == "cancelled"
    assert other.json()["error"]["details"]["method"] != "interrupt"
    assert ctx.fake.interrupts == 0

    # own prompt is the current running prompt -> /interrupt is allowed
    job3 = create("cancel own running")
    pid3 = job3["comfy_prompt_id"]
    ctx.fake.queue_running = [pid3]
    ctx.fake.queue_pending = []
    own = ctx.client.post(
        BASE + f"/images/jobs/{job3['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert own.status_code == 200
    assert own.json()["status"] == "cancelled"
    assert own.json()["error"]["details"]["method"] == "interrupt"
    assert ctx.fake.interrupts == 1

    # finished job -> 409 job_not_cancellable
    job4 = create("already done")
    ctx.fake.complete(job4["comfy_prompt_id"], image=png_bytes(16, 16))
    done = ctx.client.get(BASE + f"/images/jobs/{job4['id']}", headers=auth(ctx, "reader"))
    assert done.json()["status"] == "completed"
    conflict = ctx.client.post(
        BASE + f"/images/jobs/{job4['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "job_not_cancellable"

    # reader cannot cancel
    job5 = create("reader forbidden")
    forbidden = ctx.client.post(
        BASE + f"/images/jobs/{job5['id']}/cancel", headers=auth(ctx, "reader")
    )
    assert forbidden.status_code == 403


def test_validate_base_url_loopback_and_remote(monkeypatch):
    assert validate_base_url("http://127.0.0.1:8188/") == "http://127.0.0.1:8188"
    assert validate_base_url("http://localhost:8188") == "http://localhost:8188"
    with pytest.raises(Exception) as excinfo:
        validate_base_url("http://192.168.1.10:8188")
    assert getattr(excinfo.value, "code", None) == "comfyui_egress_blocked"
    monkeypatch.setenv("TELA_COMFYUI_ALLOW_REMOTE", "1")
    assert validate_base_url("http://192.168.1.10:8188") == "http://192.168.1.10:8188"
    with pytest.raises(Exception):
        validate_base_url("ftp://127.0.0.1:8188")
    with pytest.raises(Exception):
        validate_base_url("http://user:pass@127.0.0.1:8188")
