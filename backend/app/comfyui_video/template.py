"""SingularityV3 ComfyUI video workflow template and API-format builder.

Template files live in ``config/video-workflows/`` (override/search with
``TELA_VIDEO_WORKFLOW_DIR``).  Each JSON file documents the 9-node ComfyUI
API graph used by the MiniMax H3 TimelineDirector pack (Songssx fork):

    UNETLoader(1) + CLIPLoader(2) + VAELoader(3, video) + VAELoader(8, audio)
      -> BasicScheduler(9)
      -> MiniMaxH3TimelinePlanner(11)   # timeline_data: segments/ref image/SelfLift
      -> KSamplerSelect(13)
      -> MiniMaxH3FiniteSegmentVideoSampler(30)
      -> SaveVideo(29)                  # mp4 h264 + aac

``build_workflow`` deep-copies the template graph and parameterizes models,
seed, sampler/scheduler, resolution, prompts, reference image and segment
layout (default 2 segments ``[0-192]`` / ``[187-396]`` with a 5-frame overlap
and SelfLift second pass of 2 steps).  Stdlib only; no network or GPU access.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATE_DIR_NAME = ("config", "video-workflows")
DEFAULT_TEMPLATE_ID = "singularityv3"
VIDEO_MAX_SEED = 2**32 - 1

BUILTIN_TEMPLATE: dict[str, Any] = {
    "id": DEFAULT_TEMPLATE_ID,
    "name": "SingularityV3 (MiniMax H3 TimelineDirector)",
    "description": "SingularityV3 9-node video workflow (2-segment timeline + SelfLift second pass).",
    "workflow": {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": "Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors",
                "weight_dtype": "default",
            },
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
                "type": "minimax",
                "device": "default",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "minimax_h3_video_vae_fp16.safetensors"},
        },
        "8": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"},
        },
        "9": {
            "class_type": "BasicScheduler",
            "inputs": {
                "scheduler": "simple",
                "steps": 8,
                "denoise": 1.0,
                "model": ["1", 0],
            },
        },
        "11": {
            "class_type": "MiniMaxH3TimelinePlanner",
            "inputs": {
                "width": 1920,
                "height": 1088,
                "generation_seconds": 8.708333333333334,
                "timeline_data": "{}",
            },
        },
        "13": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "29": {
            "class_type": "SaveVideo",
            "inputs": {
                "filename_prefix": "video/SingularityV3",
                "format": "mp4",
                "format.codec": "h264",
                "format.codec.encoding": "auto",
                "codec": "auto",
                "video-preview": "",
                "video": ["30", 1],
            },
        },
        "30": {
            "class_type": "MiniMaxH3FiniteSegmentVideoSampler",
            "inputs": {
                "seed": 42,
                "continue_audio_latent": True,
                "ref_image_size": "match",
                "model": ["1", 0],
                "clip": ["2", 0],
                "vae": ["3", 0],
                "audio_vae": ["8", 0],
                "finite_plan": ["11", 2],
                "sampler": ["13", 0],
                "sigmas": ["9", 0],
            },
        },
    },
    "defaults": {
        "unet_name": "Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors",
        "clip_name": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "video_vae": "minimax_h3_video_vae_fp16.safetensors",
        "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
        "weight_dtype": "default",
        "clip_type": "minimax",
        "scheduler": "simple",
        "steps": 8,
        "denoise": 1.0,
        "sampler": "euler",
        "fps": 24,
        "resolution": "landscape_16_9",
        "width": 1920,
        "height": 1088,
        "segment_count": 2,
        "segments": [
            {"start_frame": 0, "end_frame": 192},
            {"start_frame": 187, "end_frame": 396},
        ],
        "overlap_frames": 5,
        "second_pass": True,
        "second_pass_model": "minimax_h3_latent_upscaler_3d_bf16.safetensors",
        "second_pass_high_steps": 2,
        "video_audio_enabled": True,
        "continue_audio_latent": True,
        "ref_image_size": "match",
        "filename_prefix": "video/SingularityV3",
        "input_subfolder": "minimax_h3_timeline_director",
        "save_format": "mp4",
        "save_codec": "h264",
    },
    "models": [
        {
            "name": "Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors",
            "role": "default",
        },
        {
            "name": "Minimax-h3_Singularity_ref2va_v3_pruned_int8.safetensors",
            "role": "alternative",
        },
        {
            "name": "Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_TurboFusion8s_pruned_int8_convrot.safetensors",
            "role": "alternative",
        },
    ],
    "resolutions": [
        {"id": "landscape_16_9", "label": "1920×1088 (16:9)", "width": 1920, "height": 1088},
        {"id": "portrait_9_16", "label": "1088×1920 (9:16)", "width": 1088, "height": 1920},
        {"id": "square_1_1", "label": "1088×1088 (1:1)", "width": 1088, "height": 1088},
        {"id": "landscape_16_9_720", "label": "1280×720 (16:9)", "width": 1280, "height": 720},
    ],
    "nodes": {
        "1": {"class_type": "UNETLoader", "role": "diffusion model"},
        "2": {"class_type": "CLIPLoader", "role": "Qwen3-VL text/multimodal encoder"},
        "3": {"class_type": "VAELoader", "role": "video VAE"},
        "8": {"class_type": "VAELoader", "role": "audio VAE"},
        "9": {"class_type": "BasicScheduler", "role": "simple scheduler (steps/denoise)"},
        "11": {"class_type": "MiniMaxH3TimelinePlanner", "role": "timeline planner"},
        "13": {"class_type": "KSamplerSelect", "role": "sampler selection"},
        "29": {"class_type": "SaveVideo", "role": "mp4 output"},
        "30": {"class_type": "MiniMaxH3FiniteSegmentVideoSampler", "role": "finite segment sampler"},
    },
    "notes": [
        "9-node SingularityV3 API workflow; timeline_data defaults to 2 segments [0-192]/[187-396].",
        "SelfLift second pass: secondPass=true, secondPassModel=minimax_h3_latent_upscaler_3d_bf16.safetensors, secondPassHighSteps=2.",
    ],
}


class TemplateNotFound(LookupError):
    """Raised when a requested video workflow template id does not exist."""

    def __init__(self, template_id: str, available: list[str]):
        super().__init__(template_id)
        self.template_id = template_id
        self.available = available


def _template_dirs(data_root: str | os.PathLike[str] | None = None) -> list[Path]:
    dirs: list[Path] = []
    env_dir = (os.getenv("TELA_VIDEO_WORKFLOW_DIR") or "").strip()
    if env_dir:
        dirs.append(Path(env_dir).expanduser())
    dirs.append(_REPO_ROOT.joinpath(*_TEMPLATE_DIR_NAME))
    if data_root is not None:
        dirs.append(Path(data_root).expanduser() / Path(*_TEMPLATE_DIR_NAME))
    unique: list[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory)
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def _load_template_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    template_id = str(data.get("id") or path.stem)
    if not _TEMPLATE_ID_RE.match(template_id):
        return None
    if not isinstance(data.get("workflow"), dict) or not isinstance(data.get("defaults"), dict):
        return None
    merged = copy.deepcopy(BUILTIN_TEMPLATE)
    merged.update(data)
    merged["id"] = template_id
    merged["defaults"] = {**BUILTIN_TEMPLATE["defaults"], **data["defaults"]}
    merged["workflow"] = data["workflow"]
    return merged


def list_templates(data_root: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Return all discoverable video workflow templates (file templates override builtin)."""

    found: dict[str, dict[str, Any]] = {}
    for directory in _template_dirs(data_root):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            template = _load_template_file(path)
            if template is not None:
                found[template["id"]] = template
    if not found:
        found[BUILTIN_TEMPLATE["id"]] = copy.deepcopy(BUILTIN_TEMPLATE)
    return [found[key] for key in sorted(found)]


