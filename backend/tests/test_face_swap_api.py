"""Endpoint + full-pipeline tests for the video face swap API (mocked ComfyUI, fake media)."""

from __future__ import annotations

import base64
import copy
import email
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.face_api import (
    DEFAULT_MODELS,
    FaceComfyClient,
    build_face_refine_workflow,
    parse_face_report,
    run_job,
)
from app.face_api import migrations as face_migrations
from app.face_api.comfyui import REQUIRED_NODES
from app.face_api.media import parse_probe
from app.face_api.workflow import REPORT_NODE_ID
from app.image_api.comfyui import ComfyUIConfig
from app.library import migrations as library_migrations
from app.main import create_app

BASE = "/api/v1"
TOKEN_SCOPES = {
    "reader": ["read"],
    "producer": ["produce", "read"],
    "admin": ["admin", "read"],
}
SOURCE_PROBE = {
    "width": 1376,
    "height": 768,
    "fps": 24.0,
    "frame_count": 105,
    "duration_ms": 4375.0,
    "video_duration_ms": 4375.0,
    "audio_duration_ms": 4450.0,
    "has_audio": True,
    "video_codec": "h264",
    "audio_codec": "aac",
    "audio_channels": 2,
    "audio_sample_rate": "48000",
}


def object_info_payload() -> dict:
    info: dict = {}
    for name in REQUIRED_NODES.values():
        info[name] = {"input": {"required": {}}}
    info["UNETLoader"]["input"]["required"]["unet_name"] = [[DEFAULT_MODELS["unet"]]]
    info["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [[DEFAULT_MODELS["lora"]]]
    info["CLIPLoader"]["input"]["required"]["clip_name"] = [[DEFAULT_MODELS["clip_name"]]]
    info["VAELoader"]["input"]["required"]["vae_name"] = [
        [DEFAULT_MODELS["video_vae"], DEFAULT_MODELS["audio_vae"]]
    ]
    info["H3FaceTrackCrop"]["input"]["required"]["detector"] = [["face_yolov8m.pt"]]
    return info


def _parse_upload_fields(request: httpx.Request) -> dict:
    """Extract multipart form fields + file part from a /upload/image request."""

    content_type = request.headers.get("content-type", "")
    message = email.message_from_bytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + request.content
    )
    fields: dict = {}
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        if name == "image":
            fields["filename"] = part.get_filename() or ""
            fields["data"] = payload
            fields["content_type"] = part.get_content_type()
        else:
            fields[str(name)] = payload.decode("utf-8", "replace")
    return fields


