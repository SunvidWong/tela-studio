"""Lip-sync availability metadata, missing components and install guidance.

``POST /api/v1/audio/lipsync`` keeps a structured 501 ``lipsync_planned`` by
default (mode ``unavailable``).  When an operator configures
``TELA_LIPSYNC_ADAPTER_MODE=command`` (or ``mock`` for tests) the route hands
off to ``routes_lipsync.py`` and returns a 202 async job instead.  The error
response stays generic (no host paths or scan artefacts); the concrete host
audit and commands live in ``docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md``.
"""

from __future__ import annotations

LIPSYNC_DOCS = "docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md"
SUPPORTED_BACKEND_KINDS = ("wav2lip", "latentsync", "musetalk", "infinitetalk")

MISSING_COMPONENTS = (
    {
        "component": "model_weights",
        "detail": (
            "No lip-sync model weights are installed or configured "
            "(Wav2Lip, LatentSync, MuseTalk, InfiniteTalk or SyncNet)."
        ),
    },
    {
        "component": "comfyui_custom_node",
        "detail": (
            "No lip-sync ComfyUI custom node or standalone lip-sync service is "
            "available/configured."
        ),
    },
    {
        "component": "tela_adapter",
        "detail": (
            "No Tela lip-sync command/http adapter or job runner is wired yet; "
            "POST /audio/lipsync cannot dispatch a video+audio pair to a backend."
        ),
    },
)

INSTALL_OPTIONS = (
    {
        "backend": "wav2lip",
        "summary": "Smallest/fastest 2D lip sync (mouth-region GAN); works on 512x512 video.",
        "vram_gb": 2,
        "license": "Wav2Lip research/non-commercial license — confirm before production use",
        "steps": (
            "Download wav2lip_gan.pth (~436 MB) and the s3fd face detector (~86 MB); place "
            "them under <ComfyUI models>/lipsync/wav2lip/; install a ComfyUI Wav2Lip node "
            "(or a standalone CLI script) and expose it through a future Tela lipsync "
            "command adapter; verify with a short face clip + WAV.",
        ),
    },
    {
        "backend": "latentsync",
        "summary": "Quality-focused diffusion lip sync (512x512, ~1.6B UNet + whisper audio encoder).",
        "vram_gb": 8,
        "license": "LatentSync code/weights license (research; check commercial terms)",
        "steps": (
            "Install the LatentSync ComfyUI node or upstream repo, download "
            "latentsync_unet.pt + stable_syncnet.pt (~5 GB total) into "
            "<ComfyUI models>/lipsync/latentsync/; run one short clip+WAV smoke "
            "before wiring the adapter.",
        ),
    },
    {
        "backend": "musetalk",
        "summary": "Real-time-oriented talking-head lip sync with VAE/UNet + whisper/tiny model.",
        "vram_gb": 8,
        "license": "MuseTalk license (MIT code; check model weights terms)",
        "steps": (
            "Install MuseTalk (weights ~4-6 GB incl. dwpose/face-parse/whisper) under "
            "<ComfyUI models>/lipsync/musetalk/ or a dedicated venv; validate a short "
            "12.25s clip before writing the adapter.",
        ),
    },
    {
        "backend": "infinitetalk",
        "summary": "Wan2.1-based audio-driven talking video (ComfyUI workflow template already present).",
        "vram_gb": 16,
        "license": "Wan2.1 / InfiniteTalk model licenses (check commercial terms)",
        "steps": (
            "Download Wan2.1-I2V-14B + InfiniteTalk checkpoints into the ComfyUI "
            "diffusion_models/text_encoders/vae/clip_vision model folders; open the "
            "bundled video_wan2_1_infinitetalk.json template in ComfyUI, run one short "
            "clip+WAV smoke, then wire the Tela adapter.",
        ),
    },
)

_DETAIL = (
    "lip sync (TBDub, P1) is not implemented: no Wav2Lip, LatentSync, MuseTalk or "
    "InfiniteTalk model/ComfyUI node is installed or configured and no Tela "
    "lip-sync adapter is configured, so no video+audio inference can run. "
    "Missing components and per-backend install steps are listed in "
    "details.missing_components / details.install_options and "
    f"{LIPSYNC_DOCS}. The endpoint contract stays reserved for P1."
)


def lipsync_status() -> dict:
    return {
        "status": "unavailable",
        "planned": True,
        "milestone": "P1",
        "backend_configured": False,
        "supported_backend_kinds": list(SUPPORTED_BACKEND_KINDS),
        "missing_components": [dict(item) for item in MISSING_COMPONENTS],
        "install_options": [dict(item) for item in INSTALL_OPTIONS],
        "docs": LIPSYNC_DOCS,
    }


def lipsync_error_details() -> dict:
    status = lipsync_status()
    availability = status.pop("status")
    return {
        "planned": True,
        "milestone": "P1",
        "route": "POST /api/v1/audio/lipsync",
        "reason": "lipsync_backend_unavailable",
        "availability": availability,
        "detail": _DETAIL,
        **status,
    }


__all__ = [
    "INSTALL_OPTIONS",
    "LIPSYNC_DOCS",
    "MISSING_COMPONENTS",
    "SUPPORTED_BACKEND_KINDS",
    "lipsync_error_details",
    "lipsync_status",
]
