"""Official MiniMax H3 character-swap v1.1 API workflow builder.

The graph mirrors the official native ``character_swap`` workflow
(``minimax_h3_character_swap_workflow_native_nodes_v1.1``) first-pass chain:

    CLIPLoader(qwen3vl_32b_minimax_h3_int8_convrot, type=minimax)
    UNETLoader(H3\\minimax_h3_ref2va_pruned_int8_convrot)
    VAELoader(video_vae) / VAELoader(audio_vae)
      -> MiniMaxH3SigmaShift(12, 3)
      -> ModelAttentionBackend("comfy kitchen attention")
      -> LoraLoaderModelOnly(pika_h3_flex_ref2va_v1_bf16, strength 1.0)
      -> LoraLoaderModelOnly(H3\\minimax_h3_character_swap_v1.1_ref2va_fro, strength 1.0)
    VHS_LoadVideoFFmpeg(input-relative uploaded source) + LoadImage(reference)
    EmptyMiniMaxH3LatentAV(width, height, length=17n+5)
      -> MiniMaxH3ReferenceToVideo(prompt=body_swap template, ref_image_0=ref)
      -> MiniMaxH3AddGuide(positive, latent, image=guide video, audio=guide audio, frame_idx=0)
      -> CFGGuider(cfg=1.0, positive == negative)
      -> SamplerCustomAdvanced(RandomNoise(seed), KSamplerSelect(euler),
                               ManualSigmas(6-step turbo) or BasicScheduler(steps))
      -> LTXVSeparateAVLatent -> VAEDecode(video) + VAEDecodeAudio(audio)
      -> VHS_VideoCombine(h264-mp4, original audio)

Prompt template: the official v1.1 ``body_swap`` single-line template with a
``{details}`` slot for the target appearance description and an ``{action}``
slot for the observed motion / timeline description.
"""

from __future__ import annotations

import math
import re
from typing import Any

DEFAULT_MODELS: dict[str, str] = {
    "unet": "H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "turbo_lora": "pika_h3_flex_ref2va_v1_bf16.safetensors",
    "swap_lora": "H3\\minimax_h3_character_swap_v1.1_ref2va_fro.safetensors",
    "clip_name": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    "prompt_clip_name": "qwen3.5_9b_w4a8_gptq.safetensors",
    "video_vae": "minimax_h3_video_vae_fp16.safetensors",
    "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
}

DEFAULT_STEPS = 6
DEFAULT_SEED = 42
DEFAULT_CFG = 1.0
DEFAULT_TURBO_LORA_STRENGTH = 1.0
DEFAULT_SWAP_LORA_STRENGTH = 1.0
DEFAULT_SHIFT_VIDEO = 12.0
DEFAULT_SHIFT_AUDIO = 3.0
DEFAULT_ATTENTION = "comfy kitchen attention"
DEFAULT_SAMPLER = "euler"
DEFAULT_GUIDE_FRAME_IDX = 0
DEFAULT_CRF = 19

# Whole-clip single-prompt safety caps (aligned 17n+5 frames / effective output pixels).
# 124 = 17*7+5 (~5.17s at 24fps), matching the official native workflow default latent
# length / context window.  Raise via env after benchmarking the target GPU.
DEFAULT_MAX_FRAMES = 124
DEFAULT_MAX_PIXELS = 1920 * 1088
ENV_MAX_FRAMES = "TELA_FACE_SWAP_CS_MAX_FRAMES"
ENV_MAX_PIXELS = "TELA_FACE_SWAP_CS_MAX_PIXELS"
ENV_POLL_TIMEOUT = "TELA_FACE_SWAP_CS_POLL_TIMEOUT"

# Official Pika-H3-Flex-Turbo 6-step LCM sigmas (native workflow "Pika Turbo sigmas").
PIKA_TURBO_SIGMAS_6 = "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"