class FakeFaceComfy:
    """In-memory ComfyUI double for the face swap workflow."""

    def __init__(self):
        self.system_stats = {
            "system": {
                "os": "nt",
                "comfyui_version": "0.48.0",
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
        self.uploads: list[bytes] = []
        self.uploaded_files: list[dict] = []
        self.interrupts = 0
        self.cancelled: list[str] = []
        self.queue_running: list[str] = []
        self.queue_pending: list[str] = []
        self.auto_complete = True
        self.fail_connect = False
        self.upload_error: int | None = None
        self.submit_error: dict | None = None
        self.skip_video_output = False
        self.history_fail_remaining = 0
        self.history_fail_mode = "connect"
        self.history_fail_calls = 0
        self.on_prompt = None
        self.report_text = (
            "subject: largest_face, locked on at frame 0 of 64\n"
            "faces: max 1 in one frame\n"
            "frames=64  face=64 (100%)  body-fallback=0  interpolated=0\n"
            "dropout runs: 0  longest=0 frames\n"
        )

    def submit_payload(self, prompt_id: str, workflow: dict) -> None:
        self.prompts.append({"prompt_id": prompt_id, "workflow": workflow})

    def complete(self, prompt_id: str, *, error_message: str | None = None) -> None:
        if error_message:
            self.history[prompt_id] = {
                "status": {
                    "status_str": "error",
                    "completed": False,
                    "messages": [["execution_error", {"exception_message": error_message, "node_id": "15"}]],
                },
                "outputs": {},
            }
            return
        filename = f"{prompt_id}_00001_.mp4"
        self.images[filename] = f"shot-video-{prompt_id}".encode()
        outputs: dict = {
            REPORT_NODE_ID: {"text": [self.report_text]},
        }
        if not self.skip_video_output:
            outputs["18"] = {
                "gifs": [
                    {
                        "filename": filename,
                        "subfolder": "Tela/faceswap/test",
                        "type": "output",
                        "format": "video/h264-mp4",
                        "frame_rate": 24,
                    }
                ]
            }
        self.history[prompt_id] = {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "outputs": outputs,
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
            self.uploads.append(request.content)
            if self.upload_error is not None:
                return httpx.Response(self.upload_error, text="upload rejected")
            fields = _parse_upload_fields(request)
            name = fields.get("filename") or "ref.png"
            subfolder = fields.get("subfolder") or ""
            self.uploaded_files.append(
                {
                    "name": name,
                    "subfolder": subfolder,
                    "data": fields.get("data", b""),
                    "content_type": fields.get("content_type", ""),
                }
            )
            return httpx.Response(200, json={"name": name, "subfolder": subfolder, "type": "input"})
        if path == "/prompt" and request.method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            if self.submit_error is not None:
                return httpx.Response(self.submit_error["status"], json=self.submit_error["body"])
            self.prompt_counter += 1
            prompt_id = f"fpid-{self.prompt_counter}"
            self.submit_payload(prompt_id, payload["prompt"])
            if self.auto_complete:
                self.complete(prompt_id)
            else:
                self.queue_running.append(prompt_id)
            if self.on_prompt is not None:
                self.on_prompt(prompt_id)
            return httpx.Response(200, json={"prompt_id": prompt_id, "number": self.prompt_counter, "node_errors": {}})
        if path.startswith("/history/"):
            if self.history_fail_remaining > 0:
                self.history_fail_remaining -= 1
                self.history_fail_calls += 1
                if self.history_fail_mode == "timeout":
                    raise httpx.ReadTimeout("history timeout", request=request)
                raise httpx.ConnectError("history connect refused", request=request)
            prompt_id = path.rsplit("/", 1)[-1]
            entry = self.history.get(prompt_id)
            return httpx.Response(200, json={prompt_id: entry} if entry else {})
        if path == "/view":
            filename = request.url.params.get("filename", "")
            data = self.images.get(filename)
            if data is None:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, content=data, headers={"Content-Type": "video/mp4"})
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
            for pid in list(self.queue_running):
                self.cancelled.append(pid)
            self.queue_running = []
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": f"unhandled {path}"})


class FakeFaceMedia:
    """Media adapter double: no ffmpeg, writes tiny placeholder files."""

    def __init__(self):
        self.source_probe = dict(SOURCE_PROBE)
        self.output_probe = dict(SOURCE_PROBE)
        self.face_qa = {
            "frames_src": 105,
            "frames_out": 105,
            "faces_in_output": [
                {"frame": 0, "faces": 1, "box": [10, 10, 60, 60]},
                {"frame": 52, "faces": 1, "box": [12, 10, 62, 60]},
                {"frame": 104, "faces": 1, "box": [14, 10, 64, 60]},
            ],
            "abs_diff_inside_facebox": 12.5,
            "abs_diff_outside_facebox": 1.2,
            "mean_abs_diff_per_frame_avg": 3.1,
            "face_check": {"available": True, "reason": None},
        }
        self.face_qa_reason: str | None = None
        self.assemble_calls: list[dict] = []
        self.score_identity_calls: list[dict] = []
        self.score_identity_payload: dict | None = None
        self.score_identity_reason: str | None = "clip_vision model weights not found in test fixture"
        self.hstack_calls = 0
        self.on_final_probe = None
        self.on_face_qa = None
        self.extract_frame_error: Exception | None = None

    def probe(self, path):
        name = str(path)
        if "final" in name:
            hook = self.on_final_probe
            self.on_final_probe = None
            if hook is not None:
                hook()
            return dict(self.output_probe)
        return dict(self.source_probe)

    def ensure_audio(self, source_path, workdir, probe):
        return str(source_path)

    def assemble(self, shot_paths, source_path, out_path, workdir, *, has_audio, source_audio_codec=None):
        self.assemble_calls.append(
            {
                "shots": [str(item) for item in shot_paths],
                "source": str(source_path),
                "out": str(out_path),
                "has_audio": has_audio,
                "audio_codec": source_audio_codec,
            }
        )
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"final-video-bytes")
        return target

    def measure_psnr(self, source_path, output_path, t_seconds):
        return 41.2

    def run_face_qa(self, source_path, output_path, *, picks):
        hook = self.on_face_qa
        self.on_face_qa = None
        if hook is not None:
            hook()
        return (copy.deepcopy(self.face_qa) if self.face_qa is not None else None), self.face_qa_reason

    def score_identity(self, reference_path, output_path, *, picks, identity_model="clip_vision"):
        self.score_identity_calls.append(
            {
                "reference": str(reference_path),
                "output": str(output_path),
                "picks": list(picks),
                "identity_model": identity_model,
            }
        )
        return (
            copy.deepcopy(self.score_identity_payload) if self.score_identity_payload is not None else None,
            self.score_identity_reason,
        )

    def extract_frame_png(self, path, t_seconds, out_png, *, height=360):
        if self.extract_frame_error is not None:
            raise self.extract_frame_error
        target = Path(out_png)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG\r\n\x1a\nfake-" + Path(path).name.encode() + f"-{t_seconds:.2f}".encode())
        return target

    def stack_pair(self, source_png, output_png, pair_png):
        self.hstack_calls += 1
        target = Path(pair_png)
        target.write_bytes(b"\x89PNG\r\n\x1a\nfake-pair")
        return target


class FakeRuntime:
    def __init__(self):
        self.enqueued: list[str] = []
        self.cancelled: list[str] = []

    def enqueue(self, job_id: str) -> None:
        self.enqueued.append(job_id)

    def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)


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
        fake = FakeFaceComfy()
        media = FakeFaceMedia()
        runtime = FakeRuntime()
        app.state.face_swap_runtime = runtime
        app.state.face_swap_comfy_client = FaceComfyClient(
            ComfyUIConfig(base_url="http://127.0.0.1:8188", poll_timeout=5.0),
            transport=httpx.MockTransport(fake.handler),
        )
        app.state.face_swap_media = media
        app.state.face_swap_poll_interval = 0.001
        app.state.face_swap_poll_timeout = 5.0
        app.state.face_swap_cut_detector = lambda video, threshold: ([64], "pyscenedetect", None)
        yield SimpleNamespace(
            client=client,
            app=app,
            tokens=tokens,
            tmp_path=tmp_path,
            fake=fake,
            media=media,
            runtime=runtime,
        )


def auth(ctx, name: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + ctx.tokens[name]}


