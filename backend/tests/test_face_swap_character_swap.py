"""Tests for the official H3 character-swap v1.1 pipeline (mock ComfyUI, no GPU)."""

from __future__ import annotations

import base64
import copy
import email
import importlib.util
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_face_swap_api import (
    BASE,
    TOKEN_SCOPES,
    FakeFaceComfy,
    FakeFaceMedia,
    FakeRuntime,
    auth,
    create_job,
    wait_for,
)
from test_qa_support import FFMPEG_BIN, FFPROBE_BIN, real_ffmpeg, run_ffmpeg

from app.core.auth import provision
from app.core.config import Settings
from app.face_api import (
    CHARACTER_SWAP_MODELS,
    FaceComfyClient,
    align_frame_count_17n5,
    build_body_swap_prompt,
    build_character_swap_workflow,
    parse_face_resources,
    resolve_params,
    run_job,
)
from app.face_api.character_swap import (
    ANATOMY_SYSTEM_PROMPT,
    BODY_SWAP_PROMPT_TEMPLATE,
    PIKA_TURBO_SIGMAS_6,
    default_action,
    normalize_source_video_input,
    snap_dimension,
)
from app.face_api.character_swap import DEFAULT_MODELS as CS_MODELS
from app.face_api.comfyui import (
    REQUIRED_NODES,
    UPLOAD_VIDEO_EXTENSIONS,
    sanitize_upload_filename,
    sanitize_upload_subfolder,
)
from app.face_api.media import MediaTools
from app.face_api.runner import CommandResult, MediaCommandError
from app.face_api.schemas import FaceSwapJobRequest
from app.face_api.workflow import DEFAULT_MODELS as FACE_REFINE_MODELS
from app.image_api.comfyui import ComfyUIConfig
from app.main import create_app

SOURCE_PROBE_107 = {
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

PASSING_IDENTITY = {
    "available": True,
    "identity_model": "arcface",
    "model": "w600k_r50.onnx",
    "frames_total": 107,
    "frames_with_face": 107,
    "cos_ref_vs_output": {"n": 107, "mean": 0.433, "median": 0.376},
    "cos_source_vs_output": {"n": 105, "mean": 0.127, "median": 0.132},
    "cos_source_vs_ref": {"n": 105, "mean": 0.057, "median": 0.046},
    "source_face_ssim": {"n": 105, "mean": 0.348, "median": 0.372, "min": 0.2, "max": 0.526},
    "contrast_mean": 0.305,
    "contrast_median": 0.244,
    "identity_pass": True,
    "source_changed": True,
    "pass": True,
    "identity_score": 0.433,
    "strata": {
        "large_face": {"n": 43, "pass": True},
        "small_face": {"n": 64, "pass": True},
    },
    "checks": {
        "detection_rate": {"value": 1.0, "threshold": 0.95, "pass": True},
        "source_face_ssim_max": {"value": 0.348, "threshold": 0.65, "pass": True},
    },
}


def character_object_info() -> dict:
    info: dict = {}
    for name in REQUIRED_NODES.values():
        info[name] = {"input": {"required": {}}}
    info["TextGenerateV2"] = {"input": {"required": {}}}
    info["StringConcatenate"] = {"input": {"required": {}}}
    info["UNETLoader"]["input"]["required"]["unet_name"] = [[CS_MODELS["unet"]]]
    info["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [
        [CS_MODELS["turbo_lora"], CS_MODELS["swap_lora"], FACE_REFINE_MODELS["lora"]]
    ]
    info["CLIPLoader"]["input"]["required"]["clip_name"] = [
        [CS_MODELS["clip_name"], CS_MODELS["prompt_clip_name"], FACE_REFINE_MODELS["clip_name"]]
    ]
    info["VAELoader"]["input"]["required"]["vae_name"] = [[CS_MODELS["video_vae"], CS_MODELS["audio_vae"]]]
    info["H3FaceTrackCrop"]["input"]["required"]["detector"] = [["face_yolov8m.pt"]]
    return info


class FakeCharacterMedia(FakeFaceMedia):
    def __init__(self):
        super().__init__()
        self.source_probe = dict(SOURCE_PROBE_107)
        self.output_probe = {**SOURCE_PROBE_107, "frame_count": 105, "duration_ms": 4375.0}
        self.score_identity_arcface_calls: list[dict] = []
        self.arcface_payload: dict | None = copy.deepcopy(PASSING_IDENTITY)
        self.arcface_reason: str | None = None
        self.probe_fail_remaining = 0

    def probe(self, path):
        if self.probe_fail_remaining > 0:
            self.probe_fail_remaining -= 1
            raise MediaCommandError("ffprobe failed (simulated preflight fail-open)")
        return super().probe(path)

    def assemble(self, shot_paths, source_path, out_path, workdir, *, has_audio, source_audio_codec=None, max_frames=None):
        target = super().assemble(
            shot_paths,
            source_path,
            out_path,
            workdir,
            has_audio=has_audio,
            source_audio_codec=source_audio_codec,
        )
        self.assemble_calls[-1]["max_frames"] = max_frames
        return target

    def score_identity_arcface(self, reference_path, source_path, output_path, *, timeout=None, python_exe=None):
        self.score_identity_arcface_calls.append(
            {
                "reference": str(reference_path),
                "source": str(source_path),
                "output": str(output_path),
            }
        )
        if self.arcface_reason is not None:
            return None, self.arcface_reason
        return (
            copy.deepcopy(self.arcface_payload) if self.arcface_payload is not None else None,
            None,
        )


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
        fake.object_info = character_object_info()
        media = FakeCharacterMedia()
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


def upload_asset(ctx, filename: str, content_type: str, data: bytes) -> str:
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


def _body(ctx, *, extra: dict | None = None) -> dict:
    source_id = upload_asset(ctx, "src.mp4", "video/mp4", b"fake-source-" + str(time.time()).encode())
    ref_id = upload_asset(ctx, "ref.png", "image/png", b"\x89PNG\r\n\x1a\nref")
    body = {
        "source_video": source_id,
        "mode": "character_swap",
        "reference_image": ref_id,
        "details": "young east asian man, short tousled black hair, beige jacket",
        "seed": 42,
        "consent_confirmed": True,
    }
    if extra:
        body.update(extra)
    return body


def test_align_frame_count_and_snap_dimension():
    assert align_frame_count_17n5(105) == 107
    assert align_frame_count_17n5(64) == 73
    assert align_frame_count_17n5(41) == 56
    assert align_frame_count_17n5(107) == 107
    assert align_frame_count_17n5(124) == 124
    assert align_frame_count_17n5(5) == 5
    with pytest.raises(ValueError):
        align_frame_count_17n5(0)
    assert snap_dimension(1376, 768) == (1376, 768)
    assert snap_dimension(650, 370) == (640, 384)
    assert snap_dimension(100, 100) == (96, 96)


def test_body_swap_prompt_template_and_timeline():
    assert "{details}" in BODY_SWAP_PROMPT_TEMPLATE and "{action}" in BODY_SWAP_PROMPT_TEMPLATE
    assert "body_swap:" in BODY_SWAP_PROMPT_TEMPLATE
    prompt = build_body_swap_prompt("young east asian man, short black hair.", "two shots, static camera.")
    assert prompt.startswith("body_swap: subject_definitions: <Subject 1> is the young east asian man")
    assert "young east asian man, short black hair shown in <Picture 1>" in prompt
    assert "two shots, static camera." in prompt and ".." not in prompt
    assert prompt.endswith("texture crawling and flicker.")
    shots = [
        {"index": 0, "name": "shot_01", "start_frame": 0, "end_frame": 64, "frame_count": 64},
        {"index": 1, "name": "shot_02", "start_frame": 64, "end_frame": 105, "frame_count": 41},
    ]
    timeline_action = default_action(shots)
    assert "Shot 1 (frames 0-64)" in timeline_action and "Shot 2 (frames 64-105)" in timeline_action
    timeline_prompt = build_body_swap_prompt("young man", shots=shots)
    assert "Shot 1 (frames 0-64)" in timeline_prompt and "Shot 2 (frames 64-105)" in timeline_prompt
    with pytest.raises(ValueError):
        build_body_swap_prompt("   ")


def test_resolve_params_character_swap_defaults_and_validation():
    params = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young east asian man, short black hair",
        )
    )
    assert params["steps"] == 6
    assert params["denoise"] == 1.0
    assert params["seed"] == 42
    assert params["clip_name"] == CS_MODELS["clip_name"]
    assert params["prompt_clip_name"] == CS_MODELS["prompt_clip_name"]
    assert params["turbo_lora"] == CS_MODELS["turbo_lora"]
    assert params["swap_lora"] == CS_MODELS["swap_lora"]
    assert params["turbo_lora_strength"] == 1.0
    assert params["swap_lora_strength"] == 1.0
    assert params["details"] == "young east asian man, short black hair"
    assert params["prompt"] == "" and params["prompt_override"] is False
    assert params["width"] is None and params["height"] is None
    # existing modes keep steps=8 / denoise defaults
    refine = resolve_params(FaceSwapJobRequest(source_video="asset_src", mode="refine"))
    assert refine["steps"] == 8 and refine["denoise"] == 0.18
    swap = resolve_params(FaceSwapJobRequest(source_video="asset_src", mode="swap", reference_image="asset_ref"))
    assert swap["steps"] == 8 and swap["denoise"] == 0.32

    from app.core.errors import Error

    with pytest.raises(Error) as missing_details:
        resolve_params(
            FaceSwapJobRequest(source_video="asset_src", mode="character_swap", reference_image="asset_ref")
        )
    assert missing_details.value.code == "invalid_input"
    assert missing_details.value.details["fields"] == ["details"]
    with pytest.raises(Error) as missing_swap_lora:
        resolve_params(
            FaceSwapJobRequest(
                source_video="asset_src",
                mode="character_swap",
                reference_image="asset_ref",
                details="young man",
                swap_lora="off",
            )
        )
    assert missing_swap_lora.value.details["fields"] == ["swap_lora"]
    # auto_details or explicit prompt satisfies details requirement
    auto = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            auto_details=True,
        )
    )
    assert auto["auto_details"] is True
    explicit = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            prompt="custom body_swap prompt",
        )
    )
    assert explicit["prompt"] == "custom body_swap prompt" and explicit["prompt_override"] is True
    with pytest.raises(ValueError):
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young man",
            width=650,
        )


