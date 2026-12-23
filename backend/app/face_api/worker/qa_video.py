#!/usr/bin/env python
"""Frame QA helper for video face swap results (run with a cv2/numpy Python).

Prints one JSON object to stdout:

  python qa_video.py --src source.mp4 --out result.mp4 --picks 0,52,104 \
      --detector face_yolov8m.pt

The script mirrors the prototype ``compare_and_qa.py``: per-frame mean absolute
difference, faces detected in sampled output frames, and abs diff inside /
outside the largest detected face box.  When the detector or ultralytics is
missing it still reports the global frame difference metrics.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import cv2
import numpy as np


def read_gray_frames(path: str, picks: set[int]):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    frames: dict[int, np.ndarray] = {}
    index = 0
    total = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        total = index + 1
        if index in picks:
            frames[index] = frame
        index += 1
    cap.release()
    return frames, fps, total


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--picks", default="0")
    parser.add_argument("--detector", default="")
    parser.add_argument("--confidence", type=float, default=0.35)
    args = parser.parse_args()

    picks = sorted({int(part) for part in args.picks.split(",") if part.strip().isdigit()})
    src_frames, fps_src, src_total = read_gray_frames(args.src, set(picks))
    out_frames, fps_out, out_total = read_gray_frames(args.out, set(picks))
    report = {
        "frames_src": src_total,
        "frames_out": out_total,
        "fps_src": fps_src,
        "fps_out": fps_out,
        "size_src": None,
        "size_out": None,
        "faces_in_output": [],
        "abs_diff_inside_facebox": None,
        "abs_diff_outside_facebox": None,
        "mean_abs_diff_per_frame_avg": None,
        "face_check": {"available": False, "reason": None},
    }
    if not src_frames or not out_frames:
        report["face_check"]["reason"] = "no sampled frames decoded"
        print(json.dumps(report, ensure_ascii=False))
        return 0

    first_key = picks[0] if picks and picks[0] in src_frames else sorted(src_frames)[0]
    report["size_src"] = list(src_frames[first_key].shape)
    first_out_key = picks[0] if picks and picks[0] in out_frames else sorted(out_frames)[0]
    report["size_out"] = list(out_frames[first_out_key].shape)

    diffs: list[float] = []
    inside: list[float] = []
    outside: list[float] = []
    model = None
    detector_reason = None
    if not args.detector:
        detector_reason = "no detector configured (set TELA_FACE_SWAP_DETECTOR_PATH)"
    elif not os.path.isfile(args.detector):
        detector_reason = f"detector file missing: {args.detector}"
    else:
        try:
            from ultralytics import YOLO

            model = YOLO(args.detector)
        except Exception as exc:  # pragma: no cover - host dependent
            detector_reason = f"ultralytics unavailable: {exc}"

    for frame in picks:
        if frame not in src_frames or frame not in out_frames:
            continue
        src = src_frames[frame]
        out = out_frames[frame]
        if src.shape != out.shape:
            report["face_check"]["reason"] = "source/output frame size mismatch"
            continue
        diff = np.abs(out.astype(np.int16) - src.astype(np.int16)).mean(axis=2)
        diffs.append(float(diff.mean()))
        entry = {"frame": frame, "faces": None, "box": None}
        if model is not None:
            try:
                result = model.predict(
                    cv2.cvtColor(out, cv2.COLOR_BGR2RGB),
                    device="cpu",
                    conf=args.confidence,
                    verbose=False,
                    imgsz=960,
                )[0]
                boxes = result.boxes.xyxy.cpu().numpy() if result.boxes is not None else []
                entry["faces"] = len(boxes)
                if len(boxes):
                    box = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                    entry["box"] = [round(float(v), 1) for v in box]
                    x1, y1, x2, y2 = [int(v) for v in box]
                    h, w = diff.shape
                    x1, y1 = max(0, min(w, x1)), max(0, min(h, y1))
                    x2, y2 = max(0, min(w, x2)), max(0, min(h, y2))
                    if x2 > x1 and y2 > y1:
                        inside.append(float(diff[y1:y2, x1:x2].mean()))
                        mask = np.ones(diff.shape, bool)
                        mask[y1:y2, x1:x2] = False
                        outside.append(float(diff[mask].mean()))
            except Exception as exc:  # pragma: no cover - host dependent
                detector_reason = f"detector failed: {exc}"
        report["faces_in_output"].append(entry)

    if diffs:
        report["mean_abs_diff_per_frame_avg"] = round(float(np.mean(diffs)), 3)
    if inside:
        report["abs_diff_inside_facebox"] = round(float(np.mean(inside)), 3)
    if outside:
        report["abs_diff_outside_facebox"] = round(float(np.mean(outside)), 3)
    if model is not None:
        report["face_check"] = {"available": True, "reason": None}
    else:
        report["face_check"] = {"available": False, "reason": detector_reason}
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
