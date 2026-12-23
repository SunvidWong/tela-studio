"""ComfyUI image workflow presets (Krea2 白玉 AIO text-to-image and friends).

Preset files live in the repo ``config/image-presets/`` folder (or a directory
named by ``TELA_IMAGE_PRESETS_DIR``).  Each JSON file describes a parameterized
ComfyUI **API-format** workflow (the ``nodes`` mapping accepted by
``POST /prompt``) together with default parameters, resolution presets and
notes.  ``build_workflow`` turns a preset + resolved parameters into the API
workflow dict, keeping the original UI workflow's node semantics:

    CheckpointLoaderSimple -> [LoraLoaderModelOnly] -> [PathchSageAttentionKJ]
      -> CLIPTextEncode (positive) / CLIPTextEncode|ConditioningZeroOut (negative)
      -> EmptyLatentImage -> KSampler -> VAEDecode
      -> [ImageScaleToTotalPixels -> SeedVR2 upscale]
      -> [LayerColor -> LayerFilter postprocess]
      -> SaveImage

Only the Python standard library is used here; no network or GPU access.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

_PRESET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_REPO_ROOT = Path(__file__).resolve().parents[3]
_PRESET_DIR_NAME = ("config", "image-presets")
SEEDVR2_MAX_SEED = 2**32 - 1

BUILTIN_PRESET: dict[str, Any] = {
    "id": "krea2-white-marble-t2i",
    "name": "Krea2 白玉 AIO 文生图",
    "description": (
        "Krea2-turbo-White_Marble-AIO V1 文生图：KSampler 8 steps / cfg 1 / euler / simple，"
        "可选 LoRA、SeedVR2 放大与 LayerColor/LayerFilter 后期。"
    ),
    "workflow": "krea2-white-marble-t2i",
    "source_workflow": "krea2🌸白玉AIO🌸文生图.json",
    "defaults": {
        "checkpoint": "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors",
        "lora_name": "krea2\\breast_size_v2_krea2_loraholic.safetensors",
        "lora_weight": 1.0,
        "positive_prompt": "一位亚洲女性，雨夜修表铺门口，暖黄灯光，电影感人像，高清细节",
        "negative_prompt": "",
        "resolution": "portrait_9_16",
        "width": 1088,
        "height": 1920,
        "steps": 8,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "simple",
        "denoise": 1.0,
        "batch_size": 1,
        "sage_attention": "auto",
        "filename_prefix": "Tela/krea2-white-marble",
        "upscale": {
            "enabled": False,
            "resolution": 2160,
            "scale": None,
            "max_resolution": 6000,
            "dit_model": "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
            "vae_model": "ema_vae_fp16.safetensors",
            "device": "cuda:0",
            "blocks_to_swap": 32,
            "swap_io_components": True,
            "offload_device": "cpu",
            "attention_mode": "sdpa",
            "color_correction": "lab",
            "pre_scale_megapixels": 1.0,
            "pre_scale_method": "lanczos",
        },
        "postprocess": {
            "enabled": False,
            "brightness": 1.1,
            "contrast": 0.95,
            "saturation": 1.0,
            "grain_power": 0.2,
            "grain_scale": 0.2,
            "grain_sat": 0.0,
        },
    },
    "resolutions": [
        {"id": "portrait_9_16", "label": "1088×1920 (9:16) 竖屏", "width": 1088, "height": 1920},
        {"id": "landscape_16_9", "label": "1376×768 (16:9) 横屏", "width": 1376, "height": 768},
        {"id": "portrait_2_3", "label": "1024×1536 (2:3) 竖屏", "width": 1024, "height": 1536},
        {"id": "landscape_3_2", "label": "1536×1024 (3:2) 横屏", "width": 1536, "height": 1024},
        {"id": "square_1_1", "label": "1024×1024 (1:1) 方形", "width": 1024, "height": 1024},
        {"id": "portrait_720_1280", "label": "720×1280 (9:16) 竖屏", "width": 720, "height": 1280},
        {"id": "landscape_1280_720", "label": "1280×720 (16:9) 横屏", "width": 1280, "height": 720},
        {"id": "portrait_832_1216", "label": "832×1216 (13:19) 竖屏", "width": 832, "height": 1216},
        {"id": "landscape_1216_832", "label": "1216×832 (19:13) 横屏", "width": 1216, "height": 832},
    ],
    "upscale_resolutions": [1080, 1440, 2160, 2880, 3240, 4320],
    "checkpoint_hints": [
        "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors",
        "Krea2-turbo-White_Marble-AIO_V1_BF16.safetensors",
        "qwen-image-2.1",
        "flux",
    ],
    "notes": [
        "预设文件：config/image-presets/krea2-white-marble-t2i.json；此内建副本用于只部署 backend 时的回退。",
        "默认 LoRA 为 gpu-host 已安装的 krea2\\breast_size_v2_krea2_loraholic.safetensors（Windows 分隔符）；若主机装有原工作流的 KREA2-胸部滑块.safetensors，可在 UI 改选或修改 preset defaults.lora_name。",
        "SeedVR2VideoUpscaler 的 seed 输入上限为 2**32-1；全流程 seed 统一限制为 0..2**32-1。",
    ],
}


class PresetNotFound(LookupError):
    """Raised when a requested preset id does not exist."""

    def __init__(self, preset_id: str, available: list[str]):
        super().__init__(preset_id)
        self.preset_id = preset_id
        self.available = available


def _preset_dirs(data_root: str | os.PathLike[str] | None = None) -> list[Path]:
    dirs: list[Path] = []
    env_dir = (os.getenv("TELA_IMAGE_PRESETS_DIR") or "").strip()
    if env_dir:
        dirs.append(Path(env_dir).expanduser())
    dirs.append(_REPO_ROOT.joinpath(*_PRESET_DIR_NAME))
    if data_root is not None:
        dirs.append(Path(data_root).expanduser() / Path(*_PRESET_DIR_NAME))
    unique: list[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory)
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def _load_json_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    preset_id = str(data.get("id") or path.stem)
    if not _PRESET_ID_RE.match(preset_id):
        return None
    defaults = data.get("defaults")
    if not isinstance(defaults, dict):
        return None
    merged = copy.deepcopy(BUILTIN_PRESET)
    merged.update(data)
    merged["id"] = preset_id
    merged["defaults"] = {**BUILTIN_PRESET["defaults"], **defaults}
    if "upscale" in defaults or "upscale" in BUILTIN_PRESET["defaults"]:
        upscale_defaults = {
            **BUILTIN_PRESET["defaults"].get("upscale", {}),
            **(
                defaults.get("upscale", {})
                if isinstance(defaults.get("upscale"), dict)
                else {}
            ),
        }
        merged["defaults"]["upscale"] = upscale_defaults
    if "postprocess" in defaults or "postprocess" in BUILTIN_PRESET["defaults"]:
        post_defaults = {
            **BUILTIN_PRESET["defaults"].get("postprocess", {}),
            **(
                defaults.get("postprocess", {})
                if isinstance(defaults.get("postprocess"), dict)
                else {}
            ),
        }
        merged["defaults"]["postprocess"] = post_defaults
    return merged


def list_presets(data_root: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Return all discoverable presets keyed by id (file presets override builtin)."""

    found: dict[str, dict[str, Any]] = {}
    for directory in _preset_dirs(data_root):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            preset = _load_json_file(path)
            if preset is not None:
                found[preset["id"]] = preset
    if not found:
        found[BUILTIN_PRESET["id"]] = copy.deepcopy(BUILTIN_PRESET)
    return [found[key] for key in sorted(found)]