def test_build_character_swap_workflow_official_nodes():
    params = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young east asian man, short black hair, beige jacket",
            seed=42,
        )
    )
    shots = [
        {"index": 0, "name": "shot_01", "start_frame": 0, "end_frame": 64, "frame_count": 64},
        {"index": 1, "name": "shot_02", "start_frame": 64, "end_frame": 105, "frame_count": 41},
    ]
    workflow, effective = build_character_swap_workflow(
        params,
        source_video_name="tela_faceswap/job/source.mp4",
        reference_image_name="tela_faceswap/job/ref.png",
        filename_prefix="Tela/character_swap/job/final",
        fps=24.0,
        width=1376,
        height=768,
        frame_count=105,
        shots=shots,
    )
    assert len(workflow) >= 9
    classes = {node["class_type"] for node in workflow.values()}
    for required in (
        "CLIPLoader",
        "UNETLoader",
        "VAELoader",
        "MiniMaxH3SigmaShift",
        "ModelAttentionBackend",
        "LoraLoaderModelOnly",
        "VHS_LoadVideoFFmpeg",
        "LoadImage",
        "EmptyMiniMaxH3LatentAV",
        "MiniMaxH3ReferenceToVideo",
        "MiniMaxH3AddGuide",
        "CFGGuider",
        "RandomNoise",
        "KSamplerSelect",
        "ManualSigmas",
        "SamplerCustomAdvanced",
        "LTXVSeparateAVLatent",
        "VAEDecode",
        "VAEDecodeAudio",
        "VHS_VideoCombine",
    ):
        assert required in classes, required
    # LoRA chain: turbo 1.0 -> character_swap 1.0, both at strength 1.0
    assert workflow["5"]["class_type"] == "MiniMaxH3SigmaShift"
    assert workflow["5"]["inputs"]["shift_video"] == 12.0 and workflow["5"]["inputs"]["shift_audio"] == 3.0
    assert workflow["6"]["inputs"]["model"] == ["5", 0]
    assert workflow["7"]["class_type"] == "LoraLoaderModelOnly"
    assert workflow["7"]["inputs"]["model"] == ["6", 0]
    assert workflow["7"]["inputs"]["lora_name"] == CS_MODELS["turbo_lora"]
    assert workflow["7"]["inputs"]["strength_model"] == 1.0
    assert workflow["8"]["class_type"] == "LoraLoaderModelOnly"
    assert workflow["8"]["inputs"]["model"] == ["7", 0]
    assert workflow["8"]["inputs"]["lora_name"] == CS_MODELS["swap_lora"]
    assert workflow["8"]["inputs"]["strength_model"] == 1.0
    # guide-latent AddGuide(frame_idx=0) with guide video + audio
    assert workflow["9"]["class_type"] == "VHS_LoadVideoFFmpeg"
    assert workflow["9"]["inputs"]["video"] == "tela_faceswap/job/source.mp4"
    assert not workflow["9"]["inputs"]["video"].startswith(("/", "C:", "\\\\"))
    assert workflow["10"] == {"class_type": "LoadImage", "inputs": {"image": "tela_faceswap/job/ref.png"}}
    assert workflow["11"]["class_type"] == "EmptyMiniMaxH3LatentAV"
    assert workflow["11"]["inputs"] == {"width": 1376, "height": 768, "length": 107}
    assert workflow["12"]["class_type"] == "MiniMaxH3ReferenceToVideo"
    assert workflow["12"]["inputs"]["ref_images.ref_image_0"] == ["10", 0]
    assert workflow["12"]["inputs"]["width"] == 1376 and workflow["12"]["inputs"]["length"] == 107
    prompt_text = workflow["12"]["inputs"]["prompt"]
    assert prompt_text.startswith("body_swap: subject_definitions: <Subject 1> is the young east asian man")
    assert "short black hair, beige jacket shown in <Picture 1>" in prompt_text
    assert "Shot 1 (frames 0-64)" in prompt_text and "Shot 2 (frames 64-105)" in prompt_text
    assert "detailed_description:" in prompt_text and "flicker." in prompt_text
    # guide batch padded 105 -> 107 (repeat last frame) so AddGuide uses all frames
    assert workflow["23"] == {
        "class_type": "ImageFromBatch",
        "inputs": {"image": ["9", 0], "batch_index": 104, "length": 1},
    }
    assert workflow["24"] == {
        "class_type": "RepeatImageBatch",
        "inputs": {"image": ["23", 0], "amount": 2},
    }
    assert workflow["25"] == {
        "class_type": "ImageBatch",
        "inputs": {"image1": ["9", 0], "image2": ["24", 0]},
    }
    guide = workflow["13"]
    assert guide["class_type"] == "MiniMaxH3AddGuide"
    assert guide["inputs"]["frame_idx"] == 0
    assert guide["inputs"]["positive"] == ["12", 0]
    assert guide["inputs"]["latent"] == ["11", 0]
    assert guide["inputs"]["image"] == ["25", 0]
    assert guide["inputs"]["audio"] == ["9", 2]
    assert guide["inputs"]["vae"] == ["3", 0] and guide["inputs"]["audio_vae"] == ["4", 0]
    assert workflow["14"]["class_type"] == "CFGGuider"
    assert workflow["14"]["inputs"]["model"] == ["8", 0]
    assert workflow["14"]["inputs"]["positive"] == workflow["14"]["inputs"]["negative"] == ["13", 0]
    assert workflow["14"]["inputs"]["cfg"] == 1.0
    assert workflow["15"]["inputs"]["noise_seed"] == 42
    assert workflow["16"]["inputs"]["sampler_name"] == "euler"
    assert workflow["17"] == {"class_type": "ManualSigmas", "inputs": {"sigmas": PIKA_TURBO_SIGMAS_6}}
    assert workflow["18"]["inputs"]["sigmas"] == ["17", 0]
    assert workflow["18"]["inputs"]["latent_image"] == ["11", 0]
    assert workflow["19"]["inputs"]["av_latent"] == ["18", 0]
    assert workflow["20"]["inputs"]["samples"] == ["19", 0]
    assert workflow["21"]["inputs"]["samples"] == ["19", 1]
    combine = workflow["22"]
    assert combine["class_type"] == "VHS_VideoCombine"
    assert combine["inputs"]["images"] == ["20", 0]
    assert combine["inputs"]["audio"] == ["21", 0]
    assert combine["inputs"]["frame_rate"] == 24.0
    assert combine["inputs"]["filename_prefix"] == "Tela/character_swap/job/final"
    assert combine["inputs"]["format"] == "video/h264-mp4"
    assert effective["aligned_frame_count"] == 107
    assert effective["source_frame_count"] == 105
    assert effective["guide_padding_frames"] == 2
    assert effective["width"] == 1376 and effective["height"] == 768
    assert effective["prompt_source"] == "details"
    assert effective["steps"] == 6 and effective["seed"] == 42
    assert len(effective["timeline"]) == 2
    assert effective["timeline"][1]["start_frame"] == 64