def load_template(
    template_id: str = DEFAULT_TEMPLATE_ID,
    data_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Load one template by id; falls back to the builtin template."""

    if not template_id or not _TEMPLATE_ID_RE.match(template_id):
        raise TemplateNotFound(str(template_id), [item["id"] for item in list_templates(data_root)])
    found: dict[str, Any] | None = None
    for directory in _template_dirs(data_root):
        candidate = directory / f"{template_id}.json"
        if candidate.is_file():
            template = _load_template_file(candidate)
            if template is not None and template["id"] == template_id:
                found = template
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            template = _load_template_file(path)
            if template is not None and template["id"] == template_id:
                found = template
    if found is not None:
        return found
    if template_id == BUILTIN_TEMPLATE["id"]:
        return copy.deepcopy(BUILTIN_TEMPLATE)
    raise TemplateNotFound(template_id, [item["id"] for item in list_templates(data_root)])


def template_summary(template: dict[str, Any]) -> dict[str, Any]:
    """Serialize a template without the full graph prompts / raw workflow."""

    defaults = template.get("defaults") if isinstance(template.get("defaults"), dict) else {}
    workflow = template.get("workflow") if isinstance(template.get("workflow"), dict) else {}
    return {
        "id": template.get("id"),
        "name": template.get("name"),
        "description": template.get("description"),
        "defaults": defaults,
        "resolutions": template.get("resolutions") or [],
        "models": template.get("models") or [],
        "nodes": template.get("nodes") or {},
        "node_count": len(workflow),
        "nodes_present": sorted(str(key) for key in workflow),
        "notes": template.get("notes") or [],
    }


def validate_filename_prefix(value: str) -> str:
    text = (value or "").strip()
    if (
        not text
        or len(text) > 120
        or ".." in text
        or text.startswith(("/", "\\"))
        or "\\" in text
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise ValueError("filename_prefix is invalid")
    return text


def validate_input_image_name(value: str) -> str:
    """Validate a ComfyUI input-relative path (forward slashes only)."""

    text = (value or "").strip().replace("\\", "/")
    if (
        not text
        or len(text) > 240
        or text.startswith("/")
        or ".." in text.split("/")
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise ValueError("input_image_name is invalid")
    return text


def split_segments(total_frames: int, count: int, overlap_frames: int) -> list[dict[str, int]]:
    """Split *total_frames* into *count* segments with a boundary overlap."""

    total = max(1, int(total_frames))
    count = max(1, int(count))
    overlap = max(0, min(int(overlap_frames), total))
    if count == 1:
        return [{"start_frame": 0, "end_frame": total}]
    bounds = [round(index * total / count) for index in range(count + 1)]
    segments: list[dict[str, int]] = []
    for index in range(count):
        # Extend each segment backwards by ``overlap`` frames so adjacent
        # segments overlap by exactly ``overlap_frames`` (not twice that).
        start = max(0, bounds[index] - (overlap if index > 0 else 0))
        end = bounds[index + 1]
        if end <= start:
            raise ValueError("segment layout produced an empty segment")
        segments.append({"start_frame": start, "end_frame": end})
    return segments


def build_workflow(
    template: dict[str, Any],
    params: dict[str, Any],
    *,
    input_image: dict[str, Any],
) -> dict[str, Any]:
    """Build the ComfyUI ``/prompt`` API workflow from template + resolved params."""

    workflow = copy.deepcopy(template.get("workflow") or BUILTIN_TEMPLATE["workflow"])
    defaults = template.get("defaults") if isinstance(template.get("defaults"), dict) else {}
    for node_id in ("1", "2", "3", "8", "9", "11", "13", "29", "30"):
        if node_id not in workflow:
            workflow[node_id] = copy.deepcopy(BUILTIN_TEMPLATE["workflow"][node_id])

    width = int(params["width"])
    height = int(params["height"])
    fps = float(params["fps"])
    segments = params.get("segments") or []
    prompts = params.get("prompts") or []
    if not segments:
        raise ValueError("segments are required")
    if len(prompts) != len(segments):
        raise ValueError("prompt count must match segment count")
    for prompt in prompts:
        if not str(prompt or "").strip():
            raise ValueError("every segment prompt must be non-empty")

    image_name = str(input_image.get("name") or "").strip()
    image_file = str(input_image.get("file") or "").strip()
    if not image_file:
        raise ValueError("input image is required")
    image_id = str(input_image.get("id") or "img_ref_1")
    timeline_images = [
        {
            "id": image_id,
            "file": image_file,
            "name": image_name or image_file.rsplit("/", 1)[-1],
            "width": int(input_image.get("width") or 0),
            "height": int(input_image.get("height") or 0),
        }
    ]

    timeline_segments: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        start = int(segment["start_frame"])
        end = int(segment["end_frame"])
        timeline_segments.append(
            {
                "images": [image_id],
                "audios": [],
                "prompt": str(prompts[index]).strip(),
                "startFrame": start,
                "endFrame": end,
            }
        )

    last = segments[-1]
    last_start = int(last["start_frame"])
    last_end = int(last["end_frame"])
    last_len = max(1, last_end - last_start)
    generation_seconds = round(last_len / fps, 12)
    selection = {
        "start": round(last_start / fps, 12),
        "duration": generation_seconds,
    }
    timeline_data = {
        "version": 10,
        "fps": fps if not float(fps).is_integer() else int(fps),
        "globalPrompt": str(params.get("global_prompt") or ""),
        "secondPass": bool(params.get("second_pass", True)),
        "secondPassModel": str(params.get("second_pass_model") or ""),
        "secondPassHighSteps": int(params.get("second_pass_high_steps", 2)),
        "selection": selection,
        "videoAudioEnabled": bool(params.get("video_audio_enabled", True)),
        "videoClips": [],
        "images": timeline_images,
        "audios": [],
        "segmentConfig": {
            "count": len(timeline_segments),
            "mode": "timeline",
            "segments": timeline_segments,
            "activeIndex": len(timeline_segments) - 1,
        },
    }

    workflow["1"]["inputs"]["unet_name"] = str(params["unet_name"])
    workflow["1"]["inputs"]["weight_dtype"] = str(params.get("weight_dtype") or "default")
    workflow["2"]["inputs"]["clip_name"] = str(params["clip_name"])
    workflow["2"]["inputs"]["type"] = str(params.get("clip_type") or "minimax")
    workflow["2"]["inputs"]["device"] = "default"
    workflow["3"]["inputs"]["vae_name"] = str(params["video_vae"])
    workflow["8"]["inputs"]["vae_name"] = str(params["audio_vae"])
    workflow["9"]["inputs"].update(
        {
            "scheduler": str(params["scheduler"]),
            "steps": int(params["steps"]),
            "denoise": float(params["denoise"]),
            "model": ["1", 0],
        }
    )
    workflow["11"]["inputs"].update(
        {
            "width": width,
            "height": height,
            "generation_seconds": generation_seconds,
            "timeline_data": json.dumps(timeline_data, ensure_ascii=False, separators=(",", ":")),
        }
    )
    workflow["13"]["inputs"]["sampler_name"] = str(params["sampler"])
    workflow["29"]["inputs"].update(
        {
            "filename_prefix": str(params["filename_prefix"]),
            "format": str(defaults.get("save_format") or "mp4"),
            "format.codec": str(defaults.get("save_codec") or "h264"),
            "video": ["30", 1],
        }
    )
    workflow["30"]["inputs"].update(
        {
            "seed": int(params["seed"]) % (VIDEO_MAX_SEED + 1),
            "continue_audio_latent": bool(params.get("continue_audio_latent", True)),
            "ref_image_size": str(params.get("ref_image_size") or "match"),
            "model": ["1", 0],
            "clip": ["2", 0],
            "vae": ["3", 0],
            "audio_vae": ["8", 0],
            "finite_plan": ["11", 2],
            "sampler": ["13", 0],
            "sigmas": ["9", 0],
        }
    )
    return workflow


__all__ = [
    "BUILTIN_TEMPLATE",
    "DEFAULT_TEMPLATE_ID",
    "VIDEO_MAX_SEED",
    "TemplateNotFound",
    "build_workflow",
    "list_templates",
    "load_template",
    "split_segments",
    "template_summary",
    "validate_filename_prefix",
    "validate_input_image_name",
]
