"""ComfyUI client extensions and status probing for video face editing.

Reuses the image API's HTTP client/config/error mapping (``app.image_api.comfyui``)
and adds:

* multipart upload into the ComfyUI input dir (``POST /upload/image``) for
  reference images and character-swap source videos;
* VHS/VideoCombine output extraction (``outputs[node].gifs``) and report text
  extraction (``PreviewAny`` ``text``);
* face-edit resource discovery (H3 FaceRefine / H3 / VHS nodes + model lists);
* a status payload with mode availability and local prerequisite checks.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from ..image_api.comfyui import (
    LOOPBACK_HOSTS,
    ComfyUIClient,
    ComfyUIConfig,
    ComfyUIError,
    ComfyUITimeout,
    ComfyUIUnavailable,
    ComfyUIUpstreamError,
    ComfyUIWorkflowError,
    validate_base_url,
)
from .character_swap import DEFAULT_MODELS as CHARACTER_SWAP_MODELS
from .character_swap import DEFAULT_STEPS as CHARACTER_SWAP_STEPS
from .character_swap import PIKA_TURBO_SIGMAS_6
from .media import local_prerequisites
from .workflow import DEFAULT_DENOISE, DEFAULT_MODELS, REPORT_NODE_ID

REQUIRED_NODES: dict[str, str] = {
    "vhs_load_video": "VHS_LoadVideoPath",
    "vhs_video_combine": "VHS_VideoCombine",
    "h3_face_track_crop": "H3FaceTrackCrop",
    "h3_face_stitch": "H3FaceStitch",
    "h3_inject_video_latent": "H3InjectVideoLatent",
    "minimax_h3_reference_to_video": "MiniMaxH3ReferenceToVideo",
    "load_image": "LoadImage",
    "image_from_batch": "ImageFromBatch",
    "vae_loader": "VAELoader",
    "clip_loader": "CLIPLoader",
    "unet_loader": "UNETLoader",
    "lora_loader": "LoraLoaderModelOnly",
    "basic_guider": "BasicGuider",
    "basic_scheduler": "BasicScheduler",
    "sampler_select": "KSamplerSelect",
    "random_noise": "RandomNoise",
    "sampler_custom_advanced": "SamplerCustomAdvanced",
    "vae_decode": "VAEDecode",
    "preview_any": "PreviewAny",
    "vhs_load_video_ffmpeg": "VHS_LoadVideoFFmpeg",
    "minimax_h3_add_guide": "MiniMaxH3AddGuide",
    "minimax_h3_sigma_shift": "MiniMaxH3SigmaShift",
    "model_attention_backend": "ModelAttentionBackend",
    "cfg_guider": "CFGGuider",
    "manual_sigmas": "ManualSigmas",
    "ltxv_separate_av_latent": "LTXVSeparateAVLatent",
    "vaedecode_audio": "VAEDecodeAudio",
    "empty_minimax_h3_latent_av": "EmptyMiniMaxH3LatentAV",
    "repeat_image_batch": "RepeatImageBatch",
    "image_batch": "ImageBatch",
}

OPTIONAL_NODES: dict[str, str] = {
    "h3_per_frame_denoise": "H3PerFrameDenoise",
    "director": "MiniMaxH3Director",
    "swap_studio_analyze_people": "SwapStudioAnalyzePeople",
    "swap_studio_composite_person": "SwapStudioCompositePerson",
    "text_generate_v2": "TextGenerateV2",
    "string_concatenate": "StringConcatenate",
}

_COMMON_MODE_NODES = (
    "vhs_load_video",
    "vhs_video_combine",
    "h3_face_track_crop",
    "h3_face_stitch",
    "h3_inject_video_latent",
    "minimax_h3_reference_to_video",
    "vae_loader",
    "clip_loader",
    "unet_loader",
    "lora_loader",
    "basic_guider",
    "basic_scheduler",
    "sampler_select",
    "random_noise",
    "sampler_custom_advanced",
    "vae_decode",
)
MODE_REQUIRED_NODES: dict[str, tuple[str, ...]] = {
    "refine": (*_COMMON_MODE_NODES, "image_from_batch", "preview_any"),
    "swap": (*_COMMON_MODE_NODES, "load_image", "preview_any"),
    "character_swap": (
        "vhs_load_video_ffmpeg",
        "vhs_video_combine",
        "minimax_h3_reference_to_video",
        "minimax_h3_add_guide",
        "minimax_h3_sigma_shift",
        "model_attention_backend",
        "cfg_guider",
        "sampler_custom_advanced",
        "sampler_select",
        "random_noise",
        "manual_sigmas",
        "basic_scheduler",
        "ltxv_separate_av_latent",
        "vae_decode",
        "vaedecode_audio",
        "empty_minimax_h3_latent_av",
        "vae_loader",
        "clip_loader",
        "unet_loader",
        "lora_loader",
        "load_image",
        "image_from_batch",
        "repeat_image_batch",
        "image_batch",
    ),
}


def _iso_now(now: float | None = None) -> str:
    stamp = time.time() if now is None else now
    return datetime.fromtimestamp(stamp, UTC).isoformat()


UPLOAD_VIDEO_EXTENSIONS: tuple[str, ...] = (".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi")
_UPLOAD_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_UPLOAD_DOTS_RE = re.compile(r"\.{2,}")


def sanitize_upload_subfolder(subfolder: str | None) -> str:
    """Normalize a ComfyUI input subfolder; reject traversal and unsafe segments."""

    raw = str(subfolder or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if raw.startswith("/") or "\x00" in raw or ".." in raw:
        raise ValueError(f"unsafe upload subfolder: {subfolder!r}")
    cleaned: list[str] = []
    for part in raw.split("/"):
        if not part:
            continue
        if part in (".", "..") or ".." in part:
            raise ValueError(f"unsafe upload subfolder: {subfolder!r}")
        name = _UPLOAD_NAME_RE.sub("_", part).strip("._-")
        if not name:
            raise ValueError(f"unsafe upload subfolder: {subfolder!r}")
        cleaned.append(name)
    return "/".join(cleaned)


def sanitize_upload_filename(
    filename: str | None,
    *,
    fallback: str = "upload.bin",
    allowed_extensions: tuple[str, ...] | None = None,
) -> str:
    """Return a safe single-segment filename for ComfyUI multipart uploads.

    Path separators and ``..`` segments never reach ComfyUI: only a whitelisted
    ``[A-Za-z0-9._-]`` basename is kept, with a deterministic fallback when the
    input is empty, unsafe or has a non-whitelisted extension.
    """

    raw = urllib.parse.unquote(str(filename or "")).strip().replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].replace("\x00", "")
    base = _UPLOAD_NAME_RE.sub("_", base)
    base = _UPLOAD_DOTS_RE.sub(".", base).strip("._-")
    if not base or base in (".", "..") or ".." in base:
        base = fallback
    if allowed_extensions and not base.lower().endswith(
        tuple(ext.lower() for ext in allowed_extensions)
    ):
        base = f"{base}{allowed_extensions[0]}"
    return base


def _norm_name(value: str | None) -> str:
    return str(value or "").strip().replace("\\", "/").lower()


def _combo_values(object_info: Mapping[str, Any], node_type: str, field: str) -> list[str]:
    node = object_info.get(node_type)
    if not isinstance(node, Mapping):
        return []
    inputs = node.get("input")
    if not isinstance(inputs, Mapping):
        return []
    spec = None
    for section in ("required", "optional"):
        group = inputs.get(section)
        if isinstance(group, Mapping) and field in group:
            spec = group.get(field)
            break
    if spec is None:
        return []
    if isinstance(spec, (list, tuple)) and spec:
        first = spec[0]
        if (
            isinstance(first, str)
            and first == "COMBO"
            and len(spec) > 1
            and isinstance(spec[1], Mapping)
        ):
            options = spec[1].get("options")
            if isinstance(options, (list, tuple)):
                return [str(item) for item in options if isinstance(item, (str, int, float))]
        if isinstance(first, (list, tuple)):
            return [str(item) for item in first if isinstance(item, (str, int, float))]
        if isinstance(first, str):
            return [first]
    if isinstance(spec, str):
        return [spec]
    return []


def _contains_model(values: list[str], wanted: str | None) -> bool:
    if not wanted:
        return False
    target = _norm_name(wanted)
    return any(_norm_name(item) == target for item in values)


def parse_face_resources(object_info: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract node availability + model lists needed by the face workflows."""

    info: Mapping[str, Any] = object_info if isinstance(object_info, Mapping) else {}
    nodes = {key: (node_type in info) for key, node_type in REQUIRED_NODES.items()}
    optional_nodes = {key: (node_type in info) for key, node_type in OPTIONAL_NODES.items()}
    unets = sorted(set(_combo_values(info, "UNETLoader", "unet_name")))
    loras = sorted(set(_combo_values(info, "LoraLoaderModelOnly", "lora_name")))
    clips = sorted(set(_combo_values(info, "CLIPLoader", "clip_name")))
    vaes = sorted(set(_combo_values(info, "VAELoader", "vae_name")))
    detectors = sorted(set(_combo_values(info, "H3FaceTrackCrop", "detector")))
    model_lists = {
        "unets": unets,
        "loras": loras,
        "clips": clips,
        "vaes": vaes,
        "detectors": detectors,
    }
    model_checks = {
        "unet": {"name": DEFAULT_MODELS["unet"], "available": _contains_model(unets, DEFAULT_MODELS["unet"])},
        "lora": {"name": DEFAULT_MODELS["lora"], "available": _contains_model(loras, DEFAULT_MODELS["lora"])},
        "clip": {"name": DEFAULT_MODELS["clip_name"], "available": _contains_model(clips, DEFAULT_MODELS["clip_name"])},
        "video_vae": {
            "name": DEFAULT_MODELS["video_vae"],
            "available": _contains_model(vaes, DEFAULT_MODELS["video_vae"]),
        },
        "audio_vae": {
            "name": DEFAULT_MODELS["audio_vae"],
            "available": _contains_model(vaes, DEFAULT_MODELS["audio_vae"]),
        },
        "detector": {
            "name": DEFAULT_MODELS["detector"],
            "available": any(
                _norm_name(item).split("/")[-1] == _norm_name(DEFAULT_MODELS["detector"])
                for item in detectors
            ),
        },
    }
    character_swap_checks = {
        "unet": {"name": CHARACTER_SWAP_MODELS["unet"], "available": _contains_model(unets, CHARACTER_SWAP_MODELS["unet"])},
        "turbo_lora": {
            "name": CHARACTER_SWAP_MODELS["turbo_lora"],
            "available": _contains_model(loras, CHARACTER_SWAP_MODELS["turbo_lora"]),
        },
        "swap_lora": {
            "name": CHARACTER_SWAP_MODELS["swap_lora"],
            "available": _contains_model(loras, CHARACTER_SWAP_MODELS["swap_lora"]),
        },
        "clip": {
            "name": CHARACTER_SWAP_MODELS["clip_name"],
            "available": _contains_model(clips, CHARACTER_SWAP_MODELS["clip_name"]),
        },
        "prompt_clip": {
            "name": CHARACTER_SWAP_MODELS["prompt_clip_name"],
            "available": _contains_model(clips, CHARACTER_SWAP_MODELS["prompt_clip_name"]),
        },
        "video_vae": {
            "name": CHARACTER_SWAP_MODELS["video_vae"],
            "available": _contains_model(vaes, CHARACTER_SWAP_MODELS["video_vae"]),
        },
        "audio_vae": {
            "name": CHARACTER_SWAP_MODELS["audio_vae"],
            "available": _contains_model(vaes, CHARACTER_SWAP_MODELS["audio_vae"]),
        },
    }
    missing_models = [
        {"key": key, "name": entry["name"]}
        for key, entry in model_checks.items()
        if not entry["available"]
    ]
    missing_character_swap_models = [
        {"key": key, "name": entry["name"]}
        for key, entry in character_swap_checks.items()
        if not entry["available"]
    ]
    missing_nodes = [key for key, present in nodes.items() if not present]
    return {
        "nodes": nodes,
        "optional_nodes": optional_nodes,
        "models": {
            **model_lists,
            "defaults": model_checks,
            "missing_defaults": missing_models,
            "character_swap_defaults": character_swap_checks,
            "missing_character_swap_defaults": missing_character_swap_models,
        },
        "missing_nodes": missing_nodes,
    }