def test_build_character_swap_workflow_configurable_and_autodetails():
    params = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young man",
            seed=43,
            steps=8,
            width=640,
            height=384,
            turbo_lora="off",
            swap_lora_strength=0.9,
            guide_frame_idx=5,
        )
    )
    workflow, effective = build_character_swap_workflow(
        params,
        source_video_name="tela_faceswap/job/source.mp4",
        reference_image_name="ref.png",
        filename_prefix="p",
        fps=23.976,
        width=1376,
        height=768,
        frame_count=64,
    )
    assert "7" not in workflow  # turbo LoRA disabled
    assert workflow["8"]["inputs"]["model"] == ["6", 0]
    assert workflow["8"]["inputs"]["strength_model"] == 0.9
    assert workflow["14"]["inputs"]["model"] == ["8", 0]
    assert workflow["17"]["class_type"] == "BasicScheduler"
    assert workflow["17"]["inputs"] == {"model": ["8", 0], "scheduler": "simple", "steps": 8, "denoise": 1.0}
    assert workflow["11"]["inputs"] == {"width": 640, "height": 384, "length": 73}
    assert workflow["13"]["inputs"]["frame_idx"] == 5
    assert workflow["13"]["inputs"]["image"] == ["25", 0]
    assert workflow["24"]["inputs"]["amount"] == 9
    assert workflow["22"]["inputs"]["frame_rate"] == 23.976
    assert effective["steps"] == 8 and effective["seed"] == 43
    assert effective["aligned_frame_count"] == 73
    assert effective["guide_padding_frames"] == 9

    # turbo LoRA off + steps=6 must not use the Pika turbo ManualSigmas schedule
    no_turbo_six = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young man",
            steps=6,
            turbo_lora="off",
        )
    )
    wf6, eff6 = build_character_swap_workflow(
        no_turbo_six,
        source_video_name="tela_faceswap/job/source.mp4",
        reference_image_name="ref.png",
        filename_prefix="p",
        fps=24.0,
        width=1376,
        height=768,
        frame_count=107,
    )
    assert "7" not in wf6
    assert wf6["17"]["class_type"] == "BasicScheduler"
    assert wf6["17"]["inputs"]["steps"] == 6 and wf6["17"]["inputs"]["model"] == ["8", 0]
    assert wf6["13"]["inputs"]["image"] == ["9", 0]  # already aligned: no padding nodes
    assert "23" not in wf6 and "24" not in wf6 and "25" not in wf6
    assert eff6["sigmas"] == "simple/6"

    auto = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            auto_details=True,
        )
    )
    wf_auto, eff_auto = build_character_swap_workflow(
        auto,
        source_video_name="tela_faceswap/job/source.mp4",
        reference_image_name="ref.png",
        filename_prefix="p",
        fps=24.0,
        width=1376,
        height=768,
        frame_count=105,
    )
    assert wf_auto["30"]["class_type"] == "CLIPLoader"
    assert wf_auto["30"]["inputs"]["clip_name"] == CS_MODELS["prompt_clip_name"]
    assert wf_auto["31"]["class_type"] == "TextGenerateV2"
    assert wf_auto["31"]["inputs"]["images.image1"] == ["10", 0]
    assert wf_auto["31"]["inputs"]["system_prompt"] == ANATOMY_SYSTEM_PROMPT
    assert wf_auto["32"]["class_type"] == "StringConcatenate"
    assert wf_auto["33"]["inputs"]["string_a"] == ["32", 0]
    assert wf_auto["12"]["inputs"]["prompt"] == ["33", 0]
    assert eff_auto["prompt_source"] == "text_generate"

    with pytest.raises(ValueError):
        build_character_swap_workflow(
            auto,
            source_video_name="tela_faceswap/job/source.mp4",
            reference_image_name=None,
            filename_prefix="p",
            fps=24.0,
            width=1376,
            height=768,
            frame_count=105,
        )