# VHS_LoadVideoFFmpeg only reads files inside ComfyUI's input directory (the
# upstream validation rejects absolute paths with HTTP 400).  The pipeline
# uploads the source clip via /upload/image first and passes this relative name.
_INPUT_VIDEO_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]{1,240}$")

# Official body_swap prompt template pieces (workflow nodes 878/879/885).
_BODY_SWAP_PREFIX = "body_swap: subject_definitions: <Subject 1> is the "
_BODY_SWAP_MID = (
    " shown in <Picture 1>, whose exact identity, character design, anatomical configuration, "
    "geometry, silhouette, proportions, limb count, surface materials, textures and colors "
    "define the target video. The reference image is the sole authority for the subject's "
    "physical structure and visual style. The guide video provides the scene, background, "
    "environment, lighting, camera, framing, action, timing, motion and performance, not the "
    "subject's anatomy.  summary: [video generation + reference] Replace the main guide "
    "subject with <Subject 1>, preserving the reference design, fundamental body construction "
    "and original overall proportions while transferring the guide scene and performance "
    "through anatomically compatible motion.  detailed_description: [Shot 1] Retargeted scene: "
)
_BODY_SWAP_TAIL = (
    ". <Subject 1> reproduces the guide action sequence, timing, rhythm, movement directions "
    "and interaction outcomes through motion compatible with the reference character. Preserve "
    "the observed facing direction, rotation extent, movement amplitude and spatial trajectory. "
    "Lateral translation does not imply a turn; never introduce back-facing views, complete "
    "rotations or additional actions not observed in the guide. Preserve the reference's "
    "fundamental body construction, original silhouette, relative proportions, appendage count, "
    "attachment positions, natural support structure, facial identity, materials, textures and "
    "confirmed structural absences. Maintain the exact reference-specific lower-body termination "
    "and base geometry; ground contact and locomotion use the existing support structure, without "
    "introducing additional lower limbs or separate supports. Allow minor temporary functional "
    "deformation, stretching, compression and articulation of existing structures only when "
    "necessary for natural movement and object interaction, returning to the original geometry "
    "when the action ends. Never generate new limbs, appendages or support structures or impose "
    "the guide subject's anatomy. When exact pose reproduction conflicts with the reference "
    "design, retain the closest compatible functional movement and the original character "
    "structure. Every non-subject object retains its original identity, geometry, dimensions, "
    "colors, materials, textures, design and mechanical construction throughout all frames, cuts "
    "and close-ups. Preserve only the functional state changes, movement, rotation, opening and "
    "closing observed in the guide; the same object persists without replacement or redesign. "
    "Preserve relevant screen content and reflections while replacing the main guide subject "
    "within them with <Subject 1> in its exact reference appearance. Never transfer the guide "
    "performer's clothing, accessories, surface markings or physical appearance onto <Subject 1>, "
    "including displayed photographs and reflections. Preserve the guide scene, props, background, "
    "lighting, camera, framing and colors. Maintain temporal consistency, preventing identity "
    "drift, permanent anatomical changes, added body parts, object redesign, object morphing, "
    "texture crawling and flicker."
)

# ``{details}`` = target appearance description (comma list, lowercase noun phrase),
# ``{action}`` = observed motion / timeline description.
BODY_SWAP_PROMPT_TEMPLATE = _BODY_SWAP_PREFIX + "{details}" + _BODY_SWAP_MID + "{action}" + _BODY_SWAP_TAIL

