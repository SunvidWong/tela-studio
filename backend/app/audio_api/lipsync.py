"""Lip-sync availability metadata, missing components and install guidance.

``POST /api/v1/audio/lipsync`` stays a structured 501 ``lipsync_planned`` on
this branch: the gpu-host audit (2026-12-22) found no lip-sync model weights
and no lip-sync ComfyUI custom node installed, so the endpoint cannot honestly
run.  The route returns the same structured status documented below instead
of a bare error, and ``docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md``
records the investigation and the installation options.
"""

from __future__ import annotations

LIPSYNC_DOCS = "docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md"
SUPPORTED_BACKEND_KINDS = ("wav2lip", "latentsync", "musetalk", "infinitetalk")

MISSING_COMPONENTS = (
    {
        "component": "model_weights",
        "detail": (
            "No Wav2Lip / LatentSync / MuseTalk / SyncNet / InfiniteTalk weights under "
            "<comfyui-root>\\ComfyUI-Shared\\models (nor D:\\Models, D:\\AI-Models, "
            "A:\\models). The only lip-sync related files are old output videos "
            "(<comfyui-root>\\ComfyUI-Shared\\output\\chuan_yue\\v3test\\*lipsync*.mp4) "
            "with no matching model weights or workflow."
        ),
    },
    {
        "component": "comfyui_custom_node",
        "detail": (
            "No lip-sync custom node in "
            "<comfyui-root>\\ComfyUI-Installs\\ComfyUI\\ComfyUI\\custom_nodes "
            "(110+ nodes, none matching wav2lip/latentsync/musetalk/lipsync/talking-head). "
            "Only a bundled workflow template video_wan2_1_infinitetalk.json exists in "
            "comfyui_workflow_templates_json; the Wan2.1/InfiniteTalk weights are not installed."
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
            "them in <comfyui-root>\\ComfyUI-Shared\\models\\lipsync\\wav2lip\\; install "
            "a ComfyUI Wav2Lip node (or a standalone CLI script) and expose it through a "
            "future Tela lipsync command adapter; verify with a short face clip + WAV.",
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
            "<comfyui-root>\\ComfyUI-Shared\\models\\lipsync\\latentsync\\; run one short "
            "clip+WAV smoke on gpu-host (RTX 6000D) before wiring the adapter.",
        ),
    },
    {
        "backend": "musetalk",
        "summary": "Real-time-oriented talking-head lip sync with VAE/UNet + whisper/tiny model.",
        "vram_gb": 8,
        "license": "MuseTalk license (MIT code; check model weights terms)",
        "steps": (
            "Install MuseTalk (weights ~4-6 GB incl. dwpose/face-parse/whisper) under "
            "<comfyui-root>\\ComfyUI-Shared\\models\\lipsync\\musetalk\\ or a dedicated "
            "venv; validate a short 12.25s Ollie-style clip before writing the adapter.",
        ),
    },
    {
        "backend": "infinitetalk",
        "summary": "Wan2.1-based audio-driven talking video (ComfyUI workflow template already present).",
        "vram_gb": 16,
        "license": "Wan2.1 / InfiniteTalk model licenses (check commercial terms)",
        "steps": (
            "Download Wan2.1-I2V-14B + InfiniteTalk checkpoints into "
            "<comfyui-root>\\ComfyUI-Shared\\models\\{diffusion_models,text_encoders,vae,clip_vision}\\; "
            "open the bundled video_wan2_1_infinitetalk.json template in ComfyUI, run one "
            "short clip+WAV smoke on gpu-host, then wire the Tela adapter.",
        ),
    },
)

_DETAIL = (
    "lip sync (TBDub, P1) is not implemented on this host: no Wav2Lip, LatentSync, "
    "MuseTalk or InfiniteTalk weights/ComfyUI node were found on gpu-host and no "
    "Tela lip-sync adapter is configured, so no video+audio inference can run. "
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