def test_build_character_swap_workflow_rejects_bad_source_paths():
    params = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="character_swap",
            reference_image="asset_ref",
            details="young man",
        )
    )
    base = {
        "params": params,
        "reference_image_name": "ref.png",
        "filename_prefix": "p",
        "fps": 24.0,
        "width": 1376,
        "height": 768,
        "frame_count": 105,
    }
    assert normalize_source_video_input("tela_faceswap/job/source.mp4") == "tela_faceswap/job/source.mp4"
    assert normalize_source_video_input("tela_faceswap\\job\\source.mp4") == "tela_faceswap/job/source.mp4"
    for bad in (
        "",
        "   ",
        "/Users/mini/src.mp4",
        "C:/Users/mini/src.mp4",
        "C:\\Users\\mini\\src.mp4",
        "file:///tmp/src.mp4",
        "https://example.test/src.mp4",
        "../source.mp4",
        "tela_faceswap/../source.mp4",
        "tela_faceswap//source.mp4",
        "tela_faceswap/./source.mp4",
        "tela_faceswap/job/source.mp4\x00",
        "tela faceswap/source.mp4",
    ):
        with pytest.raises(ValueError):
            normalize_source_video_input(bad)
        with pytest.raises(ValueError):
            build_character_swap_workflow(source_video_name=bad, **base)


def test_upload_video_helper_sanitizes_names_and_posts_to_input_dir():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        fields = _parse_upload_request(request)
        return httpx.Response(
            200,
            json={"name": fields["filename"], "subfolder": fields["subfolder"], "type": "input"},
        )

    client = FaceComfyClient(
        ComfyUIConfig(base_url="http://127.0.0.1:8188", poll_timeout=5.0),
        transport=httpx.MockTransport(handler),
    )
    upload = client.upload_video(
        "../../source.MP4",
        b"video-bytes",
        subfolder="tela_faceswap/fswap_job",
        content_type="video/mp4",
    )
    assert upload["name"] == "source.MP4"
    assert upload["subfolder"] == "tela_faceswap/fswap_job"
    assert upload["load_name"] == "tela_faceswap/fswap_job/source.MP4"
    request = seen[-1]
    assert request.url.path == "/upload/image"
    fields = _parse_upload_request(request)
    assert fields["filename"] == "source.MP4"
    assert fields["subfolder"] == "tela_faceswap/fswap_job"
    assert fields["type"] == "input"
    assert fields["overwrite"] == "true"
    assert fields["data"] == b"video-bytes"
    assert fields["content_type"] == "video/mp4"

    # Unknown / unsafe names are reduced to a safe whitelisted video basename.
    assert sanitize_upload_filename("../../etc/passwd", fallback="source.mp4", allowed_extensions=UPLOAD_VIDEO_EXTENSIONS) == "passwd.mp4"
    assert sanitize_upload_filename("..", fallback="source.mp4", allowed_extensions=UPLOAD_VIDEO_EXTENSIONS) == "source.mp4"
    assert sanitize_upload_filename("clip mkv.mkv", fallback="source.mp4", allowed_extensions=UPLOAD_VIDEO_EXTENSIONS) == "clip_mkv.mkv"
    assert sanitize_upload_filename("clip.avi", fallback="source.mp4", allowed_extensions=UPLOAD_VIDEO_EXTENSIONS) == "clip.avi"
    assert sanitize_upload_filename("clip.exe", fallback="source.mp4", allowed_extensions=UPLOAD_VIDEO_EXTENSIONS) == "clip.exe.mp4"
    assert sanitize_upload_subfolder("tela_faceswap/fswap_abc") == "tela_faceswap/fswap_abc"
    assert sanitize_upload_subfolder("") == ""
    for bad_subfolder in ("../escape", "/abs", "tela/../x", "a//../b"):
        with pytest.raises(ValueError):
            sanitize_upload_subfolder(bad_subfolder)


def _parse_upload_request(request: httpx.Request) -> dict:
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