def _mode_availability(resources: Mapping[str, Any]) -> dict[str, Any]:
    nodes = resources.get("nodes") if isinstance(resources.get("nodes"), Mapping) else {}
    models = resources.get("models") if isinstance(resources.get("models"), Mapping) else {}
    missing_models = models.get("missing_defaults", [])
    model_names = {item.get("key") for item in missing_models if isinstance(item, Mapping)}
    missing_character_swap = models.get("missing_character_swap_defaults", [])
    character_swap_missing = {
        item.get("key") for item in missing_character_swap if isinstance(item, Mapping)
    }
    modes: dict[str, Any] = {}
    for mode, required in MODE_REQUIRED_NODES.items():
        reasons: list[str] = []
        missing = [key for key in required if not nodes.get(key)]
        if missing:
            reasons.append("missing nodes: " + ", ".join(missing))
        if mode == "character_swap":
            needed = ["unet", "turbo_lora", "swap_lora", "clip", "video_vae", "audio_vae"]
            missing_models_for_mode = [name for name in needed if name in character_swap_missing]
            if missing_models_for_mode:
                reasons.append("missing models: " + ", ".join(missing_models_for_mode))
            modes[mode] = {"available": not reasons, "reasons": reasons}
            continue
        needed = ["unet", "lora", "clip", "video_vae", "audio_vae", "detector"]
        if mode == "refine":
            needed = [*needed, "image_from_batch"]
        missing_models_for_mode = [name for name in needed if name in model_names]
        if missing_models_for_mode:
            reasons.append("missing models: " + ", ".join(missing_models_for_mode))
        modes[mode] = {"available": not reasons, "reasons": reasons}
    modes["replace"] = {
        "available": False,
        "reserved": True,
        "reason": (
            "换人（person_replace）预留接口：本版置灰并回 501 mode_not_implemented；"
            "计划接 Director rv2v / SwapStudio（见 docs/VIDEO_FACE_SWAP.md）"
        ),
    }
    return modes