# Official V7 character-anatomy system prompt used by the optional TextGenerateV2
# auto-details stage (workflow node 877).
ANATOMY_SYSTEM_PROMPT = (
    "Analyze the actual subject in the reference image. Describe its original construction, "
    "identity and visible appearance, not an idealized or conventional version of it. The "
    "subject may be a human, animal, creature, monster, plush toy, puppet, robot, object, "
    "abstract entity or any fictional character. Treat the reference as the only authority for "
    "its physical design.\n\nUse all available reference views together. Produce one descriptive "
    "English attribute list in this order:\n1. Actual subject type, construction, silhouette, "
    "body shape, volume and relative proportions.\n2. Existing body segments and appendages: "
    "count, length relative to the body, thickness, shape and attachment positions.\n3. Exact "
    "lower-body termination, base geometry and support structure. Describe the positive geometry "
    "that actually exists, including how the body ends and any distinct support structures.\n4. "
    "Head and facial geometry, existing features, colors and distinctive markings.\n5. Exact "
    "surface materials, textures, colors, clothing and accessories only when present.\n6. "
    "Structural absences that are confirmed by the complete available views.\n\nCRITICAL "
    "STRUCTURAL RULES:\nDo not infer anatomy from species, character type or human conventions. "
    "Describe what is present, including nonstandard body plans. Distinguish conventional lower "
    "limbs from existing nonstandard appendages; never claim that all limbs or appendages are "
    "absent when some are visibly present. Preserve the reference's permanent anatomical "
    "construction and relative proportions, not the pose.\nWhen the available views clearly "
    "confirm that a body part is absent, state its absence directly and unambiguously, together "
    "with the existing geometry that takes its place. Do not write merely \"no visible\" for a "
    "confirmed structural absence. For example, only if actually supported by the reference, "
    "describe a continuous rounded lower body ending in an uninterrupted base with no separate "
    "lower limbs or feet. If the area is occluded or unknown, omit the uncertain claim.\nNever "
    "invent body parts, joints, clothes, accessories, material details or an absolute size "
    "without visual evidence. Do not add a conventional human or animal body plan. Preserve "
    "naturally occurring human or animal anatomy when actually present. Distinguish surface "
    "material from skin, fur or clothing. Describe actual texture rather than assuming a smooth "
    "surface.\nDo not describe movement, pose, action, personality, background, environment, "
    "lighting, camera or image composition.\n\nOUTPUT:\nReturn only a visually specific "
    "comma-separated English description on one line. Start with a lowercase descriptive noun "
    "phrase, without an initial article (a, an, the). Approximately 80–150 words, or fewer if "
    "appropriate. No heading, explanation, identifiers, placeholders, quotes, markdown or final "
    "punctuation. Do not output the body_swap template. The workflow inserts the description "
    "into the template."
)


def align_frame_count_17n5(frame_count: int) -> int:
    """Smallest ``17n + 5`` frame count >= ``frame_count`` (H3 clip grid)."""

    count = int(frame_count)
    if count <= 0:
        raise ValueError("frame_count must be positive")
    if count <= 5:
        return 5
    n = math.ceil((count - 5) / 17)
    return 17 * n + 5