def test_parse_face_resources_character_swap_status_data():
    info = character_object_info()
    resources = parse_face_resources(info)
    assert all(resources["nodes"].values())
    assert resources["missing_nodes"] == []
    defaults = resources["models"]["character_swap_defaults"]
    assert all(entry["available"] for entry in defaults.values())
    assert resources["models"]["missing_character_swap_defaults"] == []

    missing = copy.deepcopy(info)
    missing["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [[CS_MODELS["turbo_lora"]]]
    resources_missing = parse_face_resources(missing)
    missing_keys = [item["key"] for item in resources_missing["models"]["missing_character_swap_defaults"]]
    assert "swap_lora" in missing_keys
    assert resources_missing["models"]["missing_defaults"]  # face-refine defaults also missing here

    from app.face_api.comfyui import _mode_availability

    modes = _mode_availability(resources_missing)
    assert modes["character_swap"]["available"] is False
    assert any("missing models: " in reason and "swap_lora" in reason for reason in modes["character_swap"]["reasons"])

    no_node = copy.deepcopy(info)
    no_node.pop("MiniMaxH3AddGuide")
    resources_no_node = parse_face_resources(no_node)
    modes_no_node = _mode_availability(resources_no_node)
    assert modes_no_node["character_swap"]["available"] is False
    assert any("missing nodes: minimax_h3_add_guide" in reason for reason in modes_no_node["character_swap"]["reasons"])
    assert modes_no_node["refine"]["available"] is True and modes_no_node["swap"]["available"] is True

    # prompt_clip / TextGenerateV2 are only needed for the optional auto_details chain
    no_prompt = copy.deepcopy(info)
    no_prompt["CLIPLoader"]["input"]["required"]["clip_name"] = [[CS_MODELS["clip_name"]]]
    no_prompt.pop("TextGenerateV2")
    resources_no_prompt = parse_face_resources(no_prompt)
    assert any(
        item["key"] == "prompt_clip"
        for item in resources_no_prompt["models"]["missing_character_swap_defaults"]
    )
    assert _mode_availability(resources_no_prompt)["character_swap"]["available"] is True


def test_media_score_identity_arcface_runner(monkeypatch, tmp_path):
    ref = tmp_path / "ref.png"
    source = tmp_path / "src.mp4"
    out = tmp_path / "out.mp4"
    for path in (ref, source, out):
        path.write_bytes(b"x")

    class Runner:
        def __init__(self, result: CommandResult):
            self.result = result
            self.calls: list[list[str]] = []

        def run(self, argv, *, timeout=120.0):
            self.calls.append(argv)
            return self.result

    payload = {"available": True, "identity_model": "arcface", "pass": True, "identity_pass": True}
    runner = Runner(CommandResult(0, json.dumps(payload) + "\n", ""))
    monkeypatch.setenv("TELA_FACE_SWAP_PYTHON", "/py")
    monkeypatch.setenv("TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH", "/models/w600k_r50.onnx")
    monkeypatch.setenv("TELA_FACE_SWAP_IDENTITY_YUNET_PATH", "/models/yunet.onnx")
    monkeypatch.setenv("TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX", "0.62")
    tools = MediaTools(runner=runner, ffmpeg="ffmpeg", ffprobe="ffprobe")
    scored, reason = tools.score_identity_arcface(ref, source, out)
    assert reason is None and scored == payload
    argv = runner.calls[-1]
    assert argv[0] == "/py" and "qa_identity.py" in argv[1]
    assert argv[argv.index("--reference") + 1] == str(ref)
    assert argv[argv.index("--source") + 1] == str(source)
    assert argv[argv.index("--output") + 1] == str(out)
    assert argv[argv.index("--arcface-model") + 1] == "/models/w600k_r50.onnx"
    assert argv[argv.index("--yunet-model") + 1] == "/models/yunet.onnx"
    assert argv[argv.index("--source-ssim-max") + 1] == "0.62"

    unavailable = Runner(CommandResult(0, json.dumps({"available": False, "reason": "model missing"}) + "\n", ""))
    payload2, reason2 = MediaTools(runner=unavailable, ffmpeg="ffmpeg", ffprobe="ffprobe").score_identity_arcface(
        ref, source, out
    )
    assert reason2 is None and payload2 and payload2["available"] is False

    failing = Runner(CommandResult(2, "", "boom"))
    payload3, reason3 = MediaTools(runner=failing, ffmpeg="ffmpeg", ffprobe="ffprobe").score_identity_arcface(
        ref, source, out
    )
    assert payload3 is None and "exit 2" in reason3

    monkeypatch.delenv("TELA_FACE_SWAP_PYTHON", raising=False)
    monkeypatch.delenv("TELA_FACE_SWAP_QA_PYTHON", raising=False)
    monkeypatch.delenv("TELA_FACE_SWAP_SCENEDETECT_PYTHON", raising=False)
    payload4, reason4 = tools.score_identity_arcface(ref, source, out)
    assert payload4 is None and "not configured" in reason4


def test_media_assemble_max_frames_flag(tmp_path):
    class Runner:
        def __init__(self):
            self.calls: list[list[str]] = []

        def run(self, argv, *, timeout=120.0):
            self.calls.append(argv)
            return CommandResult(0, "", "")

    runner = Runner()
    tools = MediaTools(runner=runner, ffmpeg="ffmpeg", ffprobe="ffprobe")
    shot = tmp_path / "character_swap.mp4"
    shot.write_bytes(b"x")
    tools.assemble([shot], tmp_path / "src.mp4", tmp_path / "out.mp4", tmp_path, has_audio=False, max_frames=105)
    # trim is a separate video-only stream-copy pass so the final mux keeps full audio
    assert len(runner.calls) == 2
    trim_argv = runner.calls[0]
    assert "-frames:v" in trim_argv and trim_argv[trim_argv.index("-frames:v") + 1] == "105"
    assert "-an" in trim_argv and str(tmp_path / "out_trimmed.mp4") in trim_argv
    mux_argv = runner.calls[1]
    assert "-frames:v" not in mux_argv
    assert str(tmp_path / "out_trimmed.mp4") in mux_argv
    # no flag when max_frames is omitted
    before = len(runner.calls)
    tools.assemble([shot], tmp_path / "src.mp4", tmp_path / "out2.mp4", tmp_path, has_audio=False)
    assert len(runner.calls) == before + 1
    assert "-frames:v" not in runner.calls[-1]


@real_ffmpeg
def test_assemble_max_frames_keeps_full_audio_with_real_ffmpeg(tmp_path):
    """Regression P1-2: trimming 107 -> 105 frames must not truncate source audio."""

    assert FFPROBE_BIN and FFMPEG_BIN
    video107 = tmp_path / "video107.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24",
            "-frames:v",
            "107",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(video107),
        ]
    )
    audio = tmp_path / "audio.m4a"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=32000:duration=4.45",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(audio),
        ]
    )
    source = tmp_path / "source.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video107),
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            str(source),
        ]
    )
    tools = MediaTools(ffmpeg=FFMPEG_BIN, ffprobe=FFPROBE_BIN)
    source_probe = tools.probe(source)
    assert source_probe["frame_count"] == 107
    assert source_probe["has_audio"] is True
    assert source_probe["audio_duration_ms"] >= 4400.0

    final = tmp_path / "final.mp4"
    tools.assemble(
        [video107],
        source,
        final,
        tmp_path,
        has_audio=True,
        source_audio_codec="aac",
        max_frames=105,
    )
    out_probe = tools.probe(final)
    assert out_probe["frame_count"] == 105
    assert out_probe["fps"] == 24.0
    assert out_probe["has_audio"] is True
    # QA audio_duration_ok: output audio must not be more than 20ms shorter than source
    assert out_probe["audio_duration_ms"] >= source_probe["audio_duration_ms"] - 20.0
    assert out_probe["audio_duration_ms"] - source_probe["audio_duration_ms"] >= -20.0


