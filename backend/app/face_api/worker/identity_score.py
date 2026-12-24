#!/usr/bin/env python
"""Optional CLIP-vision identity scoring helper for video face swap QA.

Run with the ComfyUI helper Python (cv2 + torch + ComfyUI's ``clip_vision``
loader).  Prints one JSON object to stdout:

  python identity_score.py --reference ref.png --output result.mp4 \
      --picks 0,52,104 --detector face_yolov8m.pt \
      --model-path .../models/clip_vision/dino_v3_vit_h.safetensors \
      --comfyui-root .../ComfyUI --device cpu

When the model weights, ComfyUI modules, torch or cv2 are missing the script
prints ``{"available": false, "reason": "..."}`` and exits 0 so the pipeline
records a clear skip instead of failing the job.  Similarity is the cosine
distance between L2-normalised CLIP-vision image embeddings of the reference
face image and the largest face crop in sampled output frames (full frames are
used when no detector is configured).  The score is not a calibrated identity
probability.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_MODEL_FILENAME = "dino_v3_vit_h.safetensors"
_ENV_MODEL_PATH = "TELA_FACE_SWAP_CLIP_VISION_PATH"
_ENV_COMFYUI_ROOT = "TELA_FACE_SWAP_COMFYUI_ROOT"


def cosine_similarity(left: list[float], right: list[float]) -> float | None:
    """Cosine similarity between two same-length vectors (None on bad input)."""

    if not left or len(left) != len(right):
        return None
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm_left = sum(a * a for a in left) ** 0.5
    norm_right = sum(b * b for b in right) ** 0.5
    if norm_left == 0.0 or norm_right == 0.0:
        return None
    return dot / (norm_left * norm_right)


def _has_comfy(root: Path) -> bool:
    return (root / "comfy" / "clip_vision.py").is_file()


def _guess_comfyui_root() -> Path | None:
    candidates: list[Path] = []
    for name in (_ENV_COMFYUI_ROOT, "TELA_COMFYUI_ROOT"):
        raw = (os.getenv(name) or "").strip()
        if raw:
            candidates.append(Path(raw))
    # The helper Python usually lives at <comfyui-root>/.venv/{bin,Scripts}/python.
    for parent in Path(sys.executable).resolve().parents:
        candidates.append(parent)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if _has_comfy(resolved):
            return resolved
    return None


def resolve_model(args: argparse.Namespace) -> tuple[Path | None, Path | None, str | None]:
    """Resolve the CLIP-vision weights file and the ComfyUI root."""

    explicit = (args.model_path or os.getenv(_ENV_MODEL_PATH) or "").strip()
    root_text = (args.comfyui_root or os.getenv(_ENV_COMFYUI_ROOT) or "").strip()
    root: Path | None = Path(root_text) if root_text else _guess_comfyui_root()
    if not explicit:
        explicit = ""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if root is not None:
        candidates.append(root / "models" / "clip_vision" / DEFAULT_MODEL_FILENAME)
    if not candidates:
        return (
            None,
            None,
            "clip_vision model weights not found: set TELA_FACE_SWAP_CLIP_VISION_PATH "
            f"({DEFAULT_MODEL_FILENAME}) and/or TELA_FACE_SWAP_COMFYUI_ROOT",
        )
    tried: list[str] = []
    for candidate in candidates:
        tried.append(str(candidate))
        if not candidate.is_file():
            continue
        if root is None or not _has_comfy(root):
            parts = candidate.resolve().parents
            if len(parts) >= 3 and _has_comfy(parts[2]):
                root = parts[2]
        return candidate, root, None
    return None, root, "clip_vision model weights not found (tried: " + ", ".join(tried) + ")"


def _load_clip_vision(
    model_path: Path, comfyui_root: Path | None, device: str
) -> tuple[Any | None, Any | None, str | None]:
    try:
        import torch
    except Exception as exc:
        return None, None, f"torch unavailable for clip_vision identity scoring: {exc}"
    if comfyui_root is not None and str(comfyui_root) not in sys.path:
        sys.path.insert(0, str(comfyui_root))
    try:
        import comfy.clip_vision as comfy_clip_vision
        import comfy.model_management as model_management
    except Exception as exc:
        return None, None, (
            "ComfyUI clip_vision module unavailable "
            f"(set TELA_FACE_SWAP_COMFYUI_ROOT to the ComfyUI checkout): {exc}"
        )
    if device == "cpu":
        try:
            model_management.text_encoder_device = lambda: torch.device("cpu")
            model_management.text_encoder_offload_device = lambda: torch.device("cpu")
            model_management.intermediate_device = lambda: torch.device("cpu")
        except Exception:  # pragma: no cover - host dependent
            pass
    try:
        model = comfy_clip_vision.load(str(model_path))
    except Exception as exc:
        return None, None, f"clip_vision model load failed: {exc}"
    if model is None:
        return None, None, f"clip_vision model file is unsupported by ComfyUI: {model_path.name}"
    return model, torch, None


def _embedding(model: Any, torch: Any, image_bgr: Any) -> list[float] | None:
    import cv2

    rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB).astype("float32") / 255.0
    tensor = torch.from_numpy(rgb)[None, ...]
    with torch.inference_mode():
        outputs = model.encode_image(tensor)
    vectors: list[Any] = []
    for key in ("image_embeds", "last_hidden_state"):
        try:
            value = outputs[key]
        except Exception:
            continue
        if value is None:
            continue
        if key == "last_hidden_state" and getattr(value, "ndim", 0) >= 2:
            value = value.mean(dim=1)
        vectors.append(value)
    if not vectors:
        return None
    vector = vectors[0]
    if hasattr(vector, "detach"):
        vector = vector.detach().float().cpu().reshape(-1)
        values = [float(item) for item in vector.tolist()]
    else:
        values = [float(item) for item in list(vector)]
    norm = sum(item * item for item in values) ** 0.5
    if norm == 0.0:
        return None
    return [item / norm for item in values]


def _load_detector(detector_path: str, confidence: float) -> tuple[Any | None, str | None]:
    if not detector_path:
        return None, "no detector configured; using full frames for identity scoring"
    if not os.path.isfile(detector_path):
        return None, f"detector file missing: {detector_path}; using full frames"
    try:
        from ultralytics import YOLO

        return YOLO(detector_path), None
    except Exception as exc:
        return None, f"ultralytics unavailable: {exc}; using full frames"


def _crop_largest_face(
    frame_bgr: Any, detector: Any, confidence: float
) -> tuple[Any | None, list[float] | None]:
    import cv2

    if detector is None:
        return frame_bgr, None
    try:
        result = detector.predict(
            cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB),
            device="cpu",
            conf=confidence,
            verbose=False,
            imgsz=960,
        )[0]
    except Exception:
        return None, None
    boxes = result.boxes.xyxy.cpu().numpy() if result.boxes is not None else []
    if len(boxes) == 0:
        return None, None
    box = max(boxes, key=lambda item: (item[2] - item[0]) * (item[3] - item[1]))
    height, width = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [float(item) for item in box]
    face_width = max(1.0, x2 - x1)
    face_height = max(1.0, y2 - y1)
    pad_x = face_width * 0.15
    pad_y = face_height * 0.15
    x1 = max(0, int(x1 - pad_x))
    y1 = max(0, int(y1 - pad_y))
    x2 = min(width, int(x2 + pad_x))
    y2 = min(height, int(y2 + pad_y))
    if x2 <= x1 or y2 <= y1:
        return None, None
    return frame_bgr[y1:y2, x1:x2], [
        round(float(x1), 1),
        round(float(y1), 1),
        round(float(x2), 1),
        round(float(y2), 1),
    ]


def _read_frames(path: str, picks: set[int]) -> tuple[dict[int, Any], float, int]:
    import cv2

    capture = cv2.VideoCapture(path)
    fps = capture.get(cv2.CAP_PROP_FPS) or 0.0
    frames: dict[int, Any] = {}
    index = 0
    total = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        total = index + 1
        if index in picks:
            frames[index] = frame
        index += 1
    capture.release()
    return frames, float(fps), total


def _skip(args: argparse.Namespace, reason: str) -> int:
    payload = {"available": False, "identity_model": args.model, "reason": reason}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--picks", default="0")
    parser.add_argument("--detector", default="")
    parser.add_argument("--confidence", type=float, default=0.35)
    parser.add_argument("--model", default="clip_vision")
    parser.add_argument("--model-path", default="")
    parser.add_argument("--comfyui-root", default="")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda", "auto"])
    args = parser.parse_args(argv)

    model_path, comfyui_root, lookup_reason = resolve_model(args)
    if model_path is None:
        return _skip(args, lookup_reason or "clip_vision model weights not found")
    try:
        import cv2
    except Exception as exc:
        return _skip(args, f"cv2/numpy unavailable for identity scoring: {exc}")

    reference_image = cv2.imread(args.reference)
    if reference_image is None:
        return _skip(args, f"reference face image could not be decoded: {Path(args.reference).name}")
    picks = sorted({int(part) for part in args.picks.split(",") if part.strip().isdigit()})
    frames, _fps, total_frames = _read_frames(args.output, set(picks))
    if not frames:
        return _skip(args, "no sampled frames decoded from output video")
    detector, detector_note = _load_detector(args.detector, args.confidence)
    model, torch, load_reason = _load_clip_vision(model_path, comfyui_root, args.device)
    if model is None or torch is None:
        return _skip(args, load_reason or "clip_vision model unavailable")

    reference_crop = "full"
    reference_crop_image = reference_image
    if detector is not None:
        cropped, _box = _crop_largest_face(reference_image, detector, args.confidence)
        if cropped is not None:
            reference_crop_image = cropped
            reference_crop = "face"
    reference_embedding = _embedding(model, torch, reference_crop_image)
    if reference_embedding is None:
        return _skip(args, "could not compute reference image embedding")

    scored_frames: list[dict[str, Any]] = []
    for frame_index in sorted(frames):
        frame = frames[frame_index]
        crop_mode = "full"
        box = None
        if detector is not None:
            cropped, box = _crop_largest_face(frame, detector, args.confidence)
            if cropped is None:
                continue
            frame_image = cropped
            crop_mode = "face"
        else:
            frame_image = frame
        embedding = _embedding(model, torch, frame_image)
        if embedding is None:
            continue
        score = cosine_similarity(reference_embedding, embedding)
        if score is None:
            continue
        scored_frames.append(
            {
                "frame": frame_index,
                "score": round(float(score), 4),
                "crop": crop_mode,
                "face_box": box,
            }
        )
    if not scored_frames:
        reason = "no face detected in sampled output frames" if detector is not None else "no comparable frames"
        return _skip(args, reason)
    mean_score = sum(item["score"] for item in scored_frames) / len(scored_frames)
    payload = {
        "available": True,
        "identity_model": args.model,
        "method": "clip_vision_cosine",
        "model": model_path.name,
        "device": args.device,
        "identity_score": round(float(mean_score), 4),
        "score": round(float(mean_score), 4),
        "samples": len(scored_frames),
        "frames": scored_frames,
        "reference_crop": reference_crop,
        "output_frames_total": total_frames,
        "detector_note": detector_note,
        "note": "cosine similarity of L2-normalised clip_vision image embeddings; not a calibrated probability",
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