def status_payload(
    client: ComfyUIClient,
    config: ComfyUIConfig,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the ``GET /api/v1/face-swap/status`` payload without raising."""

    started = time.monotonic()
    checked_at = _iso_now(now)
    empty_resources = parse_face_resources({})
    prerequisites = local_prerequisites()
    result: dict[str, Any] = {
        "available": False,
        "ok": False,
        "base_url": config.base_url,
        "checked_at": checked_at,
        "latency_ms": None,
        "server": None,
        "system": None,
        "resources": empty_resources,
        "modes": {
            "refine": {"available": False, "reasons": ["ComfyUI unavailable"]},
            "swap": {"available": False, "reasons": ["ComfyUI unavailable"]},
            "character_swap": {"available": False, "reasons": ["ComfyUI unavailable"]},
            "replace": {
                "available": False,
                "reserved": True,
                "reason": "换人（person_replace）预留接口：本版回 501 mode_not_implemented",
            },
        },
        "prerequisites": prerequisites,
        "defaults": {
            "denoise": DEFAULT_DENOISE,
            "steps": 8,
            "canvas": 512,
            "crop_factor": 2.5,
            "feather": 24,
            "mask_dilation": 24,
            "models": DEFAULT_MODELS,
            "modes": ["refine", "swap", "character_swap", "replace"],
            "character_swap": {
                "denoise": 1.0,
                "steps": CHARACTER_SWAP_STEPS,
                "seed": 42,
                "sampler": "euler",
                "sigmas_6": PIKA_TURBO_SIGMAS_6,
                "turbo_lora_strength": 1.0,
                "swap_lora_strength": 1.0,
                "models": CHARACTER_SWAP_MODELS,
            },
        },
        "warnings": [],
        "error": None,
    }
    if not prerequisites["ffmpeg"]["available"] or not prerequisites["ffprobe"]["available"]:
        result["warnings"].append(
            {"code": "ffmpeg_missing", "message": "ffmpeg/ffprobe not found; set TELA_FFMPEG / TELA_FFPROBE"}
        )
    if not prerequisites["helper_python"]["configured"]:
        result["warnings"].append(
            {
                "code": "helper_python_not_configured",
                "message": (
                    "TELA_FACE_SWAP_PYTHON is not set; auto shot detection falls back to a single shot and "
                    "face QA is geometry-only (point it at a Python with scenedetect/ultralytics/cv2)"
                ),
            }
        )
    host = (urllib.parse.urlsplit(config.base_url).hostname or "").lower()
    if host and host not in LOOPBACK_HOSTS:
        result["warnings"].append(
            {
                "code": "comfyui_remote_source_path",
                "message": (
                    "ComfyUI base_url is not loopback: refine/swap VHS_LoadVideoPath reads source videos by "
                    "absolute path on the ComfyUI host, so Tela and ComfyUI must share the same filesystem "
                    "for those modes; reference images and character_swap source videos are uploaded into "
                    "the ComfyUI input dir via /upload/image"
                ),
            }
        )
    try:
        system = client.system_stats(timeout=config.status_timeout)
        system_info = system.get("system") if isinstance(system.get("system"), Mapping) else {}
        result["available"] = True
        result["ok"] = True
        result["system"] = {
            "os": system_info.get("os"),
            "comfyui_version": system_info.get("comfyui_version"),
            "python_version": system_info.get("python_version"),
            "ram_free": system_info.get("ram_free"),
            "devices": system.get("devices") if isinstance(system.get("devices"), list) else [],
        }
        result["server"] = {
            "comfyui_version": result["system"]["comfyui_version"],
            "python_version": result["system"]["python_version"],
            "device_count": len(result["system"]["devices"]),
        }
    except ComfyUIError as exc:
        result["error"] = exc.to_dict()
        result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return result

    try:
        info = client.object_info(timeout=config.status_timeout)
        resources = parse_face_resources(info)
        result["resources"] = resources
        result["modes"] = _mode_availability(resources)
    except ComfyUIError as exc:
        result["warnings"].append({"code": exc.code, "message": f"object_info failed: {exc.message}"})
        for mode in ("refine", "swap", "character_swap"):
            result["modes"][mode] = {"available": False, "reasons": ["object_info unavailable"]}
    result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    return result


class FaceComfyClient(ComfyUIClient):
    """ComfyUI client with multipart upload into the input directory."""

    def upload_input_file(
        self,
        filename: str,
        data: bytes,
        *,
        subfolder: str = "tela_faceswap",
        content_type: str = "application/octet-stream",
        overwrite: bool = True,
        fallback_name: str = "upload.bin",
        allowed_extensions: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Upload any file into ComfyUI's input dir and return its input-relative name."""

        safe_name = sanitize_upload_filename(
            filename,
            fallback=fallback_name,
            allowed_extensions=allowed_extensions,
        )
        safe_subfolder = sanitize_upload_subfolder(subfolder)
        try:
            response = self._client.post(
                "/upload/image",
                data={
                    "subfolder": safe_subfolder,
                    "overwrite": "true" if overwrite else "false",
                    "type": "input",
                },
                files={"image": (safe_name, data, content_type)},
                timeout=self.config.download_timeout,
            )
        except httpx.TimeoutException as exc:
            raise ComfyUITimeout(f"ComfyUI /upload/image timed out: {exc}") from exc
        except (httpx.HTTPError, OSError) as exc:
            raise ComfyUIUnavailable(f"ComfyUI unreachable at {self.config.base_url}: {exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            raise ComfyUIUpstreamError(
                f"ComfyUI /upload/image failed (HTTP {response.status_code})",
                details={"path": "/upload/image", "status": response.status_code},
            )
        if not isinstance(payload, dict) or not payload.get("name"):
            raise ComfyUIUpstreamError(
                "ComfyUI /upload/image returned an unexpected response",
                details={"path": "/upload/image"},
            )
        name = str(payload["name"])
        sub = str(payload.get("subfolder") or safe_subfolder or "").strip("/\\")
        load_name = f"{sub}/{name}" if sub else name
        return {
            "name": name,
            "subfolder": sub,
            "type": payload.get("type") or "input",
            "load_name": load_name,
        }

    def upload_image(
        self,
        filename: str,
        data: bytes,
        *,
        subfolder: str = "tela_faceswap",
        content_type: str = "application/octet-stream",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Upload a reference image into ComfyUI's input dir and return its LoadImage name."""

        return self.upload_input_file(
            filename,
            data,
            subfolder=subfolder,
            content_type=content_type,
            overwrite=overwrite,
            fallback_name="ref.png",
        )

    def upload_video(
        self,
        filename: str,
        data: bytes,
        *,
        subfolder: str = "tela_faceswap",
        content_type: str = "video/mp4",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Upload a source video into ComfyUI's input dir for VHS_LoadVideoFFmpeg."""

        return self.upload_input_file(
            filename,
            data,
            subfolder=subfolder,
            content_type=content_type,
            overwrite=overwrite,
            fallback_name="source.mp4",
            allowed_extensions=UPLOAD_VIDEO_EXTENSIONS,
        )


def extract_output_files(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Collect output files from a ComfyUI history entry (images/gifs/videos)."""

    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        return []
    files: list[dict[str, Any]] = []
    for node_id in sorted(outputs, key=str):
        node_out = outputs[node_id]
        if not isinstance(node_out, Mapping):
            continue
        for key in ("gifs", "videos", "images", "audio"):
            items = node_out.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, Mapping) and item.get("filename"):
                    files.append(
                        {
                            "filename": str(item["filename"]),
                            "subfolder": str(item.get("subfolder") or ""),
                            "type": str(item.get("type") or "output"),
                            "node_id": str(node_id),
                            "kind": key,
                            "format": item.get("format"),
                            "frame_rate": item.get("frame_rate"),
                        }
                    )
    return files


_VIDEO_SUFFIXES = (".mp4", ".webm", ".mkv", ".mov", ".m4v")


def pick_video_output(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in files:
        if str(item.get("filename", "")).lower().endswith(_VIDEO_SUFFIXES):
            return item
    for item in files:
        if item.get("kind") in ("gifs", "videos"):
            return item
    return None


def extract_report_text(entry: Mapping[str, Any], node_id: str = REPORT_NODE_ID) -> str | None:
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        return None

    def _text_of(node_out: Any) -> str | None:
        if not isinstance(node_out, Mapping):
            return None
        for key in ("text", "string", "report"):
            value = node_out.get(key)
            if isinstance(value, str) and value.strip():
                return value
            if isinstance(value, (list, tuple)) and value:
                joined = "\n".join(str(item) for item in value if item is not None)
                if joined.strip():
                    return joined
        return None

    direct = _text_of(outputs.get(node_id))
    if direct:
        return direct
    if node_id in outputs:
        # The configured report node ran but returned nothing.
        return None
    for node_out in outputs.values():
        text = _text_of(node_out)
        if text and ("faces:" in text or "frames=" in text or "subject:" in text):
            return text
    return None


__all__ = [
    "MODE_REQUIRED_NODES",
    "OPTIONAL_NODES",
    "REQUIRED_NODES",
    "UPLOAD_VIDEO_EXTENSIONS",
    "ComfyUIError",
    "ComfyUITimeout",
    "ComfyUIUnavailable",
    "ComfyUIUpstreamError",
    "ComfyUIWorkflowError",
    "FaceComfyClient",
    "extract_output_files",
    "extract_report_text",
    "parse_face_resources",
    "pick_video_output",
    "sanitize_upload_filename",
    "sanitize_upload_subfolder",
    "status_payload",
    "validate_base_url",
]