def load_preset(
    preset_id: str, data_root: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """Load one preset by id; falls back to the builtin preset."""

    if not preset_id or not _PRESET_ID_RE.match(preset_id):
        raise PresetNotFound(str(preset_id), [p["id"] for p in list_presets(data_root)])
    for directory in _preset_dirs(data_root):
        candidate = directory / f"{preset_id}.json"
        if candidate.is_file():
            preset = _load_json_file(candidate)
            if preset is not None and preset["id"] == preset_id:
                return preset
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            preset = _load_json_file(path)
            if preset is not None and preset["id"] == preset_id:
                return preset
    if preset_id == BUILTIN_PRESET["id"]:
        return copy.deepcopy(BUILTIN_PRESET)
    raise PresetNotFound(preset_id, [p["id"] for p in list_presets(data_root)])


def _cfg_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _cfg_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _cfg_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _cfg_str(value: Any, default: str) -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


def build_workflow(preset: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """Build a ComfyUI ``/prompt`` API-format workflow from resolved params."""

    defaults = preset.get("defaults") or {}
    upscale_defaults = defaults.get("upscale") if isinstance(defaults.get("upscale"), dict) else {}
    post_defaults = (
        defaults.get("postprocess") if isinstance(defaults.get("postprocess"), dict) else {}
    )
    upscale = params.get("upscale") if isinstance(params.get("upscale"), dict) else {}
    postprocess = (
        params.get("postprocess") if isinstance(params.get("postprocess"), dict) else {}
    )
    nodes: dict[str, Any] = {}

    checkpoint = _cfg_str(params.get("checkpoint"), _cfg_str(defaults.get("checkpoint"), ""))
    if not checkpoint:
        raise ValueError("checkpoint is required")

    nodes["73"] = {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": checkpoint},
        "_meta": {"title": "CheckpointLoaderSimple"},
    }
    model_ref: list[Any] = ["73", 0]

    lora_name = str(params.get("lora_name") or "").strip()
    lora_weight = _cfg_float(params.get("lora_weight"), 1.0)
    if lora_name and lora_name.lower() not in ("none", "null", "off", "无", "不使用"):
        nodes["77"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": model_ref,
                "lora_name": lora_name,
                "strength_model": lora_weight,
            },
            "_meta": {"title": "LoraLoaderModelOnly"},
        }
        model_ref = ["77", 0]

    if "sage_attention" in params:
        sage = params.get("sage_attention")
    else:
        sage = defaults.get("sage_attention", "auto")
    sage_text = str(sage or "").strip()
    if sage_text and sage_text.lower() not in ("off", "none", "false", "disabled", "0"):
        nodes["76"] = {
            "class_type": "PathchSageAttentionKJ",
            "inputs": {
                "model": model_ref,
                "sage_attention": sage_text,
                "allow_compile": False,
            },
            "_meta": {"title": "SAGE注意力补丁KJ"},
        }
        model_ref = ["76", 0]

    positive_prompt = str(params.get("prompt") or "").strip()
    if not positive_prompt:
        raise ValueError("prompt is required")
    nodes["67"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": positive_prompt, "clip": ["73", 1]},
        "_meta": {"title": "正向提示词"},
    }
    negative_prompt = str(params.get("negative_prompt") or "").strip()
    if negative_prompt:
        nodes["68"] = {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": negative_prompt, "clip": ["73", 1]},
            "_meta": {"title": "负向提示词"},
        }
        negative_ref: list[Any] = ["68", 0]
    else:
        nodes["74"] = {
            "class_type": "ConditioningZeroOut",
            "inputs": {"conditioning": ["67", 0]},
            "_meta": {"title": "ConditioningZeroOut（空负向）"},
        }
        negative_ref = ["74", 0]

    width = _cfg_int(params.get("width"), _cfg_int(defaults.get("width"), 1088))
    height = _cfg_int(params.get("height"), _cfg_int(defaults.get("height"), 1920))
    batch_size = _cfg_int(params.get("batch_size"), _cfg_int(defaults.get("batch_size"), 1))
    nodes["75"] = {
        "class_type": "EmptyLatentImage",
        "inputs": {"width": width, "height": height, "batch_size": batch_size},
        "_meta": {"title": "EmptyLatentImage"},
    }

    seed = _cfg_int(params.get("seed"), 0)
    steps = _cfg_int(params.get("steps"), _cfg_int(defaults.get("steps"), 8))
    cfg = _cfg_float(params.get("cfg"), _cfg_float(defaults.get("cfg"), 1.0))
    sampler = _cfg_str(params.get("sampler"), _cfg_str(defaults.get("sampler"), "euler"))
    scheduler = _cfg_str(params.get("scheduler"), _cfg_str(defaults.get("scheduler"), "simple"))
    denoise = _cfg_float(params.get("denoise"), _cfg_float(defaults.get("denoise"), 1.0))
    nodes["70"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "denoise": denoise,
            "model": model_ref,
            "positive": ["67", 0],
            "negative": negative_ref,
            "latent_image": ["75", 0],
        },
        "_meta": {"title": "KSampler"},
    }
    nodes["65"] = {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["70", 0], "vae": ["73", 2]},
        "_meta": {"title": "VAEDecode"},
    }
    image_ref: list[Any] = ["65", 0]

    if _cfg_bool(upscale.get("enabled"), False):
        target_resolution = _cfg_int(
            upscale.get("resolution"),
            _cfg_int(upscale_defaults.get("resolution"), 2160),
        )
        max_resolution = _cfg_int(
            upscale.get("max_resolution"),
            _cfg_int(upscale_defaults.get("max_resolution"), 6000),
        )
        if max_resolution < target_resolution:
            max_resolution = target_resolution
        device = _cfg_str(upscale.get("device"), _cfg_str(upscale_defaults.get("device"), "cuda:0"))
        offload = _cfg_str(
            upscale.get("offload_device"),
            _cfg_str(upscale_defaults.get("offload_device"), "cpu"),
        )
        nodes["89"] = {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": image_ref,
                "upscale_method": _cfg_str(
                    upscale.get("pre_scale_method"),
                    _cfg_str(upscale_defaults.get("pre_scale_method"), "lanczos"),
                ),
                "megapixels": _cfg_float(
                    upscale.get("pre_scale_megapixels"),
                    _cfg_float(upscale_defaults.get("pre_scale_megapixels"), 1.0),
                ),
                "resolution_steps": 1,
            },
            "_meta": {"title": "ImageScaleToTotalPixels"},
        }
        nodes["81"] = {
            "class_type": "SeedVR2LoadDiTModel",
            "inputs": {
                "model": _cfg_str(
                    upscale.get("dit_model"),
                    _cfg_str(upscale_defaults.get("dit_model"), "seedvr2_ema_3b_fp8_e4m3fn.safetensors"),
                ),
                "device": device,
                "blocks_to_swap": _cfg_int(
                    upscale.get("blocks_to_swap"),
                    _cfg_int(upscale_defaults.get("blocks_to_swap"), 32),
                ),
                "swap_io_components": _cfg_bool(
                    upscale.get("swap_io_components"),
                    _cfg_bool(upscale_defaults.get("swap_io_components"), True),
                ),
                "offload_device": offload,
                "attention_mode": _cfg_str(
                    upscale.get("attention_mode"),
                    _cfg_str(upscale_defaults.get("attention_mode"), "sdpa"),
                ),
            },
            "_meta": {"title": "SeedVR2LoadDiTModel"},
        }
        nodes["82"] = {
            "class_type": "SeedVR2LoadVAEModel",
            "inputs": {
                "model": _cfg_str(
                    upscale.get("vae_model"),
                    _cfg_str(upscale_defaults.get("vae_model"), "ema_vae_fp16.safetensors"),
                ),
                "device": device,
                "encode_tiled": True,
                "encode_tile_size": 512,
                "encode_tile_overlap": 64,
                "decode_tiled": True,
                "decode_tile_size": 512,
                "decode_tile_overlap": 64,
                "tile_debug": "false",
                "offload_device": offload,
            },
            "_meta": {"title": "SeedVR2LoadVAEModel"},
        }
        nodes["90"] = {
            "class_type": "SeedVR2VideoUpscaler",
            "inputs": {
                "image": ["89", 0],
                "dit": ["81", 0],
                "vae": ["82", 0],
                # Defensive fold: SeedVR2VideoUpscaler seed max is 2**32-1.
                "seed": seed % (SEEDVR2_MAX_SEED + 1),
                "resolution": target_resolution,
                "max_resolution": max_resolution,
                "batch_size": 1,
                "uniform_batch_size": False,
                "color_correction": _cfg_str(
                    upscale.get("color_correction"),
                    _cfg_str(upscale_defaults.get("color_correction"), "lab"),
                ),
                "temporal_overlap": 0,
                "prepend_frames": 0,
                "input_noise_scale": 0,
                "latent_noise_scale": 0,
                "offload_device": offload,
                "enable_debug": False,
            },
            "_meta": {"title": "SeedVR2VideoUpscaler"},
        }
        image_ref = ["90", 0]

    if _cfg_bool(postprocess.get("enabled"), False):
        nodes["78"] = {
            "class_type": "LayerColor: Brightness & Contrast",
            "inputs": {
                "image": image_ref,
                "brightness": _cfg_float(
                    postprocess.get("brightness"),
                    _cfg_float(post_defaults.get("brightness"), 1.1),
                ),
                "contrast": _cfg_float(
                    postprocess.get("contrast"),
                    _cfg_float(post_defaults.get("contrast"), 0.95),
                ),
                "saturation": _cfg_float(
                    postprocess.get("saturation"),
                    _cfg_float(post_defaults.get("saturation"), 1.0),
                ),
            },
            "_meta": {"title": "LayerColor: Brightness & Contrast"},
        }
        nodes["79"] = {
            "class_type": "LayerFilter: AddGrain",
            "inputs": {
                "image": ["78", 0],
                "grain_power": _cfg_float(
                    postprocess.get("grain_power"),
                    _cfg_float(post_defaults.get("grain_power"), 0.2),
                ),
                "grain_scale": _cfg_float(
                    postprocess.get("grain_scale"),
                    _cfg_float(post_defaults.get("grain_scale"), 0.2),
                ),
                "grain_sat": _cfg_float(
                    postprocess.get("grain_sat"),
                    _cfg_float(post_defaults.get("grain_sat"), 0.0),
                ),
            },
            "_meta": {"title": "LayerFilter: AddGrain"},
        }
        image_ref = ["79", 0]

    filename_prefix = _cfg_str(
        params.get("filename_prefix"),
        _cfg_str(defaults.get("filename_prefix"), "Tela/krea2-white-marble"),
    )
    nodes["85"] = {
        "class_type": "SaveImage",
        "inputs": {"images": image_ref, "filename_prefix": filename_prefix},
        "_meta": {"title": "SaveImage"},
    }
    return nodes


__all__ = [
    "BUILTIN_PRESET",
    "SEEDVR2_MAX_SEED",
    "PresetNotFound",
    "build_workflow",
    "list_presets",
    "load_preset",
]