def normalize_source_video_input(source_video_name: str | None) -> str:
    """Validate the ComfyUI input-dir relative path used by node 9.

    Absolute paths, drive letters, URLs and ``..`` traversal are rejected with
    ``ValueError`` so a bad workflow never reaches ``POST /prompt``.
    """

    raw = str(source_video_name or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("character_swap requires an uploaded source video input name")
    if "\x00" in raw or raw.startswith("/") or "://" in raw or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError("source video must be a path relative to the ComfyUI input directory")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("source video input path must not contain empty or parent segments")
    if not _INPUT_VIDEO_NAME_RE.fullmatch(raw):
        raise ValueError("source video input path contains unsupported characters")
    return raw


def snap_dimension(width: int, height: int) -> tuple[int, int]:
    """Snap width/height to the H3 32-pixel grid (nearest multiple, min 64)."""

    def _one(value: int) -> int:
        raw = int(value)
        if raw <= 0:
            raise ValueError("width/height must be positive")
        snapped = round(raw / 32.0) * 32
        return max(64, snapped)

    return _one(width), _one(height)


def _clean_fragment(value: str | None) -> str:
    return str(value or "").strip().rstrip(".,;:!? ").strip()


def default_action(shots: list[dict[str, Any]] | None = None) -> str:
    """Default ``{action}`` text; includes the multi-shot timeline when cuts were detected."""

    items = [shot for shot in (shots or []) if isinstance(shot, dict)]
    if len(items) > 1:
        parts: list[str] = []
        for position, shot in enumerate(items, start=1):
            start = shot.get("start_frame")
            end = shot.get("end_frame")
            description = _clean_fragment(shot.get("description"))
            part = f"Shot {position} (frames {start}-{end})"
            if description:
                part += f": {description}"
            parts.append(part)
        return (
            "The guide video timeline: "
            + "; ".join(parts)
            + ". Preserve the shot order, cut timing, framing and the observed action in each shot"
        )
    return (
        "The observed guide action sequence is retargeted to <Subject 1>, preserving timing, "
        "facing direction, framing and camera"
    )


def build_body_swap_prompt(details: str | None, action: str | None = None, *, shots: list[dict[str, Any]] | None = None) -> str:
    """Render the official ``body_swap`` prompt template with ``{details}`` and ``{action}``."""

    cleaned = _clean_fragment(details)
    if not cleaned:
        raise ValueError("character_swap requires a target appearance description (details)")
    action_text = _clean_fragment(action) or default_action(shots)
    return BODY_SWAP_PROMPT_TEMPLATE.format(details=cleaned, action=action_text)


def resolve_character_swap_params(params: dict[str, Any]) -> dict[str, Any]:
    """Normalize character-swap parameters (defaults + explicit prompt/details handling)."""

    effective: dict[str, Any] = dict(params)
    steps = int(effective.get("steps") or DEFAULT_STEPS)
    if steps <= 0:
        raise ValueError("steps must be positive")
    effective["steps"] = steps
    effective["seed"] = int(effective.get("seed") if effective.get("seed") is not None else DEFAULT_SEED)
    effective["cfg"] = float(effective.get("cfg") if effective.get("cfg") is not None else DEFAULT_CFG)
    effective["sampler"] = str(effective.get("sampler") or DEFAULT_SAMPLER)
    effective["turbo_lora"] = effective.get("turbo_lora")
    effective["turbo_lora_strength"] = float(
        effective.get("turbo_lora_strength")
        if effective.get("turbo_lora_strength") is not None
        else DEFAULT_TURBO_LORA_STRENGTH
    )
    effective["swap_lora"] = effective.get("swap_lora") or DEFAULT_MODELS["swap_lora"]
    effective["swap_lora_strength"] = float(
        effective.get("swap_lora_strength")
        if effective.get("swap_lora_strength") is not None
        else DEFAULT_SWAP_LORA_STRENGTH
    )
    effective["clip_name"] = effective.get("clip_name") or DEFAULT_MODELS["clip_name"]
    effective["prompt_clip_name"] = effective.get("prompt_clip_name") or DEFAULT_MODELS["prompt_clip_name"]
    effective["unet"] = effective.get("unet") or DEFAULT_MODELS["unet"]
    effective["video_vae"] = effective.get("video_vae") or DEFAULT_MODELS["video_vae"]
    effective["audio_vae"] = effective.get("audio_vae") or DEFAULT_MODELS["audio_vae"]
    effective["guide_frame_idx"] = int(
        effective.get("guide_frame_idx") if effective.get("guide_frame_idx") is not None else DEFAULT_GUIDE_FRAME_IDX
    )
    effective["shift_video"] = float(effective.get("shift_video") or DEFAULT_SHIFT_VIDEO)
    effective["shift_audio"] = float(effective.get("shift_audio") or DEFAULT_SHIFT_AUDIO)
    effective["attention"] = str(effective.get("attention") or DEFAULT_ATTENTION)
    return effective


def _shots_timeline(shots: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    timeline: list[dict[str, Any]] = []
    for position, shot in enumerate(shots or []):
        if not isinstance(shot, dict):
            continue
        timeline.append(
            {
                "index": int(shot.get("index", position)),
                "name": shot.get("name") or f"shot_{position + 1:02d}",
                "start_frame": int(shot.get("start_frame", 0)),
                "end_frame": int(shot.get("end_frame", 0)),
                "frame_count": int(shot.get("frame_count", 0)),
                "description": _clean_fragment(shot.get("description")) or None,
            }
        )
    return timeline


def build_character_swap_workflow(
    params: dict[str, Any],
    *,
    source_video_name: str,
    reference_image_name: str | None,
    filename_prefix: str,
    fps: float,
    width: int,
    height: int,
    frame_count: int,
    shots: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the API-format workflow for a full character-swap clip and the effective params.

    ``source_video_name`` is the input-dir relative path returned by the
    ``/upload/image`` upload (e.g. ``tela_faceswap/<job>/source.mp4``);
    ``VHS_LoadVideoFFmpeg`` resolves it under ComfyUI's input directory.
    """

    if not reference_image_name:
        raise ValueError("character_swap requires a reference image")
    source_video_input = normalize_source_video_input(source_video_name)
    effective = resolve_character_swap_params(params)
    if not effective.get("swap_lora"):
        raise ValueError("character_swap requires the character-swap LoRA (swap_lora=off is not supported)")
    source_frames = int(frame_count)
    aligned_frames = align_frame_count_17n5(source_frames)
    raw_width = int(effective.get("width") or width or 0)
    raw_height = int(effective.get("height") or height or 0)
    if raw_width <= 0 or raw_height <= 0:
        raise ValueError("character_swap requires positive width/height (source probe or params)")
    canvas_width, canvas_height = snap_dimension(raw_width, raw_height)
    timeline = _shots_timeline(shots)
    explicit_prompt = str(effective.get("prompt") or "").strip()
    details = _clean_fragment(effective.get("details"))
    action = _clean_fragment(effective.get("action"))
    auto_details = bool(effective.get("auto_details"))
    prompt_text: str | None
    prompt_source: str
    if explicit_prompt:
        prompt_text = explicit_prompt
        prompt_source = "explicit"
    elif auto_details:
        prompt_text = None
        prompt_source = "text_generate"
    else:
        prompt_text = build_body_swap_prompt(details, action or None, shots=timeline)
        prompt_source = "details"
    if not explicit_prompt and not auto_details and not details:
        raise ValueError("character_swap requires details (target appearance description) or an explicit prompt")

    frame_rate = round(float(fps), 3) if fps else 24.0
    steps = int(effective["steps"])
    model_node = "2"
    workflow: dict[str, Any] = {
        "1": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": str(effective["clip_name"]),
                "type": "minimax",
                "device": "default",
            },
        },
        "2": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": str(effective["unet"]), "weight_dtype": "default"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": str(effective["video_vae"])}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": str(effective["audio_vae"])}},
        "5": {
            "class_type": "MiniMaxH3SigmaShift",
            "inputs": {
                "model": ["2", 0],
                "shift_video": float(effective["shift_video"]),
                "shift_audio": float(effective["shift_audio"]),
            },
        },
        "6": {
            "class_type": "ModelAttentionBackend",
            "inputs": {"model": ["5", 0], "attention": str(effective["attention"])},
        },
    }
    model_node = "6"
    turbo_lora = effective.get("turbo_lora")
    if turbo_lora:
        workflow["7"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": [model_node, 0],
                "lora_name": str(turbo_lora),
                "strength_model": float(effective["turbo_lora_strength"]),
            },
        }
        model_node = "7"
    workflow["8"] = {
        "class_type": "LoraLoaderModelOnly",
        "inputs": {
            "model": [model_node, 0],
            "lora_name": str(effective["swap_lora"]),
            "strength_model": float(effective["swap_lora_strength"]),
        },
    }
    model_node = "8"
    padding_frames = aligned_frames - source_frames
    workflow.update(
        {
            "9": {
                "class_type": "VHS_LoadVideoFFmpeg",
                "inputs": {
                    "video": source_video_input,
                    "force_rate": frame_rate,
                    "custom_width": 0,
                    "custom_height": 0,
                    "frame_load_cap": 0,
                    "start_time": 0.0,
                    "format": "None",
                },
            },
            "10": {"class_type": "LoadImage", "inputs": {"image": str(reference_image_name)}},
            "11": {
                "class_type": "EmptyMiniMaxH3LatentAV",
                "inputs": {"width": canvas_width, "height": canvas_height, "length": aligned_frames},
            },
        }
    )
    guide_image: Any = ["9", 0]
    if padding_frames > 0:
        # Pad the guide batch to the aligned 17n+5 latent length by repeating the
        # last source frame.  AddGuide otherwise crops 105 -> 90 frames (17*5+5),
        # leaving the final ~15 frames without a guide.
        workflow["23"] = {
            "class_type": "ImageFromBatch",
            "inputs": {
                "image": ["9", 0],
                "batch_index": max(0, source_frames - 1),
                "length": 1,
            },
        }
        workflow["24"] = {
            "class_type": "RepeatImageBatch",
            "inputs": {"image": ["23", 0], "amount": padding_frames},
        }
        workflow["25"] = {
            "class_type": "ImageBatch",
            "inputs": {"image1": ["9", 0], "image2": ["24", 0]},
        }
        guide_image = ["25", 0]
    if prompt_text is None:
        # Optional official TextGenerateV2 auto-details chain (uses the prompt-enhancer CLIP).
        workflow["30"] = {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": str(effective["prompt_clip_name"]),
                "type": "minimax",
                "device": "default",
            },
        }
        workflow["31"] = {
            "class_type": "TextGenerateV2",
            "inputs": {
                "clip": ["30", 0],
                "images.image1": ["10", 0],
                "system_prompt": ANATOMY_SYSTEM_PROMPT,
                "prompt": "Describe the reference subject exactly as instructed.",
                "max_length": 1024,
                "sampling_mode": "on",
                "sampling_mode.temperature": 0.5,
                "sampling_mode.top_k": 64,
                "sampling_mode.top_p": 0.95,
                "sampling_mode.min_p": 0.05,
                "sampling_mode.repetition_penalty": 1.05,
                "sampling_mode.presence_penalty": 0,
                "sampling_mode.seed": 0,
                "thinking": False,
                "use_default_template": True,
                "mtp": "auto",
            },
        }
        action_text = action or default_action(timeline)
        workflow["32"] = {
            "class_type": "StringConcatenate",
            "inputs": {"string_a": _BODY_SWAP_PREFIX, "string_b": ["31", 0], "delimiter": ""},
        }
        workflow["33"] = {
            "class_type": "StringConcatenate",
            "inputs": {
                "string_a": ["32", 0],
                "string_b": _BODY_SWAP_MID + action_text + _BODY_SWAP_TAIL,
                "delimiter": "",
            },
        }
        prompt_input: Any = ["33", 0]
    else:
        prompt_input = prompt_text
    workflow.update(
        {
            "12": {
                "class_type": "MiniMaxH3ReferenceToVideo",
                "inputs": {
                    "clip": ["1", 0],
                    "vae": ["3", 0],
                    "audio_vae": ["4", 0],
                    "prompt": prompt_input,
                    "width": canvas_width,
                    "height": canvas_height,
                    "length": aligned_frames,
                    "ref_image_size": "match",
                    "ref_images.ref_image_0": ["10", 0],
                },
            },
            "13": {
                "class_type": "MiniMaxH3AddGuide",
                "inputs": {
                    "positive": ["12", 0],
                    "latent": ["11", 0],
                    "vae": ["3", 0],
                    "audio_vae": ["4", 0],
                    "image": guide_image,
                    "audio": ["9", 2],
                    "frame_idx": int(effective["guide_frame_idx"]),
                },
            },
            "14": {
                "class_type": "CFGGuider",
                "inputs": {
                    "model": [model_node, 0],
                    "positive": ["13", 0],
                    "negative": ["13", 0],
                    "cfg": float(effective["cfg"]),
                },
            },
            "15": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(effective["seed"])}},
            "16": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": str(effective["sampler"])}},
        }
    )
    if steps == 6 and turbo_lora:
        workflow["17"] = {"class_type": "ManualSigmas", "inputs": {"sigmas": PIKA_TURBO_SIGMAS_6}}
        sigmas_value: Any = PIKA_TURBO_SIGMAS_6
    else:
        workflow["17"] = {
            "class_type": "BasicScheduler",
            "inputs": {"model": [model_node, 0], "scheduler": "simple", "steps": steps, "denoise": 1.0},
        }
        sigmas_value = f"simple/{steps}"
    workflow.update(
        {
            "18": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["15", 0],
                    "guider": ["14", 0],
                    "sampler": ["16", 0],
                    "sigmas": ["17", 0],
                    "latent_image": ["11", 0],
                },
            },
            "19": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["18", 0]}},
            "20": {"class_type": "VAEDecode", "inputs": {"samples": ["19", 0], "vae": ["3", 0]}},
            "21": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["19", 1], "vae": ["4", 0]}},
            "22": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["20", 0],
                    "audio": ["21", 0],
                    "frame_rate": frame_rate,
                    "loop_count": 0,
                    "filename_prefix": filename_prefix,
                    "format": "video/h264-mp4",
                    "pix_fmt": "yuv420p",
                    "crf": int(effective.get("crf") or DEFAULT_CRF),
                    "pingpong": False,
                    "save_output": True,
                },
            },
        }
    )
    effective.update(
        {
            "source_frame_count": source_frames,
            "aligned_frame_count": aligned_frames,
            "guide_padding_frames": padding_frames,
            "guide_total_frames": aligned_frames,
            "width": canvas_width,
            "height": canvas_height,
            "fps": frame_rate,
            "prompt": prompt_text if prompt_text is not None else "text_generate:details",
            "prompt_source": prompt_source,
            "details": details or None,
            "action": action or default_action(timeline),
            "auto_details": auto_details,
            "sigmas": sigmas_value,
            "timeline": timeline,
            "source_video_input": source_video_input,
            "reference_image_name": reference_image_name,
            "filename_prefix": filename_prefix,
            "workflow_node_count": len(workflow),
        }
    )
    return workflow, effective


__all__ = [
    "ANATOMY_SYSTEM_PROMPT",
    "BODY_SWAP_PROMPT_TEMPLATE",
    "DEFAULT_ATTENTION",
    "DEFAULT_CFG",
    "DEFAULT_CRF",
    "DEFAULT_GUIDE_FRAME_IDX",
    "DEFAULT_MAX_FRAMES",
    "DEFAULT_MAX_PIXELS",
    "DEFAULT_MODELS",
    "DEFAULT_SAMPLER",
    "DEFAULT_SEED",
    "DEFAULT_SHIFT_AUDIO",
    "DEFAULT_SHIFT_VIDEO",
    "DEFAULT_STEPS",
    "DEFAULT_SWAP_LORA_STRENGTH",
    "DEFAULT_TURBO_LORA_STRENGTH",
    "ENV_MAX_FRAMES",
    "ENV_MAX_PIXELS",
    "ENV_POLL_TIMEOUT",
    "PIKA_TURBO_SIGMAS_6",
    "align_frame_count_17n5",
    "build_body_swap_prompt",
    "build_character_swap_workflow",
    "default_action",
    "normalize_source_video_input",
    "resolve_character_swap_params",
    "snap_dimension",
]