def upload(ctx, filename: str, content_type: str, data: bytes) -> str:
    response = ctx.client.post(
        BASE + "/library/uploads",
        headers=auth(ctx, "producer"),
        json={
            "filename": filename,
            "content_type": content_type,
            "data_base64": base64.b64encode(data).decode(),
        },
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def create_job(ctx, body: dict):
    return ctx.client.post(BASE + "/face-swap/jobs", headers=auth(ctx, "producer"), json=body)


def wait_for(predicate, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    return None


def test_face_swap_status_modes_and_missing_resources(ctx):
    response = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["available"] is True and data["ok"] is True
    assert data["server"]["comfyui_version"] == "0.48.0"
    assert all(data["resources"]["nodes"].values())
    assert data["resources"]["missing_nodes"] == []
    assert data["modes"]["refine"]["available"] is True
    assert data["modes"]["swap"]["available"] is True
    assert data["modes"]["replace"]["available"] is False
    assert data["modes"]["replace"]["reserved"] is True
    assert data["defaults"]["denoise"] == {"refine": 0.18, "swap": 0.32}
    assert data["prerequisites"]["ffmpeg"]["available"] in (True, False)
    assert "helper_python" in data["prerequisites"]
    assert any(warning["code"] == "helper_python_not_configured" for warning in data["warnings"])

    assert ctx.client.get(BASE + "/face-swap/status").status_code == 401

    # node missing -> modes unavailable with a reason
    saved = copy.deepcopy(ctx.fake.object_info)
    ctx.fake.object_info.pop("H3FaceStitch")
    missing_node = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader")).json()
    assert missing_node["available"] is True
    assert missing_node["modes"]["refine"]["available"] is False
    assert any("missing nodes" in reason and "h3_face_stitch" in reason for reason in missing_node["modes"]["refine"]["reasons"])

    # default model missing -> modes unavailable
    ctx.fake.object_info = copy.deepcopy(saved)
    ctx.fake.object_info["UNETLoader"]["input"]["required"]["unet_name"] = [["other.safetensors"]]
    missing_model = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader")).json()
    assert missing_model["modes"]["refine"]["available"] is False
    assert any("missing models" in reason and "unet" in reason for reason in missing_model["modes"]["refine"]["reasons"])
    assert missing_model["resources"]["models"]["missing_defaults"][0]["key"] == "unet"

    # ComfyUI unreachable -> 200 with available=false + structured error
    ctx.fake.fail_connect = True
    down = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader"))
    assert down.status_code == 200
    payload = down.json()
    assert payload["available"] is False
    assert payload["error"]["code"] == "comfyui_unavailable"
    assert payload["modes"]["swap"]["available"] is False


def test_create_job_validation_scopes_and_cancel(ctx):
    source_id = upload(ctx, "src.mp4", "video/mp4", b"fake-source-video")
    image_id = upload(ctx, "face.png", "image/png", b"\x89PNG\r\n\x1a\nfake-image")

    # 501 replace placeholder
    replace = create_job(ctx, {"source_video": source_id, "mode": "replace"})
    assert replace.status_code == 501
    assert replace.json()["code"] == "mode_not_implemented"

    # swap requires a reference image
    no_ref = create_job(ctx, {"source_video": source_id, "mode": "swap"})
    assert no_ref.status_code == 422
    assert no_ref.json()["code"] == "invalid_input"

    # validation errors
    assert create_job(ctx, {"source_video": source_id, "mode": "refine", "canvas": 500}).status_code == 422
    assert create_job(ctx, {"source_video": source_id, "mode": "refine", "cuts": [0]}).status_code == 422
    assert create_job(ctx, {"source_video": source_id, "mode": "refine", "denoise": 0.99}).status_code == 422
    assert create_job(ctx, {"source_video": source_id, "mode": "refine", "identity_track": True}).status_code == 422
    assert (
        create_job(ctx, {"source_video": source_id, "mode": "refine", "identity_model": "insightface"}).status_code
        == 422
    )
    assert create_job(ctx, {"source_video": "asset_missing", "mode": "refine"}).status_code == 404
    wrong_kind = create_job(ctx, {"source_video": image_id, "mode": "refine"})
    assert wrong_kind.status_code == 422
    bad_ref = create_job(ctx, {"source_video": source_id, "mode": "swap", "reference_image": source_id})
    assert bad_ref.status_code == 422
    # read scope cannot create
    forbidden = ctx.client.post(
        BASE + "/face-swap/jobs",
        headers=auth(ctx, "reader"),
        json={"source_video": source_id, "mode": "refine"},
    )
    assert forbidden.status_code == 403
    assert ctx.runtime.enqueued == []

    # valid refine job
    created = create_job(ctx, {"source_video": source_id, "mode": "refine", "auto_shot_split": True})
    assert created.status_code == 202, created.text
    job = created.json()
    assert job["id"].startswith("fswap_")
    assert job["status"] == "queued"
    assert job["mode"] == "refine"
    assert job["params"]["denoise"] == 0.18
    assert job["params"]["steps"] == 8
    assert job["params"]["canvas"] == 512
    assert job["reference_source"] == "self"
    assert job["progress"]["stage"] == "queued"
    assert ctx.runtime.enqueued == [job["id"]]

    fetched = ctx.client.get(BASE + f"/face-swap/jobs/{job['id']}", headers=auth(ctx, "reader"))
    assert fetched.status_code == 200
    assert fetched.json()["id"] == job["id"]

    history = ctx.client.get(BASE + "/face-swap/history?limit=5", headers=auth(ctx, "reader")).json()
    assert history["count"] == 1 and history["jobs"][0]["id"] == job["id"]
    assert ctx.client.get(BASE + "/face-swap/history?status=bogus", headers=auth(ctx, "reader")).status_code == 422

    cancelled = ctx.client.post(
        BASE + f"/face-swap/jobs/{job['id']}/cancel", headers=auth(ctx, "producer")
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"]["code"] == "cancelled"
    assert ctx.runtime.cancelled == [job["id"]]
    # repeat cancel is idempotent
    again = ctx.client.post(BASE + f"/face-swap/jobs/{job['id']}/cancel", headers=auth(ctx, "producer"))
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
    # read scope cannot cancel
    assert (
        ctx.client.post(BASE + f"/face-swap/jobs/{job['id']}/cancel", headers=auth(ctx, "reader")).status_code
        == 403
    )

    # completed job is not cancellable -> 409
    second = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    with ctx.app.state.db.write() as db:
        db.execute("UPDATE face_swap_job SET status='completed' WHERE id=?", (second["id"],))
    conflict = ctx.client.post(BASE + f"/face-swap/jobs/{second['id']}/cancel", headers=auth(ctx, "producer"))
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "job_not_cancellable"
    assert ctx.client.get(BASE + "/face-swap/jobs/nope", headers=auth(ctx, "reader")).status_code == 404


def test_create_swap_job_uses_new_032_denoise_default(ctx):
    source_id = upload(ctx, "src.mp4", "video/mp4", b"fake-source-video")
    ref_id = upload(ctx, "ref.png", "image/png", b"\x89PNG\r\n\x1a\nfake-ref")
    # Old clients omitting denoise get the new lower swap default.
    created = create_job(
        ctx,
        {"source_video": source_id, "mode": "swap", "reference_image": ref_id},
    )
    assert created.status_code == 202, created.text
    job = created.json()
    assert job["params"]["denoise"] == 0.32
    assert job["params"]["identity_model"] == "clip_vision"
    # Explicit values (including the old 0.40) are still honoured.
    explicit = create_job(
        ctx,
        {"source_video": source_id, "mode": "swap", "reference_image": ref_id, "denoise": 0.4},
    )
    assert explicit.status_code == 202
    assert explicit.json()["params"]["denoise"] == 0.4


def test_create_job_idempotency_key(ctx):
    source_id = upload(ctx, "idem.mp4", "video/mp4", b"fake-idem-source")
    body = {"source_video": source_id, "mode": "refine", "auto_shot_split": False}
    headers = {**auth(ctx, "producer"), "Idempotency-Key": "face-swap-key-1"}
    first = ctx.client.post(BASE + "/face-swap/jobs", headers=headers, json=body)
    assert first.status_code == 202, first.text
    replay = ctx.client.post(BASE + "/face-swap/jobs", headers=headers, json=body)
    assert replay.status_code == 202
    assert replay.json()["id"] == first.json()["id"]
    assert ctx.runtime.enqueued == [first.json()["id"]]
    conflict = ctx.client.post(
        BASE + "/face-swap/jobs",
        headers=headers,
        json={**body, "denoise": 0.3},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"
    blank = ctx.client.post(
        BASE + "/face-swap/jobs",
        headers={**auth(ctx, "producer"), "Idempotency-Key": "   "},
        json=body,
    )
    assert blank.status_code == 422


def test_full_pipeline_swap_with_mock_comfyui(ctx):
    source_id = upload(ctx, "twoshot.mp4", "video/mp4", b"fake-two-shot-source")
    ref_id = upload(ctx, "ref.png", "image/png", b"\x89PNG\r\n\x1a\nref-face")
    created = create_job(
        ctx,
        {
            "source_video": source_id,
            "mode": "swap",
            "reference_image": ref_id,
            "auto_shot_split": True,
            "denoise": 0.35,
            "steps": 8,
            "seed": 42,
            "canvas": 512,
            "crop_factor": 2.5,
            "consent_confirmed": True,
        },
    )
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]

    run_job(ctx.app.state, job_id)

    response = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["status"] == "completed", job
    assert job["cuts"] == [64] and job["cuts_method"] == "pyscenedetect"
    assert job["reference_source"] == "uploaded"
    assert len(job["shots"]) == 2
    first, second = job["shots"]
    assert (first["start_frame"], first["end_frame"], first["frame_count"]) == (0, 64, 64)
    assert (second["start_frame"], second["end_frame"], second["frame_count"]) == (64, 105, 41)
    for shot in (first, second):
        assert shot["status"] == "completed"
        assert shot["face_count"] == 1
        assert shot["redrawn"] is True
        assert shot["duration_ms"] is not None and shot["duration_ms"] >= 0
        assert shot["ref_source"] == "uploaded"
        assert shot["params"]["denoise"] == 0.35
        assert shot["report_parsed"]["found_frames"] == 64
        # Report has no "lost:" line; the parser/pipeline must still fill 0.
        assert shot["report_parsed"]["lost_frames"] == 0
        assert shot["lost_frames"] == 0
        assert "_output_file" not in shot
    assert first["params"]["seed"] == 42 and second["params"]["seed"] == 43

    # ComfyUI interactions: one upload, two serial prompts with the right slices
    assert len(ctx.fake.uploads) == 1
    assert b"ref-face" in ctx.fake.uploads[0]
    assert len(ctx.fake.prompts) == 2
    wf0 = ctx.fake.prompts[0]["workflow"]
    wf1 = ctx.fake.prompts[1]["workflow"]
    assert wf0["1"]["inputs"]["skip_first_frames"] == 0
    assert wf0["1"]["inputs"]["frame_load_cap"] == 64
    assert wf1["1"]["inputs"]["skip_first_frames"] == 64
    assert wf1["1"]["inputs"]["frame_load_cap"] == 41
    assert wf0["3"]["class_type"] == "LoadImage"
    assert wf0["3"]["inputs"]["image"] == f"tela_faceswap/{job_id}/ref.png"
    assert wf0["2"]["inputs"]["cut_detection"] == "none"
    assert wf0["17"]["inputs"]["feather"] == 24
    assert wf0["12"]["inputs"]["denoise"] == 0.35
    assert wf0[REPORT_NODE_ID]["class_type"] == "PreviewAny"
    assert wf0["18"]["inputs"]["format"] == "video/h264-mp4"

    # output + comparison assets
    output = job["output"]
    assert output["asset_id"].startswith("vid_")
    assert output["content_type"] == "video/mp4"
    assert output["width"] == 1376 and output["height"] == 768 and output["frame_count"] == 105
    assert output["content_url"] == f"/api/v1/library/assets/{output['asset_id']}/content"
    assert len(job["comparisons"]) == 3
    for entry in job["comparisons"]:
        assert entry["source_asset_id"] and entry["output_asset_id"] and entry["pair_asset_id"]
        assert entry["source_content_url"].endswith("/content")
    assert len(job["artifacts"]) == 1 + 3 * 3

    # library asset stored with metadata and downloadable bytes
    stored = ctx.client.get(BASE + f"/library/assets/{output['asset_id']}", headers=auth(ctx, "reader"))
    assert stored.status_code == 200
    asset = stored.json()
    assert asset["kind"] == "video" and asset["source"] == "face_swap"
    assert asset["metadata"]["synthetic_face"] is True
    assert asset["metadata"]["mode"] == "swap"
    assert asset["metadata"]["consent_confirmed"] is True
    assert asset["metadata"]["shots"][0]["face_count"] == 1
    content = ctx.client.get(BASE + f"/library/assets/{output['asset_id']}/content", headers=auth(ctx, "reader"))
    assert content.status_code == 200
    assert content.content == b"final-video-bytes"

    # QA report
    qa = job["qa"]
    assert qa["status"] == "ok" and qa["verdict"] == "pass"
    assert qa["checks"]["resolution_match"] is True
    assert qa["checks"]["fps_match"] is True
    assert qa["checks"]["frame_count_match"] is True
    assert qa["checks"]["audio_preserved"] is True
    assert qa["checks"]["audio_duration_ok"] is True
    assert qa["checks"]["inside_changed"] is True
    assert qa["checks"]["outside_diff_ok"] is True
    assert qa["checks"]["faces_detected_in_output"] is True
    assert qa["metrics"]["face"]["abs_diff_outside_facebox"] == 1.2
    assert qa["metrics"]["face"]["abs_diff_inside_facebox"] == 12.5
    assert len(qa["metrics"]["psnr_samples"]) == 3
    assert qa["metrics"]["identity_similarity"]["available"] is False
    assert qa["metrics"]["identity_similarity"]["identity_model"] == "clip_vision"
    assert qa["metrics"]["identity_similarity"]["identity_score"] is None
    assert "test fixture" in qa["metrics"]["identity_similarity"]["reason"]
    assert qa["identity_score"] is None
    assert len(ctx.media.score_identity_calls) == 1
    assert ctx.media.score_identity_calls[0]["picks"] == [0, 52, 104]
    assert ctx.media.score_identity_calls[0]["identity_model"] == "clip_vision"

    # progress final state + assemble call + history + workdir cleanup
    assert job["progress"]["stage"] == "completed" and job["progress"]["percent"] == 100
    assert job["progress"]["shot_index"] == 2 and job["progress"]["shot_total"] == 2
    assert len(ctx.media.assemble_calls) == 1
    assert ctx.media.assemble_calls[0]["has_audio"] is True
    assert len(ctx.media.assemble_calls[0]["shots"]) == 2
    assert ctx.media.hstack_calls == 3
    assert job["duration_ms"] is not None
    history = ctx.client.get(BASE + "/face-swap/history?status=completed", headers=auth(ctx, "reader")).json()
    assert history["count"] == 1 and history["jobs"][0]["id"] == job_id
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_pipeline_identity_score_reported_when_available(ctx):
    source_id = upload(ctx, "twoshot.mp4", "video/mp4", b"fake-two-shot-source")
    ref_id = upload(ctx, "ref.png", "image/png", b"\x89PNG\r\n\x1a\nref-face")
    ctx.media.score_identity_payload = {
        "available": True,
        "identity_model": "clip_vision",
        "method": "clip_vision_cosine",
        "model": "dino_v3_vit_h.safetensors",
        "identity_score": 0.83,
        "samples": 3,
    }
    created = create_job(
        ctx,
        {
            "source_video": source_id,
            "mode": "swap",
            "reference_image": ref_id,
            "consent_confirmed": True,
        },
    )
    assert created.status_code == 202, created.text
    run_job(ctx.app.state, created.json()["id"])
    job = ctx.client.get(BASE + f"/face-swap/jobs/{created.json()['id']}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed", job
    qa = job["qa"]
    assert qa["verdict"] == "pass"
    assert qa["identity_score"] == 0.83
    similarity = qa["metrics"]["identity_similarity"]
    assert similarity["available"] is True
    assert similarity["identity_model"] == "clip_vision"
    assert similarity["identity_score"] == 0.83
    assert similarity["method"] == "clip_vision_cosine"
    assert len(ctx.media.score_identity_calls) == 1
    call = ctx.media.score_identity_calls[0]
    assert call["identity_model"] == "clip_vision"
    assert call["reference"].endswith("ref.png")
    assert call["output"].endswith("final.mp4")
    assert call["picks"] == [0, 52, 104]


def test_pipeline_refine_self_and_manual_cuts(ctx):
    source_id = upload(ctx, "single.mp4", "video/mp4", b"fake-source")
    # refine without reference, auto_shot_split off -> one shot, self face crop
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: pytest.fail("auto detector must not run")
    created = create_job(
        ctx,
        {"source_video": source_id, "mode": "refine", "auto_shot_split": False, "seed": 7},
    ).json()
    run_job(ctx.app.state, created["id"])
    job = ctx.client.get(BASE + f"/face-swap/jobs/{created['id']}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed", job
    assert job["cuts"] == [] and job["cuts_method"] == "single_shot"
    assert len(job["shots"]) == 1
    assert job["shots"][0]["ref_source"] == "self"
    assert job["shots"][0]["params"]["denoise"] == 0.18
    assert job["shots"][0]["params"]["seed"] == 7
    assert ctx.fake.uploads == []
    wf = ctx.fake.prompts[0]["workflow"]
    assert wf["3"]["class_type"] == "ImageFromBatch"
    assert wf["3"]["inputs"]["image"] == ["2", 0]
    assert wf["1"]["inputs"]["frame_load_cap"] == 105
    assert job["reference_source"] == "self"
    assert job["qa"]["metrics"]["identity_similarity"]["available"] is False
    assert "refine" in job["qa"]["metrics"]["identity_similarity"]["reason"]
    assert ctx.media.score_identity_calls == []

    # manual cuts override automatic detection
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: pytest.fail("auto detector must not run")
    manual = create_job(
        ctx,
        {
            "source_video": source_id,
            "mode": "refine",
            "auto_shot_split": False,
            "cuts": [64],
            "shot_options": [{"shot": 1, "denoise": 0.25, "face_select": "centre_most"}],
        },
    ).json()
    run_job(ctx.app.state, manual["id"])
    manual_job = ctx.client.get(BASE + f"/face-swap/jobs/{manual['id']}", headers=auth(ctx, "reader")).json()
    assert manual_job["status"] == "completed", manual_job
    assert manual_job["cuts"] == [64] and manual_job["cuts_method"] == "manual"
    assert [(s["start_frame"], s["end_frame"]) for s in manual_job["shots"]] == [(0, 64), (64, 105)]
    assert manual_job["shots"][0]["params"]["denoise"] == 0.18
    assert manual_job["shots"][1]["params"]["denoise"] == 0.25
    assert manual_job["shots"][1]["params"]["face_select"] == "centre_most"

    # invalid manual cut (beyond frame count) fails the job clearly
    invalid = create_job(
        ctx,
        {"source_video": source_id, "mode": "refine", "auto_shot_split": False, "cuts": [999]},
    ).json()
    run_job(ctx.app.state, invalid["id"])
    failed = ctx.client.get(BASE + f"/face-swap/jobs/{invalid['id']}", headers=auth(ctx, "reader")).json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "invalid_cuts"
    assert failed["progress"]["stage"] == "failed"


def test_pipeline_error_mapping(ctx):
    source_id = upload(ctx, "src.mp4", "video/mp4", b"fake-source")

    # workflow submit rejection
    ctx.fake.submit_error = {
        "status": 400,
        "body": {"error": {"message": "invalid prompt: node 2 missing input"}, "node_errors": {"2": "missing"}},
    }
    job1 = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, job1["id"])
    failed1 = ctx.client.get(BASE + f"/face-swap/jobs/{job1['id']}", headers=auth(ctx, "reader")).json()
    assert failed1["status"] == "failed"
    assert failed1["error"]["code"] == "comfyui_workflow_error"
    assert "node_errors" in failed1["error"]["details"]
    ctx.fake.submit_error = None

    # OOM during execution
    ctx.fake.auto_complete = False
    job2 = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    started = threading.Thread(target=lambda: (_wait_then_fail(ctx, job2["id"])), daemon=True)
    started.start()
    wait_for(
        lambda: (
            ctx.client.get(BASE + f"/face-swap/jobs/{job2['id']}", headers=auth(ctx, "reader"))
            .json()
            .get("comfy_prompt_id")
        )
    )
    # complete with OOM then let run_job finish
    prompt_id = ctx.client.get(BASE + f"/face-swap/jobs/{job2['id']}", headers=auth(ctx, "reader")).json()[
        "comfy_prompt_id"
    ]
    ctx.fake.complete(prompt_id, error_message="CUDA out of memory. Tried to allocate 4.0 GiB")
    started.join(timeout=3)
    failed2 = ctx.client.get(BASE + f"/face-swap/jobs/{job2['id']}", headers=auth(ctx, "reader")).json()
    assert failed2["status"] == "failed"
    assert failed2["error"]["code"] == "comfyui_out_of_memory"
    assert "显存不足" in failed2["error"]["message"]
    assert failed2["shots"][0]["status"] == "failed"
    assert not (ctx.tmp_path / "temp" / "face-swap" / job2["id"]).exists()
    ctx.fake.auto_complete = True

    # ComfyUI unreachable
    ctx.fake.fail_connect = True
    job3 = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, job3["id"])
    failed3 = ctx.client.get(BASE + f"/face-swap/jobs/{job3['id']}", headers=auth(ctx, "reader")).json()
    assert failed3["status"] == "failed"
    assert failed3["error"]["code"] == "comfyui_unavailable"
    ctx.fake.fail_connect = False

    # timeout (history never completes)
    ctx.fake.auto_complete = False
    ctx.app.state.face_swap_poll_timeout = 0.05
    job4 = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, job4["id"])
    failed4 = ctx.client.get(BASE + f"/face-swap/jobs/{job4['id']}", headers=auth(ctx, "reader")).json()
    assert failed4["status"] == "failed"
    assert failed4["error"]["code"] == "comfyui_timeout"
    ctx.app.state.face_swap_poll_timeout = 5.0
    ctx.fake.auto_complete = True

    # completion without a video output
    ctx.fake.skip_video_output = True
    job5 = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, job5["id"])
    failed5 = ctx.client.get(BASE + f"/face-swap/jobs/{job5['id']}", headers=auth(ctx, "reader")).json()
    assert failed5["status"] == "failed"
    assert failed5["error"]["code"] == "comfyui_no_output"
    ctx.fake.skip_video_output = False


def _wait_then_fail(ctx, job_id: str) -> None:
    run_job(ctx.app.state, job_id)


def test_cancel_running_job_interrupts_own_prompt(ctx):
    source_id = upload(ctx, "src.mp4", "video/mp4", b"fake-source")
    ctx.fake.auto_complete = False
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]
    worker = threading.Thread(target=lambda: run_job(ctx.app.state, job_id), daemon=True)
    worker.start()
    prompt_id = wait_for(
        lambda: (
            ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader"))
            .json()
            .get("comfy_prompt_id")
        ),
        timeout=3.0,
    )
    assert prompt_id
    assert ctx.fake.queue_running == [prompt_id]
    cancelled = ctx.client.post(BASE + f"/face-swap/jobs/{job_id}/cancel", headers=auth(ctx, "producer"))
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"]["code"] == "cancelled"
    assert body["error"]["details"]["method"] == "interrupt"
    assert body["error"]["details"]["cancelled_by"] == "producer"
    assert ctx.fake.interrupts >= 1
    assert prompt_id in ctx.fake.cancelled
    worker.join(timeout=3)
    final = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert final["status"] == "cancelled"
    assert final["shots"][0]["status"] == "cancelled"
    assert final["output"] is None
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_qa_warn_without_face_helper_and_geometry_mismatch(ctx):
    source_id = upload(ctx, "src.mp4", "video/mp4", b"fake-source")
    ctx.media.face_qa = None
    ctx.media.face_qa_reason = "face QA helper not configured"
    ctx.media.output_probe = {**SOURCE_PROBE, "frame_count": 103, "fps": 25.0}
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    job = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, job["id"])
    result = ctx.client.get(BASE + f"/face-swap/jobs/{job['id']}", headers=auth(ctx, "reader")).json()
    assert result["status"] == "completed"
    qa = result["qa"]
    assert qa["status"] == "partial"
    assert qa["verdict"] == "warn"
    assert qa["checks"]["fps_match"] is False
    assert qa["checks"]["frame_count_match"] is False
    assert qa["checks"]["frame_count_delta"] == -2
    assert any("face QA helper not configured" in warning for warning in qa["warnings"])
    assert any("帧率" in warning for warning in qa["warnings"])
    assert any("帧数" in warning for warning in qa["warnings"])
    assert qa["face_check"]["available"] is False