def test_qa_identity_helper_stats_and_clear_skip(monkeypatch, tmp_path, capsys):
    script = Path(__file__).resolve().parents[1] / "app" / "face_api" / "worker" / "qa_identity.py"
    spec = importlib.util.spec_from_file_location("face_qa_identity_helper", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert module.cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    stats = module.stats([0.1, 0.2, 0.3, 0.4])
    assert stats["n"] == 4 and stats["mean"] == 0.25 and stats["median"] == 0.25

    def frame(index, size, cos_ref, cos_src, src_cos_ref, ssim):
        return {
            "index": index,
            "face": {"box": [10.0, 10.0, float(size), float(size)], "num_faces": 1, "score": 0.9},
            "cos_ref": cos_ref,
            "cos_src": cos_src,
            "src_cos_ref": src_cos_ref,
            "source_face_ssim": ssim,
        }

    thresholds = json.loads(json.dumps(module.DEFAULT_THRESHOLDS))
    g6_frames = [frame(i, 150 if i >= 64 else 100, 0.62 if i >= 64 else 0.31, 0.15, 0.05, 0.35) for i in range(107)]
    passing = module.evaluate_identity(g6_frames, thresholds, source_present=True)
    assert passing["identity_pass"] is True and passing["source_changed"] is True and passing["pass"] is True
    assert passing["strata"]["large_face"]["pass"] is True
    assert passing["strata"]["small_face"]["pass"] is True
    assert passing["checks"]["contrast_mean_vs_source"]["pass"] is True

    old_swap = [frame(i, 150 if i >= 64 else 100, 0.39 if i >= 64 else 0.17, 0.20, 0.05, 0.72) for i in range(107)]
    failing = module.evaluate_identity(old_swap, thresholds, source_present=True)
    assert failing["identity_pass"] is False and failing["source_changed"] is False and failing["pass"] is False
    assert failing["checks"]["stratum.large_face.cos_mean"]["pass"] is False
    assert failing["checks"]["source_face_ssim_max"]["pass"] is False

    no_source_frames = [
        frame(i, 150 if i >= 64 else 100, 0.62 if i >= 64 else 0.31, None, None, None) for i in range(107)
    ]
    no_source = module.evaluate_identity(no_source_frames, thresholds, source_present=False)
    assert no_source["source_changed"] is False and no_source["pass"] is False
    assert no_source["checks"]["contrast_vs_source"]["pass"] is False
    assert no_source["checks"]["contrast_vs_source"]["reason"] == "source_not_provided"
    no_src_faces = module.evaluate_identity(
        no_source_frames,
        thresholds,
        source_present=True,
    )
    assert no_src_faces["checks"]["contrast_vs_source"]["pass"] is False
    assert no_src_faces["checks"]["contrast_vs_source"]["reason"] == "source_faces_unavailable"
    assert no_src_faces["pass"] is False

    for name in (
        "TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH",
        "TELA_FACE_SWAP_IDENTITY_YUNET_PATH",
        "TELA_FACE_SWAP_QA_MODEL_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    code = module.main(
        [
            "--reference",
            str(tmp_path / "ref.png"),
            "--output",
            str(tmp_path / "out.mp4"),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["available"] is False
    assert "identity model paths not configured" in payload["reason"]


def test_status_exposes_character_swap_mode(ctx):
    data = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader")).json()
    assert data["available"] is True
    assert data["modes"]["character_swap"]["available"] is True
    assert data["modes"]["character_swap"]["reasons"] == []
    assert data["modes"]["refine"]["available"] is True and data["modes"]["swap"]["available"] is True
    assert data["modes"]["replace"]["available"] is False and data["modes"]["replace"]["reserved"] is True
    assert data["resources"]["models"]["character_swap_defaults"]["swap_lora"]["available"] is True
    assert data["resources"]["models"]["character_swap_defaults"]["turbo_lora"]["available"] is True
    assert data["defaults"]["character_swap"]["steps"] == 6
    assert data["defaults"]["character_swap"]["swap_lora_strength"] == 1.0
    assert data["defaults"]["character_swap"]["models"]["swap_lora"] == CHARACTER_SWAP_MODELS["swap_lora"]
    assert "character_swap" in data["defaults"]["modes"]
    assert "qa_identity_script" in data["prerequisites"]

    saved = copy.deepcopy(ctx.fake.object_info)
    ctx.fake.object_info["LoraLoaderModelOnly"]["input"]["required"]["lora_name"] = [
        [CS_MODELS["turbo_lora"], FACE_REFINE_MODELS["lora"]]
    ]
    missing_lora = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader")).json()
    assert missing_lora["modes"]["character_swap"]["available"] is False
    assert any(
        "missing models: " in reason and "swap_lora" in reason
        for reason in missing_lora["modes"]["character_swap"]["reasons"]
    )
    assert missing_lora["modes"]["refine"]["available"] is True

    ctx.fake.object_info = copy.deepcopy(saved)
    ctx.fake.object_info.pop("MiniMaxH3AddGuide")
    missing_node = ctx.client.get(BASE + "/face-swap/status", headers=auth(ctx, "reader")).json()
    assert missing_node["modes"]["character_swap"]["available"] is False
    assert any(
        "missing nodes: minimax_h3_add_guide" in reason
        for reason in missing_node["modes"]["character_swap"]["reasons"]
    )
    assert missing_node["modes"]["refine"]["available"] is True


def test_character_swap_job_validation(ctx):
    source_id = upload_asset(ctx, "src.mp4", "video/mp4", b"src")
    ref_id = upload_asset(ctx, "ref.png", "image/png", b"ref")
    # missing details / prompt / auto_details -> 422
    response = create_job(
        ctx,
        {"source_video": source_id, "mode": "character_swap", "reference_image": ref_id},
    )
    assert response.status_code == 422, response.text
    detail = response.json()
    assert detail["code"] == "invalid_input"
    assert detail["details"]["fields"] == ["details"]

    # missing reference image -> 422
    response = create_job(
        ctx,
        {"source_video": source_id, "mode": "character_swap", "details": "young man"},
    )
    assert response.status_code == 422
    assert response.json()["details"]["reason"] == "reference_required_for_character_swap"

    # replace still 501 and lists character_swap
    response = create_job(ctx, {"source_video": source_id, "mode": "replace"})
    assert response.status_code == 501
    assert "character_swap" in response.json()["details"]["available_modes"]


def test_character_swap_rejects_clip_too_long_and_too_many_pixels(ctx, monkeypatch):
    monkeypatch.delenv("TELA_FACE_SWAP_CS_MAX_FRAMES", raising=False)
    monkeypatch.delenv("TELA_FACE_SWAP_CS_MAX_PIXELS", raising=False)
    source_id = upload_asset(ctx, "long.mp4", "video/mp4", b"long-src")
    ref_id = upload_asset(ctx, "ref.png", "image/png", b"ref")
    base = {
        "source_video": source_id,
        "mode": "character_swap",
        "reference_image": ref_id,
        "details": "young east asian man, short black hair",
    }
    # 125 source frames align to 17n+5 = 141 > default cap 124 -> 422
    ctx.media.source_probe = {**ctx.media.source_probe, "frame_count": 125}
    response = create_job(ctx, base)
    assert response.status_code == 422, response.text
    payload = response.json()
    assert payload["code"] == "clip_too_long_for_character_swap"
    assert payload["details"]["aligned_frames"] == 141
    assert payload["details"]["max_frames"] == 124
    assert payload["details"]["env"] == "TELA_FACE_SWAP_CS_MAX_FRAMES"
    # raising the env limit allows the same request
    monkeypatch.setenv("TELA_FACE_SWAP_CS_MAX_FRAMES", "200")
    assert create_job(ctx, base).status_code == 202
    monkeypatch.delenv("TELA_FACE_SWAP_CS_MAX_FRAMES", raising=False)
    ctx.media.source_probe = {**SOURCE_PROBE_107}

    # explicit output override above default pixel cap (1920x1088) -> 422
    over = create_job(ctx, {**base, "width": 2048, "height": 1088})
    assert over.status_code == 422, over.text
    over_payload = over.json()
    assert over_payload["code"] == "resolution_too_large_for_character_swap"
    assert over_payload["details"]["width"] == 2048 and over_payload["details"]["height"] == 1088
    assert over_payload["details"]["pixels"] == 2048 * 1088
    assert over_payload["details"]["max_pixels"] == 1920 * 1088
    assert over_payload["details"]["env"] == "TELA_FACE_SWAP_CS_MAX_PIXELS"
    # 1920x1080 source snaps to 1920x1088 (exactly at the default cap) -> accepted
    ctx.media.source_probe = {**SOURCE_PROBE_107, "width": 1920, "height": 1080}
    assert create_job(ctx, base).status_code == 202
    ctx.media.source_probe = {**SOURCE_PROBE_107}

    # guide_frame_idx must leave at least 5 guide frames inside the aligned length
    guide_over = create_job(ctx, {**base, "guide_frame_idx": 103})
    assert guide_over.status_code == 422
    guide_payload = guide_over.json()
    assert guide_payload["code"] == "invalid_input"
    assert guide_payload["details"]["fields"] == ["guide_frame_idx"]
    assert guide_payload["details"]["reason"] == "guide_frame_idx_out_of_range"
    assert guide_payload["details"]["aligned_frames"] == 107
    assert guide_payload["details"]["max_guide_frame_idx"] == 102


def test_character_swap_pipeline_rechecks_limits_when_preflight_fails_open(ctx, monkeypatch):
    monkeypatch.delenv("TELA_FACE_SWAP_CS_MAX_FRAMES", raising=False)
    ctx.media.source_probe = {**ctx.media.source_probe, "frame_count": 125}
    # simulate create_job preflight probe failure (fail-open) -> job queued (202)
    ctx.media.probe_fail_remaining = 1
    response = create_job(ctx, _body(ctx))
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "clip_too_long_for_character_swap"
    assert job["error"]["details"]["aligned_frames"] == 141
    assert job["error"]["details"]["max_frames"] == 124
    assert ctx.fake.prompts == []  # rejected before submitting to ComfyUI

    # pixel cap is also enforced in the worker on override width/height
    ctx.media.source_probe = {**SOURCE_PROBE_107}
    ctx.media.probe_fail_remaining = 1
    response2 = create_job(ctx, _body(ctx, extra={"width": 2048, "height": 1088}))
    assert response2.status_code == 202, response2.text
    job_id2 = response2.json()["id"]
    run_job(ctx.app.state, job_id2)
    job2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert job2["status"] == "failed"
    assert job2["error"]["code"] == "resolution_too_large_for_character_swap"
    assert job2["error"]["details"]["pixels"] == 2048 * 1088
    assert ctx.fake.prompts == []


def test_character_swap_pipeline_success_and_qa(ctx):
    response = create_job(ctx, _body(ctx))
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert response.json()["mode"] == "character_swap"
    assert response.json()["params"]["steps"] == 6
    assert response.json()["params"]["denoise"] == 1.0
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed", job.get("error")
    assert job["mode"] == "character_swap"
    assert [s["status"] for s in job["shots"]] == ["completed", "completed"]
    assert [(s["start_frame"], s["end_frame"]) for s in job["shots"]] == [(0, 64), (64, 105)]
    assert job["shots"][0]["params"]["aligned_frame_count"] == 107
    assert job["shots"][0]["params"]["swap_lora"] == CS_MODELS["swap_lora"]
    assert job["shots"][0]["params"]["timeline_start_frame"] == 0
    assert job["shots"][1]["params"]["timeline_end_frame"] == 105

    # single ComfyUI prompt for the whole clip, official guide-latent workflow
    assert len(ctx.fake.prompts) == 1
    workflow = ctx.fake.prompts[0]["workflow"]
    expected_source_input = f"tela_faceswap/{job_id}/source.mp4"
    assert workflow["9"]["class_type"] == "VHS_LoadVideoFFmpeg"
    assert workflow["9"]["inputs"]["video"] == expected_source_input
    assert workflow["10"]["inputs"]["image"] == f"tela_faceswap/{job_id}/ref.png"
    assert job["shots"][0]["params"]["source_video_input"] == expected_source_input
    # reference image + source video uploaded into the job's input subfolder
    uploaded_by_name = {item["name"]: item for item in ctx.fake.uploaded_files}
    assert set(uploaded_by_name) == {"ref.png", "source.mp4"}
    assert uploaded_by_name["source.mp4"]["subfolder"] == f"tela_faceswap/{job_id}"
    assert uploaded_by_name["source.mp4"]["content_type"] == "video/mp4"
    assert uploaded_by_name["source.mp4"]["data"].startswith(b"fake-source-")
    assert workflow["13"]["class_type"] == "MiniMaxH3AddGuide"
    assert workflow["13"]["inputs"]["frame_idx"] == 0
    assert workflow["13"]["inputs"]["image"] == ["25", 0]
    assert workflow["24"]["inputs"]["amount"] == 2
    assert workflow["11"]["inputs"]["length"] == 107
    assert workflow["17"]["class_type"] == "ManualSigmas"
    assert workflow["8"]["inputs"]["lora_name"] == CS_MODELS["swap_lora"]
    assert workflow["8"]["inputs"]["strength_model"] == 1.0
    prompt_text = workflow["12"]["inputs"]["prompt"]
    assert prompt_text.startswith("body_swap:")
    assert "young east asian man, short tousled black hair, beige jacket" in prompt_text
    assert "Shot 1 (frames 0-64)" in prompt_text and "Shot 2 (frames 64-105)" in prompt_text

    # source audio remuxed through the shared assemble path (video copied)
    assert len(ctx.media.assemble_calls) == 1
    assert ctx.media.assemble_calls[0]["has_audio"] is True
    assert ctx.media.assemble_calls[0]["audio_codec"] == "aac"
    assert ctx.media.assemble_calls[0]["max_frames"] == 105  # trim 17n+5 padding

    # identity QA ran with reference + source + output and passed
    assert len(ctx.media.score_identity_arcface_calls) == 1
    call = ctx.media.score_identity_arcface_calls[0]
    assert call["reference"] and call["source"]
    assert call["output"].endswith("final.mp4")

    qa = job["qa"]
    assert qa["verdict"] == "pass", qa
    checks = qa["checks"]
    assert checks["identity_available"] is True
    assert checks["identity_match"] is True
    assert checks["source_changed"] is True
    assert checks["frame_count_expected"] == 105
    assert checks["aligned_frame_count"] == 107
    assert checks["guide_padding_frames"] == 2
    assert checks["frame_alignment_ok"] is True
    assert checks["frame_count_match"] is True
    identity = qa["metrics"]["identity_similarity"]
    assert identity["available"] is True and identity["pass"] is True
    assert identity["cos_ref_vs_output"]["mean"] == 0.433
    assert qa["metrics"]["character_swap"]["aligned_frame_count"] == 107
    assert qa["metrics"]["character_swap"]["swap_lora"] == CS_MODELS["swap_lora"]

    output = job["output"]
    assert output["content_type"] == "video/mp4"
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT kind,source,metadata_json,tags_json FROM library_asset WHERE id=?",
            (output["asset_id"],),
        ).fetchone()
    assert row["kind"] == "video" and row["source"] == "face_swap"
    metadata = json.loads(row["metadata_json"])
    assert metadata["mode"] == "character_swap"
    assert metadata["character_swap"]["aligned_frame_count"] == 107
    assert metadata["character_swap"]["guide_padding_frames"] == 2
    assert metadata["character_swap"]["swap_lora_strength"] == 1.0
    assert metadata["character_swap"]["steps"] == 6
    assert metadata["character_swap"]["source_video_input"] == expected_source_input
    assert metadata["qa_verdict"] == "pass"
    assert metadata["qa_status"] == "ok"
    assert metadata["qa_identity_available"] is True
    assert metadata["qa_gate"] == {
        "identity_available": True,
        "identity_match": True,
        "source_changed": True,
    }
    assert "character_swap" in json.loads(row["tags_json"])
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()


def test_character_swap_source_upload_error_and_no_absolute_path(ctx):
    # ComfyUI rejecting /upload/image surfaces as a structured job failure
    # without submitting any prompt.
    ctx.fake.upload_error = 400
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "comfyui_upstream_error"
    assert job["error"]["details"]["path"] == "/upload/image"
    assert ctx.fake.prompts == []
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()
    ctx.fake.upload_error = None

    # Uploaded source must be addressed by an input-relative name, never the
    # Tela-side absolute library path (the VHS_LoadVideoFFmpeg 400 bug).
    job_id2 = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id2)
    job2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert job2["status"] == "completed", job2.get("error")
    workflow = ctx.fake.prompts[-1]["workflow"]
    video_input = workflow["9"]["inputs"]["video"]
    assert video_input == f"tela_faceswap/{job_id2}/source.mp4"
    assert not video_input.startswith("/")
    assert str(ctx.tmp_path) not in video_input


def test_character_swap_qa_fail_on_identity_and_source_similarity(ctx):
    # identity below threshold -> verdict fail
    ctx.media.arcface_payload = {
        **copy.deepcopy(PASSING_IDENTITY),
        "identity_pass": False,
        "pass": False,
        "checks": {"detection_rate": {"value": 1.0, "pass": True}},
    }
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed"
    assert job["qa"]["verdict"] == "fail"
    assert job["qa"]["checks"]["identity_match"] is False
    assert any("身份相似度未过门禁" in warning for warning in job["qa"]["warnings"])

    # output still too similar to source face -> verdict fail
    ctx.fake.prompts.clear()
    ctx.media.arcface_payload = {
        **copy.deepcopy(PASSING_IDENTITY),
        "identity_pass": True,
        "source_changed": False,
        "pass": False,
        "source_face_ssim": {"n": 105, "mean": 0.78, "median": 0.8},
    }
    job_id2 = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id2)
    job2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert job2["qa"]["verdict"] == "fail"
    assert job2["qa"]["checks"]["source_changed"] is False
    assert any("输出脸与源脸仍过像" in warning for warning in job2["qa"]["warnings"])


