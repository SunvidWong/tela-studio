#!/usr/bin/env python
"""ArcFace identity / contrast / source-SSIM QA helper for character-swap output.

Run with a helper Python that has ``cv2`` + ``numpy`` + ``onnxruntime``::

  python qa_identity.py --reference ref.png --source source.mp4 --output result.mp4 \
      [--arcface-model /path/w600k_r50.onnx] [--yunet-model /path/face_detection_yunet_2023mar.onnx] \
      [--model-dir /path/to/models] [--source-ssim-max 0.65]

Prints one JSON object to stdout.  Model weights are not bundled with the repo:
pass them with the CLI flags or ``TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH`` /
``TELA_FACE_SWAP_IDENTITY_YUNET_PATH`` / ``TELA_FACE_SWAP_QA_MODEL_DIR``.  When the
weights (or cv2/numpy/onnxruntime) are missing the script prints
``{"available": false, "reason": "..."}`` and exits 0 so the pipeline can record a
fail-closed "identity gate unavailable" instead of crashing the job.

Checks mirror the calibrated face-swap QA gate v2 thresholds:

* ArcFace cosine vs the reference face, stratified by face size
  (large short side >= 120px: mean/median >= 0.45, >= 0.35 frame fraction >= 0.70;
  small short side < 120px: mean/median >= 0.28, >= 0.20 frame fraction >= 0.60)
* contrast: cos(out, ref) - cos(out, source) mean >= 0.15, median >= 0.10
* detection rate >= 0.95 and at least one usable face embedding
* output-vs-source aligned-face SSIM mean <= ``--source-ssim-max`` (default 0.65):
  proves the identity actually changed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_FILES = {
    "arcface": "w600k_r50.onnx",
    "yunet": "face_detection_yunet_2023mar.onnx",
}

MODEL_SPECS = {
    "arcface": {
        "name": "arcface_w600k_r50",
        "file": DEFAULT_FILES["arcface"],
        "sha256": "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
        "source": "InsightFace buffalo_l w600k_r50.onnx (public release)",
    },
    "yunet": {
        "name": "yunet_2023mar",
        "file": DEFAULT_FILES["yunet"],
        "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        "source": "OpenCV Zoo face_detection_yunet_2023mar.onnx (public release)",
    },
}

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "identity": {
        "strata": [
            {
                "name": "large_face",
                "min_short_side_px": 120,
                "cos_mean_min": 0.45,
                "cos_median_min": 0.45,
                "cos_frame_min": 0.35,
                "cos_frame_min_fraction": 0.70,
            },
            {
                "name": "small_face",
                "min_short_side_px": 0,
                "cos_mean_min": 0.28,
                "cos_median_min": 0.28,
                "cos_frame_min": 0.20,
                "cos_frame_min_fraction": 0.60,
            },
        ],
        "contrast_mean_min": 0.15,
        "contrast_median_min": 0.10,
        "source_ref_max": 0.35,
        "detection_rate_min": 0.95,
    },
    "source_face_ssim_max": 0.65,
    "detector_score_threshold": 0.70,
    "nms_threshold": 0.30,
    "detector_input_long_side": 960,
    "min_face_px": 24,
}

# ArcFace 112x112 5-point template (left eye, right eye, nose, left mouth, right mouth).
ARC_TEMPLATE = (
    (38.2946, 51.6963),
    (73.5318, 51.5014),
    (56.0252, 71.7366),
    (41.5493, 92.3655),
    (70.7299, 92.2041),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


def stats(values: list[float]) -> dict[str, Any]:
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not vals:
        return {"n": 0}
    ordered = sorted(vals)
    mean = sum(vals) / len(vals)
    variance = sum((v - mean) ** 2 for v in vals) / len(vals)
    return {
        "n": len(vals),
        "mean": round(mean, 4),
        "median": round(_percentile(ordered, 0.5), 4),
        "min": round(ordered[0], 4),
        "max": round(ordered[-1], 4),
        "p05": round(_percentile(ordered, 0.05), 4),
        "p95": round(_percentile(ordered, 0.95), 4),
        "std": round(math.sqrt(variance), 4),
    }


def cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def resolve_model_paths(args: argparse.Namespace) -> tuple[Path | None, Path | None, str | None]:
    model_dir = (
        args.model_dir
        or os.getenv("TELA_FACE_SWAP_QA_MODEL_DIR")
        or ""
    ).strip()
    arcface_text = (
        args.arcface_model
        or os.getenv("TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH")
        or (str(Path(model_dir) / DEFAULT_FILES["arcface"]) if model_dir else "")
    ).strip()
    yunet_text = (
        args.yunet_model
        or os.getenv("TELA_FACE_SWAP_IDENTITY_YUNET_PATH")
        or (str(Path(model_dir) / DEFAULT_FILES["yunet"]) if model_dir else "")
    ).strip()
    if not arcface_text or not yunet_text:
        return (
            None,
            None,
            "identity model paths not configured: set TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH and "
            "TELA_FACE_SWAP_IDENTITY_YUNET_PATH (or TELA_FACE_SWAP_QA_MODEL_DIR with "
            f"{DEFAULT_FILES['arcface']} and {DEFAULT_FILES['yunet']})",
        )
    arcface = Path(arcface_text)
    yunet = Path(yunet_text)
    for key, path in (("arcface", arcface), ("yunet", yunet)):
        if not path.is_file():
            return None, None, f"{key} model file missing: {path.name}"
    for key, path in (("arcface", arcface), ("yunet", yunet)):
        expected = MODEL_SPECS[key]["sha256"]
        try:
            actual = sha256_file(path)
        except OSError as exc:
            return None, None, f"{key} model unreadable: {exc}"
        if actual != expected:
            return None, None, f"{key} model sha256 mismatch (expected {MODEL_SPECS[key]['file']})"
    return arcface, yunet, None


def _umeyama(np, src, dst):
    num = src.shape[0]
    dim = src.shape[1]
    src_mean = src.mean(0)
    dst_mean = dst.mean(0)
    src_demean = src - src_mean
    dst_demean = dst - dst_mean
    a = dst_demean.T @ src_demean / num
    u, s, vt = np.linalg.svd(a)
    d = np.ones((dim,), dtype=np.float32)
    if np.linalg.det(u @ vt) < 0:
        d[dim - 1] = -1
    rotation = u @ np.diag(d) @ vt
    scale = (s * d).sum() / (src_demean**2).sum() * num
    transform = np.eye(3, dtype=np.float32)
    transform[:2, :2] = scale * rotation
    transform[:2, 2] = dst_mean - scale * rotation @ src_mean
    return transform


def align_face(cv2, np, image, landmarks):
    transform = _umeyama(np, landmarks.astype(np.float32), np.array(ARC_TEMPLATE, dtype=np.float32))
    aligned = cv2.warpAffine(image, transform[:2], (112, 112), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0))
    return aligned


def box_iou(a, b) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def detect_face(cv2, np, detector, image, thresholds: dict[str, Any], prev_box=None):
    """Detect the largest face (YuNet), preferring the candidate continuing ``prev_box``."""

    height, width = image.shape[:2]
    long_side = max(height, width)
    scale = 1.0
    work = image
    target = int(thresholds.get("detector_input_long_side") or 960)
    if long_side > target:
        scale = target / float(long_side)
        work = cv2.resize(
            image,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    work_h, work_w = work.shape[:2]
    detector.setInputSize((work_w, work_h))
    _, faces = detector.detect(work)
    if faces is None or len(faces) == 0:
        return None
    inv = 1.0 / scale
    min_px = float(thresholds.get("min_face_px") or 0)
    candidates = []
    for face in faces:
        box = [float(face[0]) * inv, float(face[1]) * inv, float(face[2]) * inv, float(face[3]) * inv]
        if box[2] < min_px or box[3] < min_px:
            continue
        aspect = box[3] / box[2] if box[2] > 0 else 0
        if aspect < 0.5 or aspect > 2.6:
            continue
        landmarks = (face[4:14].reshape(5, 2).astype(np.float32)) * inv
        candidates.append({"box": box, "landmarks": landmarks, "score": float(face[14])})
    if not candidates:
        return None
    candidates.sort(key=lambda item: item["box"][2] * item["box"][3], reverse=True)
    pick = candidates[0]
    if prev_box is not None and len(candidates) > 1:
        ious = [box_iou(item["box"], prev_box) for item in candidates]
        best = int(np.argmax(ious))
        if ious[best] >= 0.05:
            pick = candidates[best]
    return {
        "box": pick["box"],
        "landmarks": pick["landmarks"],
        "score": pick["score"],
        "num_faces": len(candidates),
    }


def _make_embedder(onnxruntime, np, cv2, arcface_path: Path):
    session = onnxruntime.InferenceSession(str(arcface_path), providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name

    def _embed(aligned_bgr) -> list[float]:
        tensor = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)
        tensor = (tensor - 127.5) / 128.0
        tensor = tensor.transpose(2, 0, 1)[None]
        vector = session.run(None, {input_name: tensor})[0][0].astype(np.float32)
        norm = float(np.linalg.norm(vector))
        if norm <= 0 or not math.isfinite(norm):
            raise ValueError("embedding norm invalid")
        return (vector / norm).tolist()

    return _embed


def _ssim_gray(np, cv2, left, right) -> float:
    a = left.astype(np.float32)
    b = right.astype(np.float32)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    x = np.arange(11) - 5
    kernel = np.exp(-(x**2) / (2 * 1.5 * 1.5))
    kernel /= kernel.sum()

    def _filter(values):
        return cv2.sepFilter2D(values, -1, kernel, kernel, borderType=cv2.BORDER_REFLECT)

    mu1 = _filter(a)
    mu2 = _filter(b)
    s1 = _filter(a * a) - mu1 * mu1
    s2 = _filter(b * b) - mu2 * mu2
    s12 = _filter(a * b) - mu1 * mu2
    return float(
        (
            ((2 * mu1 * mu2 + c1) * (2 * s12 + c2))
            / ((mu1 * mu1 + mu2 * mu2 + c1) * (s1 + s2 + c2))
        ).mean()
    )


def _assign_stratum(thresholds: dict[str, Any], box) -> tuple[dict[str, Any] | None, float | None]:
    short = min(float(box[2]), float(box[3])) if box else None
    strata = sorted(
        thresholds["identity"]["strata"],
        key=lambda item: float(item["min_short_side_px"]),
        reverse=True,
    )
    for stratum in strata:
        if short is not None and short >= float(stratum["min_short_side_px"]):
            return stratum, short
    return None, short


def evaluate_identity(
    frames: list[dict[str, Any]],
    thresholds: dict[str, Any],
    *,
    source_present: bool,
) -> dict[str, Any]:
    """Aggregate per-frame ArcFace / SSIM records into gate-v2 style checks."""

    identity_cfg = thresholds["identity"]
    with_face = [item for item in frames if item.get("face")]
    cos_ref = [item["cos_ref"] for item in with_face if item.get("cos_ref") is not None]
    cos_src = [item["cos_src"] for item in with_face if item.get("cos_src") is not None]
    cos_src_ref = [item["src_cos_ref"] for item in with_face if item.get("src_cos_ref") is not None]
    ssim_values = [item["source_face_ssim"] for item in with_face if item.get("source_face_ssim") is not None]
    total = len(frames)
    detect_rate = len(with_face) / total if total else 0.0
    s_ref = stats(cos_ref)
    s_src = stats(cos_src)
    s_sr = stats(cos_src_ref)
    s_ssim = stats(ssim_values)

    strata = sorted(
        identity_cfg["strata"],
        key=lambda item: float(item["min_short_side_px"]),
        reverse=True,
    )
    strata_acc: dict[str, dict[str, Any]] = {
        item["name"]: {"cfg": item, "cos": [], "short": [], "frames": []} for item in strata
    }
    frame_stratum: dict[int, str] = {}
    for item in with_face:
        if item.get("cos_ref") is None:
            continue
        stratum, short = _assign_stratum(thresholds, item["face"]["box"])
        if stratum is None:
            continue
        strata_acc[stratum["name"]]["cos"].append(item["cos_ref"])
        strata_acc[stratum["name"]]["short"].append(short)
        strata_acc[stratum["name"]]["frames"].append(item["index"])
        frame_stratum[item["index"]] = stratum["name"]

    identity_checks: dict[str, Any] = {
        "detection_rate": {
            "value": round(detect_rate, 4),
            "threshold": identity_cfg["detection_rate_min"],
            "pass": detect_rate >= float(identity_cfg["detection_rate_min"]),
        }
    }
    strata_report: dict[str, Any] = {}
    for stratum in strata:
        name = stratum["name"]
        acc = strata_acc[name]
        values = acc["cos"]
        info: dict[str, Any] = {
            "config": stratum,
            "n": len(values),
            "frames": [acc["frames"][0], acc["frames"][-1]] if values else [],
            "short_side_px": stats(acc["short"]),
            "cos_ref": stats(values),
            "checks": {},
        }
        if values:
            st = stats(values)
            frame_min = float(stratum["cos_frame_min"])
            fraction = round(sum(1 for value in values if value >= frame_min) / len(values), 4)
            checks = {
                "cos_mean": {
                    "value": st.get("mean"),
                    "threshold": stratum["cos_mean_min"],
                    "pass": st.get("mean") is not None and st["mean"] >= float(stratum["cos_mean_min"]),
                },
                "cos_median": {
                    "value": st.get("median"),
                    "threshold": stratum["cos_median_min"],
                    "pass": st.get("median") is not None and st["median"] >= float(stratum["cos_median_min"]),
                },
                "cos_frame_fraction": {
                    "value": fraction,
                    "threshold": stratum["cos_frame_min_fraction"],
                    "frame_threshold": frame_min,
                    "pass": fraction >= float(stratum["cos_frame_min_fraction"]),
                },
            }
            info["checks"] = checks
            info["frac_frames_above_frame_min"] = fraction
            info["pass"] = all(check["pass"] for check in checks.values())
            for key, check in checks.items():
                identity_checks[f"stratum.{name}.{key}"] = check
        else:
            info["pass"] = None
        strata_report[name] = info

    contrast_mean = None
    contrast_median = None
    contrast_applicable = True
    if s_ref.get("n") and s_src.get("n"):
        contrast_mean = round(s_ref["mean"] - s_src["mean"], 4)
        contrast_median = round(s_ref["median"] - s_src["median"], 4)
        if s_sr.get("mean", 0.0) >= float(identity_cfg["source_ref_max"]):
            contrast_applicable = False
    if contrast_applicable and contrast_mean is not None:
        identity_checks["contrast_mean_vs_source"] = {
            "value": contrast_mean,
            "threshold": identity_cfg["contrast_mean_min"],
            "pass": contrast_mean >= float(identity_cfg["contrast_mean_min"]),
        }
        identity_checks["contrast_median_vs_source"] = {
            "value": contrast_median,
            "threshold": identity_cfg["contrast_median_min"],
            "pass": contrast_median >= float(identity_cfg["contrast_median_min"]),
        }
    else:
        if not contrast_applicable:
            reason = "not_applicable_source_ref_same_identity"
            contrast_pass = True
        elif not source_present:
            reason = "source_not_provided"
            contrast_pass = False
        else:
            reason = "source_faces_unavailable"
            contrast_pass = False
        identity_checks["contrast_vs_source"] = {
            "value": None,
            "threshold": identity_cfg["contrast_mean_min"],
            "pass": contrast_pass,
            "reason": reason,
        }
    if not any(info["n"] > 0 for info in strata_report.values()):
        identity_checks["usable_face_embeddings"] = {"value": 0, "threshold": 1, "pass": False}
    identity_pass = bool(identity_checks) and all(check["pass"] for check in identity_checks.values())

    ssim_max = float(thresholds["source_face_ssim_max"])
    if not source_present:
        source_check = {"value": None, "threshold": ssim_max, "pass": False, "reason": "source video not provided"}
    elif s_ssim.get("n"):
        source_check = {
            "value": s_ssim.get("mean"),
            "threshold": ssim_max,
            "pass": bool(s_ssim["mean"] <= ssim_max),
        }
    else:
        source_check = {"value": None, "threshold": ssim_max, "pass": False, "reason": "no aligned face pairs"}
    checks = {**identity_checks, "source_face_ssim_max": source_check}
    source_changed = bool(source_check["pass"])
    return {
        "available": True,
        "embedder": {
            "model": "ArcFace w600k_r50.onnx (InsightFace buffalo_l)",
            "dim": 512,
            "alignment": "112x112 5-point Umeyama",
        },
        "identity_model": "arcface",
        "frames_total": total,
        "frames_with_face": len(with_face),
        "cos_ref_vs_output": s_ref,
        "cos_source_vs_output": s_src,
        "cos_source_vs_ref": s_sr,
        "source_face_ssim": s_ssim,
        "source_face_ssim_max": ssim_max,
        "contrast_mean": contrast_mean,
        "contrast_median": contrast_median,
        "contrast_applicable": contrast_applicable,
        "strata": strata_report,
        "identity_pass": identity_pass,
        "source_changed": source_changed,
        "gate_scope": "identity_contrast_source_ssim_subset_of_qa_gate_v2",
        "checks": checks,
        "pass": bool(identity_pass and source_changed),
        "identity_score": s_ref.get("mean"),
        "thresholds": thresholds,
        "per_frame": [
            {
                "frame": item["index"],
                "box": item["face"]["box"] if item.get("face") else None,
                "short_side": (
                    None
                    if not item.get("face")
                    else round(min(item["face"]["box"][2], item["face"]["box"][3]), 1)
                ),
                "stratum": frame_stratum.get(item["index"]),
                "faces": item["face"]["num_faces"] if item.get("face") else 0,
                "cos_ref": None if item.get("cos_ref") is None else round(item["cos_ref"], 4),
                "cos_src": None if item.get("cos_src") is None else round(item["cos_src"], 4),
                "source_face_ssim": (
                    None if item.get("source_face_ssim") is None else round(item["source_face_ssim"], 4)
                ),
            }
            for item in frames
        ],
    }


def _skip(capsys_payload: dict[str, Any]) -> int:
    print(json.dumps(capsys_payload, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--source", default="")
    parser.add_argument("--arcface-model", default="")
    parser.add_argument("--yunet-model", default="")
    parser.add_argument("--model-dir", default="")
    parser.add_argument("--source-ssim-max", type=float, default=None)
    parser.add_argument("--score-threshold", type=float, default=None)
    args = parser.parse_args(argv)

    arcface_path, yunet_path, model_reason = resolve_model_paths(args)
    if arcface_path is None or yunet_path is None:
        return _skip({"available": False, "identity_model": "arcface", "reason": model_reason})
    try:
        import cv2
        import numpy as np
        import onnxruntime
    except Exception as exc:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": f"cv2/numpy/onnxruntime unavailable for identity QA: {exc}",
            }
        )

    thresholds = json.loads(json.dumps(DEFAULT_THRESHOLDS))
    if args.source_ssim_max is not None and math.isfinite(args.source_ssim_max):
        thresholds["source_face_ssim_max"] = float(args.source_ssim_max)
    if args.score_threshold is not None and 0.0 < args.score_threshold <= 1.0:
        thresholds["detector_score_threshold"] = float(args.score_threshold)

    reference_image = cv2.imread(str(args.reference))
    if reference_image is None:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": f"reference face image could not be decoded: {Path(args.reference).name}",
            }
        )
    detector = cv2.FaceDetectorYN.create(
        str(yunet_path),
        "",
        (320, 320),
        float(thresholds["detector_score_threshold"]),
        float(thresholds["nms_threshold"]),
        5000,
    )
    embed = _make_embedder(onnxruntime, np, cv2, arcface_path)
    ref_face = detect_face(cv2, np, detector, reference_image, thresholds)
    if ref_face is None:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": "no face detected in reference image",
            }
        )
    try:
        ref_aligned = align_face(cv2, np, reference_image, ref_face["landmarks"])
        ref_embedding = embed(ref_aligned)
    except Exception as exc:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": f"reference face embedding failed: {exc}",
            }
        )
    ref_self_cos = cosine(ref_embedding, ref_embedding)
    if ref_self_cos < 0.999:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": f"reference self-check failed (cos={ref_self_cos:.4f})",
            }
        )

    output_capture = cv2.VideoCapture(str(args.output))
    if not output_capture.isOpened():
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": f"output video could not be decoded: {Path(args.output).name}",
            }
        )
    source_capture = None
    if args.source and Path(args.source).is_file():
        source_capture = cv2.VideoCapture(str(args.source))
        if not source_capture.isOpened():
            source_capture = None

    frames: list[dict[str, Any]] = []
    prev_box = None
    index = 0
    try:
        while True:
            ok, frame = output_capture.read()
            if not ok:
                break
            source_frame = None
            if source_capture is not None:
                source_ok, candidate = source_capture.read()
                if source_ok:
                    source_frame = candidate
            record: dict[str, Any] = {
                "index": index,
                "face": None,
                "cos_ref": None,
                "cos_src": None,
                "src_cos_ref": None,
                "source_face_ssim": None,
            }
            face = detect_face(cv2, np, detector, frame, thresholds, prev_box=prev_box)
            if face is not None:
                try:
                    aligned = align_face(cv2, np, frame, face["landmarks"])
                    embedding = embed(aligned)
                    record["face"] = {"box": face["box"], "score": face["score"], "num_faces": face["num_faces"]}
                    record["cos_ref"] = cosine(ref_embedding, embedding)
                    prev_box = face["box"]
                    if source_frame is not None:
                        src_face = detect_face(cv2, np, detector, source_frame, thresholds)
                        if src_face is not None:
                            src_aligned = align_face(cv2, np, source_frame, src_face["landmarks"])
                            src_embedding = embed(src_aligned)
                            record["cos_src"] = cosine(embedding, src_embedding)
                            record["src_cos_ref"] = cosine(ref_embedding, src_embedding)
                            record["source_face_ssim"] = _ssim_gray(
                                np,
                                cv2,
                                cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY),
                                cv2.cvtColor(src_aligned, cv2.COLOR_BGR2GRAY),
                            )
                except Exception:
                    record["face"] = None
            frames.append(record)
            index += 1
    finally:
        output_capture.release()
        if source_capture is not None:
            source_capture.release()

    if not frames:
        return _skip(
            {
                "available": False,
                "identity_model": "arcface",
                "reason": "no frames decoded from output video",
            }
        )
    payload = evaluate_identity(frames, thresholds, source_present=source_capture is not None)
    payload.update(
        {
            "model": arcface_path.name,
            "detector_model": yunet_path.name,
            "reference_self_cosine": round(ref_self_cos, 4),
            "source_present": source_capture is not None,
            "note": "ArcFace cosine + aligned-face SSIM gate; scores are not calibrated probabilities",
        }
    )
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