def test_pipeline_silent_source_adds_track_and_keeps_no_audio_output(ctx):
    source_id = upload(ctx, "silent.mp4", "video/mp4", b"fake-silent-source")
    ctx.media.source_probe = {**SOURCE_PROBE, "has_audio": False, "audio_codec": None}
    ctx.media.output_probe = {**SOURCE_PROBE, "has_audio": False, "audio_codec": None}
    ctx.media.face_qa = {
        "faces_in_output": [{"frame": 0, "faces": 1}],
        "abs_diff_inside_facebox": 5.0,
        "abs_diff_outside_facebox": 0.5,
    }
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, created["id"])
    job = ctx.client.get(BASE + f"/face-swap/jobs/{created['id']}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed", job
    assert ctx.media.assemble_calls[0]["has_audio"] is False
    assert job["qa"]["checks"]["audio_preserved"] is True
    assert job["qa"]["verdict"] == "pass"


def test_default_runtime_processes_job_in_background(ctx):
    # Remove the fake runtime override: POST should start the real worker queue
    # and complete the job asynchronously without any network/GPU.
    delattr(ctx.app.state, "face_swap_runtime")
    source_id = upload(ctx, "bg.mp4", "video/mp4", b"fake-bg-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]
    runtime = getattr(ctx.app.state, "face_swap_runtime_default", None)
    assert runtime is not None
    try:
        final = wait_for(
            lambda: (
                (lambda payload: payload if payload.get("status") in ("completed", "failed") else None)(
                    ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
                )
            ),
            timeout=5.0,
        )
        assert final is not None, "background job did not reach a terminal state"
        assert final["status"] == "completed", final
        assert final["output"]["asset_id"].startswith("vid_")
    finally:
        runtime.shutdown()


def test_status_warns_for_remote_comfyui(ctx):
    ctx.fake.fail_connect = False
    remote = FaceComfyClient(
        ComfyUIConfig(base_url="http://10.20.30.40:8188", poll_timeout=5.0),
        transport=httpx.MockTransport(ctx.fake.handler),
    )
    ctx.app.state.face_swap_comfy_client = remote
    response = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader"))
    assert response.status_code == 200, response.text
    warnings = response.json()["warnings"]
    assert any(warning["code"] == "comfyui_remote_source_path" for warning in warnings)


def test_submit_then_immediate_cancel_cancels_prompt(ctx):
    source_id = upload(ctx, "race.mp4", "video/mp4", b"fake-race-source")
    created = create_job(
        ctx, {"source_video": source_id, "mode": "refine", "auto_shot_split": False}
    ).json()
    job_id = created["id"]
    ctx.fake.auto_complete = False

    def cancel_in_submit(prompt_id: str) -> None:
        with ctx.app.state.db.write() as db:
            db.execute(
                "UPDATE face_swap_job SET status='cancelled', cancel_requested=1 WHERE id=?",
                (job_id,),
            )

    ctx.fake.on_prompt = cancel_in_submit
    run_job(ctx.app.state, job_id)

    # The cancel landed before the worker persisted comfy_prompt_id; the worker
    # must still cancel the prompt it just submitted.
    assert len(ctx.fake.prompts) == 1
    submitted_prompt = ctx.fake.prompts[0]["prompt_id"]
    assert submitted_prompt in ctx.fake.cancelled
    assert ctx.fake.interrupts == 1
    final = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert final["status"] == "cancelled"
    assert final["comfy_prompt_id"] == submitted_prompt
    assert final["shots"][0]["status"] == "cancelled"
    assert final["output"] is None
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_history_poll_transient_failure_retries_then_completes(ctx):
    source_id = upload(ctx, "retry.mp4", "video/mp4", b"fake-retry-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    ctx.fake.history_fail_remaining = 2
    ctx.fake.history_fail_mode = "connect"
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    run_job(ctx.app.state, created["id"])
    job = ctx.client.get(BASE + f"/face-swap/jobs/{created['id']}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed", job
    assert ctx.fake.history_fail_calls == 2
    assert ctx.fake.interrupts == 0
    assert job["shots"][0]["status"] == "completed"
    assert job["output"]["asset_id"].startswith("vid_")


def test_history_poll_persistent_failure_fails_and_cancels_prompt(ctx):
    source_id = upload(ctx, "pollfail.mp4", "video/mp4", b"fake-pollfail-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    ctx.app.state.face_swap_history_retries = 4
    ctx.fake.auto_complete = False
    ctx.fake.history_fail_remaining = 4
    ctx.fake.history_fail_mode = "timeout"
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "comfyui_timeout"
    assert job["error"]["details"]["history_retry_exhausted"] is True
    assert job["error"]["details"]["history_attempts"] == 4
    assert ctx.fake.history_fail_calls == 4
    submitted_prompt = ctx.fake.prompts[0]["prompt_id"]
    assert submitted_prompt in ctx.fake.cancelled
    assert ctx.fake.interrupts == 1
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_qa_failure_cleans_orphan_assets_and_workdir(ctx):
    source_id = upload(ctx, "qafail.mp4", "video/mp4", b"fake-qafail-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]
    ctx.media.extract_frame_error = OSError("disk full while writing compare frame")
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "face_swap_failed"
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT id FROM library_asset WHERE source IN ('face_swap','face_swap_compare')"
        ).fetchall()
    assert rows == []
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()
    video_dir = ctx.tmp_path / "library" / "videos" / "face_swap"
    assert not video_dir.exists() or not any(video_dir.iterdir())


def test_cancel_during_qa_cleans_orphan_assets_and_workdir(ctx):
    source_id = upload(ctx, "qacancel.mp4", "video/mp4", b"fake-qacancel-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]

    def cancel_when_probing_final() -> None:
        with ctx.app.state.db.write() as db:
            db.execute(
                "UPDATE face_swap_job SET status='cancelled', cancel_requested=1 WHERE id=?",
                (job_id,),
            )

    ctx.media.on_final_probe = cancel_when_probing_final
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "cancelled"
    assert job["output"] is None
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT id FROM library_asset WHERE source IN ('face_swap','face_swap_compare')"
        ).fetchall()
    assert rows == []
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_cancel_after_qa_before_finalize_cleans_assets_and_workdir(ctx):
    source_id = upload(ctx, "latecancel.mp4", "video/mp4", b"fake-latecancel-source")
    ctx.app.state.face_swap_cut_detector = lambda video, threshold: ([], "single_shot", None)
    created = create_job(ctx, {"source_video": source_id, "mode": "refine"}).json()
    job_id = created["id"]

    def cancel_after_qa() -> None:
        with ctx.app.state.db.write() as db:
            db.execute(
                "UPDATE face_swap_job SET status='cancelled', cancel_requested=1 WHERE id=?",
                (job_id,),
            )

    ctx.media.on_face_qa = cancel_after_qa
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "cancelled"
    assert job["output"] is None
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT id FROM library_asset WHERE source IN ('face_swap','face_swap_compare')"
        ).fetchall()
    assert rows == []
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_startup_recovery_marks_orphan_jobs_failed(tmp_path):
    settings = Settings(data_root=tmp_path)
    orphan_id = "fswap_orphan_restart"
    workdir = tmp_path / "temp" / "face-swap" / orphan_id
    workdir.mkdir(parents=True)
    (workdir / "shot_01.mp4").write_bytes(b"partial")
    video_file = tmp_path / "library" / "videos" / "face_swap" / "vid_orphan.mp4"
    video_file.parent.mkdir(parents=True)
    video_file.write_bytes(b"partial-video")
    app1 = create_app(settings)
    with TestClient(app1, client=("127.0.0.1", 50000)):
        with app1.state.db.write() as db:
            face_migrations.apply(db)
            library_migrations.apply(db)
            db.execute(
                "INSERT INTO face_swap_job(id,status,mode,progress_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (orphan_id, "rendering", "refine", json.dumps({"stage": "rendering", "percent": 46}), "2026-12-23T00:00:00+00:00", "2026-12-23T00:00:00+00:00"),
            )
            db.execute(
                "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,source,"
                "license_status,tags_json,metadata_json,status,version,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "vid_orphan",
                    "video",
                    "face_swap_orphan.mp4",
                    "video/mp4",
                    13,
                    "d" * 64,
                    "library/videos/face_swap/vid_orphan.mp4",
                    "face_swap",
                    "unverified",
                    "[]",
                    json.dumps({"job_id": orphan_id, "synthetic_face": True}),
                    "active",
                    1,
                    "2026-12-23T00:00:00+00:00",
                    "2026-12-23T00:00:00+00:00",
                ),
            )

    # Second app startup runs lifespan orphan recovery.
    app2 = create_app(settings)
    with TestClient(app2, client=("127.0.0.1", 50000)):
        with app2.state.db.connect() as db:
            row = dict(db.execute("SELECT * FROM face_swap_job WHERE id=?", (orphan_id,)).fetchone())
            asset = db.execute("SELECT id FROM library_asset WHERE id=?", ("vid_orphan",)).fetchone()
        assert row["status"] == "failed"
        error = json.loads(row["error_json"])
        assert error["code"] == "interrupted_by_restart"
        assert error["details"]["previous_status"] == "rendering"
        progress = json.loads(row["progress_json"])
        assert progress["stage"] == "failed"
        assert asset is None
        assert not workdir.exists()
        assert not video_file.exists()


def test_workflow_builder_matches_parse_roundtrip():
    # keep the workflow builder + report parser import surface exercised from tests
    wf, eff = build_face_refine_workflow(
        {
            "mode": "refine",
            "denoise": 0.2,
            "steps": 8,
            "seed": 1,
            "canvas": 512,
            "canvas_mode": "manual",
            "crop_factor": 2.5,
            "feather": 24,
            "mask_dilation": 24,
            "colour_match": 1.0,
            "blend": 1.0,
            "confidence": 0.35,
            "smooth_window": 21,
            "size_smooth_window": 51,
            "face_select": "largest_face",
            "face_select_index": 0,
            "identity_track": False,
            "identity_model": "clip_vision",
            "detector": "face_yolov8m.pt",
            "prompt": "",
            "unet": DEFAULT_MODELS["unet"],
            "lora": None,
            "clip_name": DEFAULT_MODELS["clip_name"],
            "video_vae": DEFAULT_MODELS["video_vae"],
            "audio_vae": DEFAULT_MODELS["audio_vae"],
        },
        {"index": 0, "start_frame": 0, "frame_count": 10},
        source_video_path="src.mp4",
        reference_image_name=None,
        filename_prefix="p",
        fps=24.0,
    )
    assert wf["12"]["inputs"]["denoise"] == 0.2
    assert eff["seed"] == 1
    assert parse_face_report("faces: max 1 in one frame")["faces_max"] == 1
    assert parse_probe({"streams": [], "format": {}})["frame_count"] == 0
