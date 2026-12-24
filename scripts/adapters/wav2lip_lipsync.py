#!/usr/bin/env python3
"""Wav2Lip lip-sync command adapter for Tela Studio.

Invoked by ``CommandLipSyncProvider`` with ``{video_path}``, ``{audio_path}``
and ``{out_path}`` argv substitutions (never through a shell).  This script:

* extracts the audio to 16 kHz mono WAV under a temp directory beside the
  output (all writes stay inside ``data_root``; nothing is written to C:);
* pads/trims the audio to the source video duration so the output keeps the
  original timeline length and frame count;
* detects the face per frame with the bundled SFD detector (fallback:
  OpenCV YuNet or an explicit ``--box`` top/bottom/left/right);
* runs the Wav2Lip generator (``wav2lip_gan.pth`` default) in batches;
* muxes the generated frames with the audio into an H.264/AAC mp4;
* writes a JSON sidecar (``<out_path>.json``) with duration/frame/model and
  structural muzzle-motion metrics used by Tela's lipsync QA.

Exit codes: 0 ok, 2 request/config error, 3 model/inference/output error.

Notes on the model:
* Upstream Rudrabha/Wav2Lip code and ``wav2lip_gan.pth`` weights are licensed
  for personal/research/non-commercial use only (see
  ``docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`` §4).  Tela records the
  output ``audio_asset`` with ``license_status=unverified`` so the delivery
  gate still blocks commercial delivery until a license decision is made.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_REQUEST = 2
EXIT_RUNTIME = 3

# Upstream wav2lip_gan.pth (camenduru/Wav2Lip HF mirror) SHA-256 allowlist.
# ``torch.load`` is only called with ``weights_only=True`` and only after the
# checkpoint hash matches this server-side allowlist.
ALLOWED_CHECKPOINT_SHA256 = frozenset(
    {"ca9ab7b7b812c0e80a6e70a5977c545a1e8a365a6c49d5e533023c034d7ac3d8"}
)

_WORKBENCH_ROOT = Path(os.environ.get("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
DEFAULT_REPO = os.environ.get("TELA_WAV2LIP_DIR") or str(
    _WORKBENCH_ROOT / "models" / "lipsync" / "wav2lip"
)
DEFAULT_YUNET = os.environ.get("TELA_YUNET_MODEL") or ""
DEFAULT_FFMPEG = os.environ.get("TELA_FFMPEG") or str(
    _WORKBENCH_ROOT / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe"
)
DEFAULT_FFPROBE = os.environ.get("TELA_FFPROBE") or str(
    _WORKBENCH_ROOT / "tools" / "ffmpeg" / "bin" / "ffprobe.exe"
)
MEL_STEP_SIZE = 16
SAMPLE_RATE = 16000


class BridgeError(RuntimeError):
    def __init__(self, message: str, *, exit_code: int = EXIT_RUNTIME):
        super().__init__(message)
        self.exit_code = exit_code


def _validate_local_path(value: str, field: str) -> str:
    text = str(value or "").strip()
    if (
        not text
        or text.startswith("-")
        or text.startswith(("\\\\", "//"))
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise BridgeError(
            f"{field} must be a local filesystem path (no UNC/option-like values)",
            exit_code=EXIT_REQUEST,
        )
    return text


def verify_checkpoint(
    checkpoint_path: Path,
    *,
    allowed_sha256: frozenset[str] | None = None,
) -> str:
    digest = _sha256_file(checkpoint_path)
    if not digest:
        raise BridgeError(f"checkpoint not readable: {checkpoint_path}")
    allowed = ALLOWED_CHECKPOINT_SHA256 if allowed_sha256 is None else allowed_sha256
    if digest not in allowed:
        raise BridgeError(
            f"checkpoint sha256 {digest} is not in the allowlist; refusing to load"
        )
    return digest


def _numeric_list(value: str | None, *, length: int, default: list[float]) -> list[float]:
    if value is None or not value.strip():
        return list(default)
    parts = [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    if len(parts) != length:
        raise BridgeError(f"expected {length} numbers, got {value!r}", exit_code=EXIT_REQUEST)
    try:
        return [float(part) for part in parts]
    except ValueError as exc:
        raise BridgeError(f"invalid number list {value!r}", exit_code=EXIT_REQUEST) from exc


def _int_list(value: str | None, *, length: int, default: list[int]) -> list[int]:
    if value is None or not value.strip():
        return list(default)
    parts = [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    if len(parts) != length:
        raise BridgeError(f"expected {length} integers, got {value!r}", exit_code=EXIT_REQUEST)
    try:
        return [int(float(part)) for part in parts]
    except ValueError as exc:
        raise BridgeError(f"invalid integer list {value!r}", exit_code=EXIT_REQUEST) from exc


def _run_ffmpeg(argv: list[str], *, timeout: float = 300.0) -> None:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BridgeError(f"ffmpeg not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeError("ffmpeg timed out") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-800:]
        raise BridgeError(f"ffmpeg exited {proc.returncode}: {tail}")


def _sha256_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _extract_audio(ffmpeg: str, audio_path: Path, wav_path: Path) -> None:
    _run_ffmpeg(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ]
    )


def _read_wav_mono(path: Path) -> Any:
    import numpy as np

    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        sample_width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if sample_width != 2:
        raise BridgeError(f"expected 16-bit wav, got {sample_width * 8}-bit")
    data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE:
        raise BridgeError(f"expected {SAMPLE_RATE} Hz wav, got {rate}")
    return data


def _write_wav_mono(path: Path, wav: Any) -> None:
    import numpy as np

    pcm = (np.clip(wav, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(pcm.tobytes())


def _melspectrogram(wav: Any) -> Any:
    import librosa
    import numpy as np

    # Matches upstream Wav2Lip audio.py hparams (sample_rate=16000, n_fft=800,
    # hop=200, win=800, n_mels=80, fmin=55, fmax=7600, preemphasis=0.97,
    # symmetric normalization clipped to [-4, 4]).
    pre = np.append(wav[0], wav[1:] - 0.97 * wav[:-1])
    stft = librosa.stft(y=pre, n_fft=800, hop_length=200, win_length=800)
    magnitude = np.abs(stft)
    mel_basis = librosa.filters.mel(
        sr=SAMPLE_RATE, n_fft=800, n_mels=80, fmin=55, fmax=7600
    )
    mel = np.dot(mel_basis, magnitude)
    min_level = np.exp(-100.0 / 20.0 * np.log(10.0))
    spec = 20.0 * np.log10(np.maximum(min_level, mel)) - 20.0
    # symmetric mels, allow clipping, max_abs_value=4
    normalized = 8.0 * ((spec + 100.0) / 100.0) - 4.0
    return np.clip(normalized, -4.0, 4.0).astype(np.float32)


def _load_model(
    repo_dir: Path,
    checkpoint_path: Path,
    device: str,
    *,
    expected_sha: str | None = None,
):
    import torch

    _validate_local_path(str(repo_dir), "repo_dir")
    _validate_local_path(str(checkpoint_path), "checkpoint")
    digest = verify_checkpoint(checkpoint_path) if expected_sha is None else expected_sha
    if digest not in ALLOWED_CHECKPOINT_SHA256:
        raise BridgeError(
            f"checkpoint sha256 {digest} is not in the allowlist; refusing to load"
        )
    sys.path.insert(0, str(repo_dir))
    from models import Wav2Lip

    model = Wav2Lip()
    try:
        checkpoint = torch.load(checkpoint_path, map_location=device, weights_only=True)
    except Exception as exc:
        raise BridgeError(
            "checkpoint must load with torch.load(weights_only=True): "
            f"{type(exc).__name__}"
        ) from exc
    state = checkpoint.get("state_dict", checkpoint) if isinstance(checkpoint, dict) else checkpoint
    cleaned = {key.replace("module.", ""): value for key, value in state.items()}
    model.load_state_dict(cleaned)
    model = model.to(device)
    model.eval()
    return model


def _cv2():
    import cv2

    return cv2


def _read_video(video_path: Path, resize_factor: int):
    cv2 = _cv2()
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise BridgeError(f"cannot open video: {video_path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frames = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if resize_factor > 1:
            frame = cv2.resize(
                frame,
                (max(1, frame.shape[1] // resize_factor), max(1, frame.shape[0] // resize_factor)),
            )
        frames.append(frame)
    capture.release()
    if not frames:
        raise BridgeError("video has no frames")
    if not math.isfinite(fps) or fps <= 0:
        fps = 24.0
    return frames, fps


def _detect_sfd(frames: list[Any], device: str, repo_dir: Path, batch_size: int = 16):
    import numpy as np

    _validate_local_path(str(repo_dir), "repo_dir")
    sys.path.insert(0, str(repo_dir))
    import face_detection

    detector = face_detection.FaceAlignment(
        face_detection.LandmarksType._2D, flip_input=False, device=device
    )
    rects: list[tuple[int, int, int, int] | None] = []
    current = max(1, int(batch_size))
    index = 0
    total = len(frames)
    while index < total:
        batch = frames[index : index + current]
        try:
            preds = detector.get_detections_for_batch(np.array(batch))
        except RuntimeError:
            if current == 1:
                raise
            current //= 2
            continue
        rects.extend(preds)
        index += len(batch)
    del detector
    return rects


def _detect_yunet(frames: list[Any], model_path: Path):
    cv2 = _cv2()
    if not model_path.is_file():
        raise BridgeError(f"YuNet model missing: {model_path}")
    height, width = frames[0].shape[:2]
    detector = cv2.FaceDetectorYN.create(
        str(model_path), "", (width, height), 0.5, 0.3, 5000
    )
    rects: list[tuple[int, int, int, int] | None] = []
    for frame in frames:
        h, w = frame.shape[:2]
        detector.setInputSize((w, h))
        _retval, faces = detector.detect(frame)
        if faces is None or len(faces) == 0:
            rects.append(None)
            continue
        best = max(faces, key=lambda row: float(row[2] * row[3]))
        x, y, fw, fh = (round(float(v)) for v in best[:4])
        rects.append((x, y, x + fw, y + fh))
    return rects


def _smooth_boxes(rects: list[tuple[int, int, int, int]], window: int = 5) -> list[tuple[int, int, int, int]]:
    import numpy as np

    boxes = np.array(rects, dtype=float)
    for i in range(len(boxes)):
        end = len(boxes) if i + window > len(boxes) else i + window
        boxes[i] = np.mean(boxes[i:end], axis=0)
    return [tuple(round(v) for v in row) for row in boxes]


def _face_crops(
    frames: list[Any],
    *,
    rects: list[tuple[int, int, int, int]] | None,
    box: list[int] | None,
    pads: list[int],
    nosmooth: bool,
):
    results = []
    if box is not None and box[0] >= 0:
        top, bottom, left, right = box[0], box[1], box[2], box[3]
        for frame in frames:
            height, width = frame.shape[:2]
            x1 = max(0, min(left, width - 2))
            x2 = max(x1 + 1, min(right, width))
            y1 = max(0, min(top, height - 2))
            y2 = max(y1 + 1, min(bottom, height))
            results.append((frame[y1:y2, x1:x2], (y1, y2, x1, x2)))
        return results
    if rects is None:
        raise BridgeError("no face detections available")
    missing = [i for i, rect in enumerate(rects) if rect is None]
    if missing:
        raise BridgeError(
            f"face not detected in {len(missing)}/{len(rects)} frames (first frame {missing[0]})"
        )
    if not nosmooth:
        rects = _smooth_boxes(rects, 5)
    pady1, pady2, padx1, padx2 = pads
    for rect, frame in zip(rects, frames, strict=False):
        x1, y1, x2, y2 = (int(v) for v in rect)
        y1p = max(0, y1 - pady1)
        y2p = min(frame.shape[0], y2 + pady2)
        x1p = max(0, x1 - padx1)
        x2p = min(frame.shape[1], x2 + padx2)
        if y2p <= y1p or x2p <= x1p:
            raise BridgeError("degenerate face crop box")
        results.append((frame[y1p:y2p, x1p:x2p], (y1p, y2p, x1p, x2p)))
    return results


def _mux_video(
    ffmpeg: str,
    frames_video: Path,
    wav_path: Path,
    out_path: Path,
) -> None:
    _run_ffmpeg(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(frames_video),
            "-i",
            str(wav_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            "-shortest",
            str(out_path),
        ]
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Wav2Lip lip-sync bridge for Tela Studio")
    parser.add_argument("--video", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--out-path", required=True)
    parser.add_argument("--repo-dir", default=DEFAULT_REPO)
    parser.add_argument("--checkpoint", default=None)
    parser.add_argument("--device", default="auto", choices=("auto", "cuda", "cpu"))
    parser.add_argument("--fps", type=float, default=None)
    parser.add_argument("--pads", default="0 10 0 0")
    parser.add_argument("--box", default="-1 -1 -1 -1")
    parser.add_argument("--resize-factor", type=int, default=1)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--detector", default="auto", choices=("auto", "sfd", "yunet", "box"))
    parser.add_argument("--yunet-model", default=DEFAULT_YUNET)
    parser.add_argument("--nosmooth", action="store_true")
    parser.add_argument("--ffmpeg", default=DEFAULT_FFMPEG)
    parser.add_argument("--ffprobe", default=DEFAULT_FFPROBE)
    parser.add_argument("--model-name", default="wav2lip-gan")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    started = time.time()
    video_path = Path(args.video).expanduser()
    audio_path = Path(args.audio).expanduser()
    out_path = Path(args.out_path).expanduser()
    repo_dir = Path(args.repo_dir).expanduser()
    _validate_local_path(str(repo_dir), "repo_dir")
    if not video_path.is_file():
        raise BridgeError(f"video not found: {video_path}", exit_code=EXIT_REQUEST)
    if not audio_path.is_file():
        raise BridgeError(f"audio not found: {audio_path}", exit_code=EXIT_REQUEST)
    checkpoint = (
        Path(args.checkpoint).expanduser()
        if args.checkpoint
        else repo_dir / "checkpoints" / "wav2lip_gan.pth"
    )
    if not checkpoint.is_file():
        raise BridgeError(f"Wav2Lip checkpoint not found: {checkpoint}", exit_code=EXIT_REQUEST)
    if not repo_dir.is_dir():
        raise BridgeError(f"Wav2Lip repo dir not found: {repo_dir}", exit_code=EXIT_REQUEST)
    _validate_local_path(str(checkpoint), "checkpoint")
    checkpoint_sha = verify_checkpoint(checkpoint)
    if args.yunet_model:
        _validate_local_path(str(args.yunet_model), "yunet_model")
    ffmpeg = args.ffmpeg
    if not Path(ffmpeg).is_file():
        found = shutil.which("ffmpeg")
        if not found:
            raise BridgeError("ffmpeg not found", exit_code=EXIT_REQUEST)
        ffmpeg = found
    pads = _int_list(args.pads, length=4, default=[0, 10, 0, 0])
    box = _int_list(args.box, length=4, default=[-1, -1, -1, -1])
    resize_factor = max(1, int(args.resize_factor))
    batch_size = max(1, int(args.batch_size))

    import numpy as np
    import torch

    device = args.device
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    elif device == "cuda" and not torch.cuda.is_available():
        raise BridgeError("CUDA requested but not available")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = out_path.parent / (out_path.stem + ".tmp")
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    wav_path = work_dir / "audio16k.wav"
    try:
        _extract_audio(ffmpeg, audio_path, wav_path)
        frames, fps = _read_video(video_path, resize_factor)
        if args.fps and args.fps > 0:
            fps = float(args.fps)
        frame_count = len(frames)
        height, width = frames[0].shape[:2]
        target_seconds = frame_count / fps
        wav = _read_wav_mono(wav_path)
        original_audio_seconds = len(wav) / float(SAMPLE_RATE)
        target_samples = round(target_seconds * SAMPLE_RATE)
        if len(wav) < target_samples:
            wav = np.pad(wav, (0, target_samples - len(wav)))
        elif len(wav) > target_samples:
            wav = wav[:target_samples]
        if float(np.max(np.abs(wav))) < 1e-6:
            raise BridgeError("audio is silent; cannot lip sync")
        # Persist the padded/trimmed audio so the final mux keeps the full
        # video timeline even when the input TTS clip is shorter.
        _write_wav_mono(wav_path, wav)
        mel = _melspectrogram(wav)
        needed = max(int(frame_count * 80.0 / fps) + MEL_STEP_SIZE + 2, MEL_STEP_SIZE)
        if mel.shape[1] < needed:
            pad_cols = needed - mel.shape[1]
            mel = np.pad(mel, ((0, 0), (0, pad_cols)), mode="edge")

        # Face detection.
        rects: list[tuple[int, int, int, int]] | None = None
        detector_used = "box"
        if args.detector in ("auto", "box") and box[0] >= 0:
            detector_used = "box"
        else:
            if args.detector in ("auto", "sfd"):
                try:
                    rects = _detect_sfd(frames, device, repo_dir)
                    detector_used = "sfd"
                    if any(rect is None for rect in rects) and args.detector == "auto":
                        yunet_path = Path(args.yunet_model).expanduser() if args.yunet_model else None
                        if yunet_path and yunet_path.is_file():
                            rects = _detect_yunet(frames, yunet_path)
                            detector_used = "yunet"
                except Exception as exc:
                    if args.detector == "sfd":
                        raise BridgeError(f"SFD face detection failed: {exc}") from exc
                    rects = None
            if (rects is None or any(rect is None for rect in rects)) and args.detector in ("auto", "yunet"):
                yunet_path = Path(args.yunet_model).expanduser() if args.yunet_model else None
                if yunet_path and yunet_path.is_file():
                    rects = _detect_yunet(frames, yunet_path)
                    detector_used = "yunet"
        if rects is None and box[0] < 0:
            raise BridgeError(
                "face not detected (SFD/YuNet unavailable or failed); pass --box top bottom left right",
                exit_code=EXIT_RUNTIME,
            )
        crops = _face_crops(
            frames,
            rects=rects,
            box=box if box[0] >= 0 else None,
            pads=pads,
            nosmooth=bool(args.nosmooth),
        )
        face_detected_ratio = (
            1.0
            if detector_used == "box"
            else round(
                sum(1 for rect in (rects or []) if rect is not None) / max(1, frame_count),
                4,
            )
        )

        model = _load_model(
            repo_dir, checkpoint, device, expected_sha=checkpoint_sha
        )
        cv2 = _cv2()
        raw_video_path = work_dir / "video_only.mp4"
        writer = cv2.VideoWriter(
            str(raw_video_path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            fps,
            (width, height),
        )
        if not writer.isOpened():
            raise BridgeError("could not open OpenCV VideoWriter (mp4v)")

        mouth_changed_frames = 0
        frames_changed = 0
        mouth_diffs: list[float] = []
        face_diffs: list[float] = []
        try:
            for batch_start in range(0, frame_count, batch_size):
                batch_end = min(frame_count, batch_start + batch_size)
                img_batch = []
                mel_batch = []
                coords_batch = []
                frames_batch = []
                for index in range(batch_start, batch_end):
                    start_idx = int(index * 80.0 / fps)
                    if start_idx + MEL_STEP_SIZE > mel.shape[1]:
                        start_idx = max(0, mel.shape[1] - MEL_STEP_SIZE)
                    mel_chunk = mel[:, start_idx : start_idx + MEL_STEP_SIZE]
                    crop, coords = crops[index]
                    resized = cv2.resize(crop, (96, 96))
                    frame = frames[index].copy()
                    img_batch.append(resized)
                    mel_batch.append(mel_chunk)
                    frames_batch.append(frame)
                    coords_batch.append(coords)
                img_arr = np.asarray(img_batch, dtype=np.float32)
                mel_arr = np.asarray(mel_batch, dtype=np.float32)
                masked = img_arr.copy()
                masked[:, 48:, :] = 0
                model_img = np.concatenate((masked, img_arr), axis=3) / 255.0
                model_mel = mel_arr.reshape(
                    (len(mel_arr), mel_arr.shape[1], mel_arr.shape[2], 1)
                )
                img_tensor = torch.from_numpy(
                    np.transpose(model_img, (0, 3, 1, 2))
                ).float().to(device)
                mel_tensor = torch.from_numpy(
                    np.transpose(model_mel, (0, 3, 1, 2))
                ).float().to(device)
                with torch.no_grad():
                    pred = model(mel_tensor, img_tensor)
                pred_np = pred.detach().cpu().numpy().transpose(0, 2, 3, 1) * 255.0
                for pos, (generated, frame, coords) in enumerate(
                    zip(pred_np, frames_batch, coords_batch, strict=False)
                ):
                    original_small = img_arr[pos]
                    diff = np.abs(generated - original_small)
                    face_diff = float(diff.mean())
                    mouth_diff = float(diff[48:, :, :].mean())
                    face_diffs.append(face_diff)
                    mouth_diffs.append(mouth_diff)
                    if mouth_diff > 1.0:
                        mouth_changed_frames += 1
                    if face_diff > 1.0:
                        frames_changed += 1
                    y1, y2, x1, x2 = coords
                    patch = cv2.resize(generated.astype(np.uint8), (x2 - x1, y2 - y1))
                    frame[y1:y2, x1:x2] = patch
                    writer.write(frame)
        finally:
            writer.release()
        if not raw_video_path.is_file() or raw_video_path.stat().st_size <= 0:
            raise BridgeError("OpenCV VideoWriter produced no video")
        _mux_video(ffmpeg, raw_video_path, wav_path, out_path)
        if not out_path.is_file() or out_path.stat().st_size <= 0:
            raise BridgeError("ffmpeg did not produce the output video")
        elapsed = round(time.time() - started, 3)
        sidecar = {
            "schema": "tela.lipsync.wav2lip.v1",
            "backend": "wav2lip",
            "model": args.model_name,
            "model_snapshot": checkpoint.name,
            "checkpoint_path": str(checkpoint),
            "checkpoint_sha256": checkpoint_sha,
            "device": device,
            "detector": detector_used,
            "frames": frame_count,
            "fps": round(fps, 4),
            "width": width,
            "height": height,
            "duration_sec": round(frame_count / fps, 6),
            "video_duration_sec": round(frame_count / fps, 6),
            "audio_input_duration_sec": round(original_audio_seconds, 6),
            "audio_padded_trimmed_to_video_sec": round(frame_count / fps, 6),
            "faces_detected": round(face_detected_ratio * frame_count),
            "face_detected_ratio": face_detected_ratio,
            "frames_changed": frames_changed,
            "mouth_changed_frames": mouth_changed_frames,
            "face_region_mean_abs_diff": round(
                sum(face_diffs) / len(face_diffs), 4
            )
            if face_diffs
            else 0.0,
            "mouth_region_mean_abs_diff": round(
                sum(mouth_diffs) / len(mouth_diffs), 4
            )
            if mouth_diffs
            else 0.0,
            "lip_sync_metrics": {
                "face_detected_ratio": face_detected_ratio,
                "frames_changed": frames_changed,
                "mouth_changed_frames": mouth_changed_frames,
                "face_region_mean_abs_diff": round(
                    sum(face_diffs) / len(face_diffs), 4
                )
                if face_diffs
                else 0.0,
                "mouth_region_mean_abs_diff": round(
                    sum(mouth_diffs) / len(mouth_diffs), 4
                )
                if mouth_diffs
                else 0.0,
            },
            "pads": pads,
            "box": box,
            "resize_factor": resize_factor,
            "elapsed_sec": elapsed,
            "license_status": "unverified",
            "license_notes": (
                "Wav2Lip open-source code/weights (Rudrabha/Wav2Lip, "
                "wav2lip_gan.pth) are for personal/research/non-commercial use "
                "only; do not deliver commercially without a license decision."
            ),
        }
        sidecar_path = Path(str(out_path) + ".json")
        sidecar_path.write_text(
            json.dumps(sidecar, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf8",
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "out_path": str(out_path),
                    "sidecar": str(sidecar_path),
                    "frames": frame_count,
                    "fps": round(fps, 4),
                    "duration_sec": sidecar["duration_sec"],
                    "detector": detector_used,
                    "mouth_changed_frames": mouth_changed_frames,
                    "elapsed_sec": elapsed,
                },
                ensure_ascii=False,
            )
        )
        return EXIT_OK
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BridgeError as exc:
        print(f"wav2lip_lipsync error: {exc}", file=sys.stderr)
        raise SystemExit(exc.exit_code) from None
    except Exception as exc:
        print(f"wav2lip_lipsync fatal: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_RUNTIME) from None