def test_character_swap_qa_fail_closed_when_identity_unavailable(ctx):
    ctx.media.arcface_payload = None
    ctx.media.arcface_reason = "identity model paths not configured"
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed"
    qa = job["qa"]
    assert qa["verdict"] != "pass"
    assert qa["verdict"] == "incomplete"
    assert qa["checks"]["identity_available"] is False
    assert qa["checks"]["identity_match"] is None
    assert qa["checks"]["source_changed"] is None
    assert qa["metrics"]["identity_similarity"]["available"] is False
    assert "identity model paths not configured" in qa["metrics"]["identity_similarity"]["reason"]
    assert any("fail-closed" in warning for warning in qa["warnings"])
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT metadata_json FROM library_asset WHERE id=?", (job["output"]["asset_id"],)
        ).fetchone()
    metadata = json.loads(row["metadata_json"])
    assert metadata["qa_verdict"] == "incomplete"
    assert metadata["qa_identity_available"] is False
    assert metadata["qa_gate"]["identity_available"] is False

    # helper reports available=false explicitly -> still fail-closed
    ctx.media.arcface_payload = {"available": False, "reason": "arcface model file missing"}
    ctx.media.arcface_reason = None
    job_id2 = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id2)
    job2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert job2["qa"]["verdict"] == "incomplete"
    assert "arcface model file missing" in job2["qa"]["metrics"]["identity_similarity"]["reason"]


