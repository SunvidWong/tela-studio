"""ComfyUI-H3-FaceRefine API-format workflow builder (one prompt per shot).

The graph is the API-format version of the pack's "Auto Select" template that
was verified on a local Windows host (prototype workflow)::

    VHS_LoadVideoPath(skip_first_frames, frame_load_cap)        # one shot
      -> H3FaceTrackCrop (detect / track / crop, cut_detection=none)
      -> [LoadImage reference] or [ImageFromBatch(crops, mid)]  # face identity
      -> MiniMaxH3ReferenceToVideo (ref2va + turbo LoRA)
      -> H3InjectVideoLatent (img2img)
      -> BasicGuider + BasicScheduler(steps, denoise) + KSamplerSelect
         + RandomNoise + SamplerCustomAdvanced
      -> VAEDecode -> H3FaceStitch (face box only, colour match + feather)
      -> VHS_VideoCombine (h264 + original audio)
      -> PreviewAny (H3FaceTrackCrop report text, read back from /history)
"""

from __future__ import annotations

import re
from typing import Any

REPORT_NODE_ID = "20"

DEFAULT_MODELS: dict[str, str] = {
    "unet": "H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "lora": "H3\\minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors",
    "clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "video_vae": "minimax_h3_video_vae_fp16.safetensors",
    "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "detector": "face_yolov8m.pt",
}

DEFAULT_DENOISE: dict[str, float] = {
    "refine": 0.18,
    # Swap used to default to 0.40 (proto value). Real-host E2E showed
    # glitter/mosaic artifacts on large faces / close-ups at 0.40, so the
    # default is now 0.32 (recommended range 0.30-0.36; still overridable per
    # request or per shot via shot_options[].denoise).
    "swap": 0.32,
}

DEFAULT_PROMPT = (
    "subject_definitions:\n"
    "<Picture 1> is <Subject 1>. Preserve <Subject 1>'s face, identity, hair and skin tone exactly as in <Picture 1>.\n"
    "summary:\n"
    "[reference generation] A continuous close-up of <Subject 1>'s face that continues the source shot with the same "
    "framing, lighting, background and expression.\n"
    "detailed_description:\n"
    "[Shot 1] Locked camera, close-up centred on <Subject 1>'s face. The head keeps its existing pose and motion; the "
    "eyes, eyebrows, nose and mouth are rendered sharp and detailed with the identity of <Subject 1> from <Picture 1>. "
    "Lighting, colour and the background match the surrounding footage. No cuts, no text, no other people.\n"
    "overall_soundscape:\n"
    "Quiet ambient room tone matching the source clip.\n"
    "non_diegetic_music:\n"
    "None."
)

_FACES_MAX_RE = re.compile(r"faces:\s*max\s+(\d+)\s+in one frame")
_FRAMES_RE = re.compile(r"frames=(\d+)\s+face=(\d+)")
_LOST_RE = re.compile(r"lost:\s*(\d+)\s+frame")
_DROPOUT_RE = re.compile(r"dropout runs:\s*(\d+)\s+longest=(\d+)")
_SUBJECT_RE = re.compile(r"subject:\s*([^\n]+)")


def parse_face_report(text: str | None) -> dict[str, Any]:
    """Parse the ``H3FaceTrackCrop`` report string emitted by the workflow."""

    if not text:
        return {}
    if isinstance(text, (list, tuple)):
        text = "\n".join(str(item) for item in text)
    raw = str(text)
    parsed: dict[str, Any] = {}
    match = _FACES_MAX_RE.search(raw)
    if match:
        parsed["faces_max"] = int(match.group(1))
    match = _FRAMES_RE.search(raw)
    if match:
        frames = int(match.group(1))
        found = int(match.group(2))
        parsed["frames"] = frames
        parsed["found_frames"] = found
        parsed["face_found_pct"] = round((found / frames) * 100, 1) if frames else 0.0
        # FaceRefine only emits a "lost: N frame(s)" line when frames were lost.
        # Report the real count (frames - found) instead of leaving it null when
        # the tracker found the face in every frame.
        parsed["lost_frames"] = max(0, frames - found)
    match = _LOST_RE.search(raw)
    if match:
        parsed["lost_frames"] = int(match.group(1))
    match = _DROPOUT_RE.search(raw)
    if match:
        parsed["dropout_runs"] = int(match.group(1))
        parsed["longest_dropout_frames"] = int(match.group(2))
    match = _SUBJECT_RE.search(raw)
    if match:
        parsed["subject"] = match.group(1).strip()[:200]
    parsed["has_faces"] = bool(parsed.get("found_frames", 0) > 0)
    return parsed