def test_character_swap_qa_frame_alignment_mismatch(ctx):
    ctx.media.output_probe = {**ctx.media.output_probe, "frame_count": 107}
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    qa = job["qa"]
    assert qa["checks"]["frame_count_expected"] == 105
    assert qa["checks"]["aligned_frame_count"] == 107
    assert qa["checks"]["frame_count_match"] is False
    assert qa["checks"]["frame_alignment_ok"] is False
    assert qa["verdict"] == "fail"
    assert any("17n+5" in warning for warning in qa["warnings"])


def test_character_swap_qa_snapped_and_overridden_resolution(ctx):
    # source 1920x1080 -> builder snaps to 1920x1088; QA compares against the effective size
    ctx.media.source_probe = {**ctx.media.source_probe, "width": 1920, "height": 1080}
    ctx.media.output_probe = {**ctx.media.output_probe, "width": 1920, "height": 1088, "frame_count": 105}
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed"
    assert job["qa"]["checks"]["resolution_expected"] == [1920, 1088]
    assert job["qa"]["checks"]["resolution_match"] is True
    assert job["qa"]["verdict"] == "pass"
    workflow = ctx.fake.prompts[-1]["workflow"]
    assert workflow["11"]["inputs"] == {"width": 1920, "height": 1088, "length": 107}

    # explicit width/height override is also accepted by QA geometry
    ctx.media.source_probe = {**ctx.media.source_probe, "width": 1376, "height": 768}
    ctx.media.output_probe = {**ctx.media.output_probe, "width": 640, "height": 384, "frame_count": 105}
    job_id2 = create_job(ctx, _body(ctx, extra={"width": 640, "height": 384})).json()["id"]
    run_job(ctx.app.state, job_id2)
    job2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert job2["status"] == "completed"
    assert job2["params"]["width"] == 640 and job2["params"]["height"] == 384
    assert job2["qa"]["checks"]["resolution_expected"] == [640, 384]
    assert job2["qa"]["checks"]["resolution_match"] is True
    assert job2["qa"]["verdict"] == "pass"


def test_character_swap_outside_diff_is_informational_not_a_gate(ctx):
    ctx.media.face_qa = {
        **copy.deepcopy(ctx.media.face_qa),
        "abs_diff_inside_facebox": 25.0,
        "abs_diff_outside_facebox": 42.0,
    }
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert job["status"] == "completed"
    assert job["qa"]["checks"]["outside_diff_ok"] is False
    assert job["qa"]["checks"]["identity_match"] is True
    assert job["qa"]["verdict"] == "pass"
    assert any("仅作参考" in warning for warning in job["qa"]["warnings"])


def test_character_swap_cancel_and_error_paths(ctx):
    # submit rejection -> comfyui_workflow_error, shots failed, clean workdir
    ctx.fake.submit_error = {
        "status": 400,
        "body": {"error": {"message": "invalid prompt: missing input"}, "node_errors": {"13": "bad"}},
    }
    job_id = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id)
    failed = ctx.client.get(BASE + f"/face-swap/jobs/{job_id}", headers=auth(ctx, "reader")).json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "comfyui_workflow_error"
    assert failed["shots"][0]["status"] == "failed"
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id).exists()
    ctx.fake.submit_error = None

    # no video output from VHS_VideoCombine -> comfyui_no_output
    ctx.fake.skip_video_output = True
    job_id2 = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id2)
    failed2 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id2}", headers=auth(ctx, "reader")).json()
    assert failed2["status"] == "failed"
    assert failed2["error"]["code"] == "comfyui_no_output"
    ctx.fake.skip_video_output = False

    # ComfyUI unreachable -> comfyui_unavailable
    ctx.fake.fail_connect = True
    job_id3 = create_job(ctx, _body(ctx)).json()["id"]
    run_job(ctx.app.state, job_id3)
    failed3 = ctx.client.get(BASE + f"/face-swap/jobs/{job_id3}", headers=auth(ctx, "reader")).json()
    assert failed3["status"] == "failed"
    assert failed3["error"]["code"] == "comfyui_unavailable"
    ctx.fake.fail_connect = False

    # cancel a running character_swap prompt -> job cancelled, ComfyUI prompt cancelled
    ctx.fake.auto_complete = False
    job_id4 = create_job(ctx, _body(ctx)).json()["id"]
    worker = threading.Thread(target=lambda: run_job(ctx.app.state, job_id4, threading.Event()), daemon=True)
    worker.start()
    submitted = wait_for(
        lambda: ctx.client.get(BASE + f"/face-swap/jobs/{job_id4}", headers=auth(ctx, "reader")).json().get(
            "comfy_prompt_id"
        )
    )
    assert submitted
    cancel = ctx.client.post(
        BASE + f"/face-swap/jobs/{job_id4}/cancel", headers=auth(ctx, "producer")
    )
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelled"
    worker.join(timeout=3)
    assert not worker.is_alive()
    cancelled_job = ctx.client.get(BASE + f"/face-swap/jobs/{job_id4}", headers=auth(ctx, "reader")).json()
    assert cancelled_job["status"] == "cancelled"
    assert any(pid == submitted for pid in ctx.fake.cancelled)
    assert cancelled_job["output"] is None
    assert not (ctx.tmp_path / "temp" / "face-swap" / job_id4).exists()
    ctx.fake.auto_complete = True