def normalize_optional_name(value: str | None, default: str | None) -> str | None:
    if value is None:
        return default
    text = str(value).strip()
    if text.lower() in ("", "none", "null", "off", "false", "0", "無", "不使用"):
        return None
    return text


def _shot_option(params: dict[str, Any], shot_index: int) -> dict[str, Any]:
    for option in params.get("shot_options") or []:
        if isinstance(option, dict) and int(option.get("shot", -1)) == int(shot_index):
            return option
    return {}


def resolve_shot_params(params: dict[str, Any], shot: dict[str, Any]) -> dict[str, Any]:
    """Apply per-shot overrides (denoise / face select) on top of job params."""

    option = _shot_option(params, int(shot.get("index", 0)))
    resolved = dict(params)
    if option.get("denoise") is not None:
        resolved["denoise"] = float(option["denoise"])
    if option.get("face_select"):
        resolved["face_select"] = str(option["face_select"])
    if option.get("face_select_index") is not None:
        resolved["face_select_index"] = int(option["face_select_index"])
    seed = int(params.get("seed", 42)) + int(shot.get("index", 0))
    resolved["seed"] = seed % (2**32)
    return resolved


def build_face_refine_workflow(
    params: dict[str, Any],
    shot: dict[str, Any],
    *,
    source_video_path: str,
    reference_image_name: str | None,
    filename_prefix: str,
    fps: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the API-format workflow for one shot and the effective shot params."""

    effective = resolve_shot_params(params, shot)
    frame_count = int(shot.get("frame_count", 0))
    if frame_count <= 0:
        raise ValueError("shot frame_count must be positive")
    if not reference_image_name and effective.get("mode") == "swap":
        raise ValueError("swap mode requires a reference image")
    canvas = int(effective["canvas"])
    model_node = "8"
    workflow: dict[str, Any] = {
        "1": {
            "class_type": "VHS_LoadVideoPath",
            "inputs": {
                "video": str(source_video_path),
                "force_rate": 0,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": frame_count,
                "skip_first_frames": int(shot.get("start_frame", 0)),
                "select_every_nth": 1,
                "format": "None",
            },
        },
        "2": {
            "class_type": "H3FaceTrackCrop",
            "inputs": {
                "images": ["1", 0],
                "detector": str(effective["detector"]),
                "confidence": float(effective["confidence"]),
                "crop_factor": float(effective["crop_factor"]),
                "canvas_width": canvas,
                "canvas_height": canvas,
                "canvas_mode": str(effective.get("canvas_mode") or "manual"),
                "smooth_window": int(effective["smooth_window"]),
                "size_smooth_window": int(effective["size_smooth_window"]),
                "smooth_method": "gaussian",
                "size_mode": "per_frame",
                "identity_track": bool(effective.get("identity_track", False)),
                "identity_threshold": 0.28,
                "select": str(effective["face_select"]),
                "fallback_detector": "none",
                "fallback_head_frac": 0.5,
                "select_index": int(effective["face_select_index"]),
                "identity_model": str(effective.get("identity_model") or "clip_vision"),
                "cut_detection": "none",
                "cut_threshold": 3.0,
                "absent_shots": "off",
                "X": 0,
                "Y": 0,
                "frame_index": 0,
            },
        },
    }
    if reference_image_name:
        workflow["3"] = {"class_type": "LoadImage", "inputs": {"image": reference_image_name}}
        ref_source = "uploaded"
    else:
        # Refine with no reference: use the subject's own tracked face crop as
        # the identity anchor (mid-shot frame, clamped to the batch).
        mid = max(0, min(frame_count - 1, frame_count // 2))
        workflow["3"] = {
            "class_type": "ImageFromBatch",
            "inputs": {"image": ["2", 0], "batch_index": mid, "length": 1},
        }
        ref_source = "self"
    prompt_text = str(effective.get("prompt") or DEFAULT_PROMPT)
    workflow["4"] = {
        "class_type": "MiniMaxH3ReferenceToVideo",
        "inputs": {
            "clip": ["6", 0],
            "vae": ["5", 0],
            "audio_vae": ["7", 0],
            "prompt": prompt_text,
            "width": ["2", 4],
            "height": ["2", 5],
            "length": ["2", 6],
            "ref_image_size": "match",
            "ref_images.ref_image_0": ["3", 0],
        },
    }
    workflow["5"] = {"class_type": "VAELoader", "inputs": {"vae_name": str(effective["video_vae"])}}
    workflow["6"] = {
        "class_type": "CLIPLoader",
        "inputs": {"clip_name": str(effective["clip_name"]), "type": "minimax", "device": "default"},
    }
    workflow["7"] = {"class_type": "VAELoader", "inputs": {"vae_name": str(effective["audio_vae"])}}
    workflow["8"] = {
        "class_type": "UNETLoader",
        "inputs": {"unet_name": str(effective["unet"]), "weight_dtype": "default"},
    }
    lora_name = effective.get("lora")
    if lora_name:
        workflow["9"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["8", 0], "lora_name": str(lora_name), "strength_model": 1.0},
        }
        model_node = "9"
    workflow.update(
        {
            "10": {
                "class_type": "H3InjectVideoLatent",
                "inputs": {"av_latent": ["4", 1], "images": ["2", 0], "vae": ["5", 0]},
            },
            "11": {
                "class_type": "BasicGuider",
                "inputs": {"model": [model_node, 0], "conditioning": ["4", 0]},
            },
            "12": {
                "class_type": "BasicScheduler",
                "inputs": {
                    "model": [model_node, 0],
                    "scheduler": "simple",
                    "steps": int(effective["steps"]),
                    "denoise": float(effective["denoise"]),
                },
            },
            "13": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
            "14": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(effective["seed"])}},
            "15": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["14", 0],
                    "guider": ["11", 0],
                    "sampler": ["13", 0],
                    "sigmas": ["12", 0],
                    "latent_image": ["10", 0],
                },
            },
            "16": {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["5", 0]}},
            "17": {
                "class_type": "H3FaceStitch",
                "inputs": {
                    "base_images": ["1", 0],
                    "refined_crops": ["16", 0],
                    "transform": ["2", 1],
                    "paste_region": "face_only",
                    "mask_dilation": int(effective["mask_dilation"]),
                    "feather": int(effective["feather"]),
                    "colour_match": float(effective["colour_match"]),
                    "blend": float(effective["blend"]),
                    "undetected_frames": "fade_out",
                    "feather_scales_with_crop": False,
                },
            },
            "18": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["17", 0],
                    "audio": ["1", 2],
                    "frame_rate": round(float(fps), 3) if fps else 24,
                    "loop_count": 0,
                    "filename_prefix": filename_prefix,
                    "format": "video/h264-mp4",
                    "pingpong": False,
                    "save_output": True,
                },
            },
            REPORT_NODE_ID: {"class_type": "PreviewAny", "inputs": {"source": ["2", 3]}},
        }
    )
    effective["ref_source"] = ref_source
    effective["reference_image_name"] = reference_image_name
    effective["filename_prefix"] = filename_prefix
    return workflow, effective


def workflow_node_names(workflow: dict[str, Any]) -> set[str]:
    return {
        str(node.get("class_type"))
        for node in workflow.values()
        if isinstance(node, dict) and node.get("class_type")
    }


__all__ = [
    "DEFAULT_DENOISE",
    "DEFAULT_MODELS",
    "DEFAULT_PROMPT",
    "REPORT_NODE_ID",
    "build_face_refine_workflow",
    "normalize_optional_name",
    "parse_face_report",
    "resolve_shot_params",
    "workflow_node_names",
]
