#!/usr/bin/env python3
"""ai-toolkit command-adapter trainer bridge (`TELA_TRAINER_CMD`).

Implements the ``CommandTrainerAdapter`` contract (backend/app/training/
real_adapters.py) on top of an existing `ostris/ai-toolkit` checkout:

* reads the request JSON from stdin (or ``--request`` / ``{request_json}``),
* materialises the frozen dataset manifest items into a local training folder
  (images/videos + ``.txt`` captions, trigger word prefixed when missing),
* writes an ai-toolkit ``config.json`` (ai-toolkit accepts JSON configs) under
  the job ``run_dir`` and launches ``<ai-toolkit>/.venv/Scripts/python.exe
  run.py <config.json>`` without a shell,
* streams JSONL progress/checkpoint events on stdout while the full ai-toolkit
  log is mirrored to stderr (the adapter writes ``stdout.log``/``stderr.log``),
* copies the final LoRA to ``<output_dir>/lora.safetensors`` and writes
  ``result.json`` (artifact path, sha256, metrics) so the adapter verifies the
  real file instead of fabricating a checkpoint.

Exit codes: 0 success, 2 request/config error, 3 training/model error.

Environment (all optional; set paths for your local installation):

* ``TELA_AI_TOOLKIT_ROOT``       ai-toolkit checkout (default ``~/ai-toolkit``)
* ``TELA_AI_TOOLKIT_PYTHON``     python executable (default ``<root>\\.venv\\Scripts\\python.exe``)
* ``TELA_AI_TOOLKIT_ARCH``       ``qwen_image_2`` (default), ``qwen_image``, ``minimax_h3``, ``minimax_h3_ref2va``
* ``TELA_AI_TOOLKIT_BASE``       model ``name_or_path`` (default ``Comfy-Org/Qwen-Image-2.1``)
* ``TELA_AI_TOOLKIT_MODELS_PATH`` ``MODELS_PATH`` for ai-toolkit (default ``<root>/models``)
* ``TELA_AI_TOOLKIT_HF_HOME``    HF cache for configs/processor (default ``$HF_HOME`` or ``<cache_base>/hf``)
* ``TELA_AI_TOOLKIT_HF_ENDPOINT`` override ``HF_HUB_ENDPOINT`` (e.g. ``https://huggingface.co``)
* ``TELA_AI_TOOLKIT_OFFLINE``    ``=1`` sets ``HF_HUB_OFFLINE=1`` (default off: some processor/config files are fetched online)
* ``TELA_AI_TOOLKIT_TRIGGER``    trigger word override (default manifest/name derived)
* ``TELA_AI_TOOLKIT_SAVE_EVERY`` checkpoint cadence (default: total steps, i.e. one save)
* ``TELA_AI_TOOLKIT_SAMPLING``   ``=1`` enables sample generation (default disabled)
* ``TELA_AI_TOOLKIT_RESOLUTION`` comma list or single int (default ``512,768,1024``)
* ``TELA_AI_TOOLKIT_DIT_PATH`` / ``_TEXT_ENCODER_PATH`` / ``_VIDEO_VAE_PATH`` /
  ``_AUDIO_VAE_PATH`` / ``_PARTITION``: explicit weight overrides (``model_kwargs``)
* ``TELA_AI_TOOLKIT_TIMEOUT``    optional child timeout in seconds (0 = none)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
_TQDM_RE = re.compile(r"(\d+)\s*/\s*(\d+)\s*(?:\[|\?it/s|\d+\.\d+it/s)")
_LOSS_RE = re.compile(r"\bloss\s*[=:]\s*([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)")
_SAVED_RE = re.compile(r"Saved checkpoint to\s+(.+?\.safetensors)", re.IGNORECASE)
# ai-toolkit step saves are ``<name>_000001800.safetensors`` (9 digits); keep
# the match bounded so a job id ending in a timestamp is not read as a step.
_STEP_FILE_RE = re.compile(r"_(\d{4,9})\.safetensors$", re.IGNORECASE)
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")
# Generic user HF cache candidate on Windows. Kept as a module constant so
# tests can make the fallback environment-independent.
_WINDOWS_HF_CANDIDATES: tuple[Path, ...] = (
    Path(os.getenv("HF_HOME", str(Path.home() / ".cache" / "huggingface"))),
)


class BridgeError(Exception):
    def __init__(self, message: str, *, exit_code: int = 2):
        super().__init__(message)
        self.exit_code = exit_code


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_request(args: argparse.Namespace) -> dict[str, Any]:
    raw: str | None = None
    if args.request:
        raw = Path(args.request).read_text(encoding="utf8")
    elif os.environ.get("TELA_TRAINER_REQUEST_JSON"):
        raw = Path(os.environ["TELA_TRAINER_REQUEST_JSON"]).read_text(encoding="utf8")
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
    if not raw or not raw.strip():
        raise BridgeError("trainer request JSON is missing (stdin / --request / TELA_TRAINER_REQUEST_JSON)")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise BridgeError(f"trainer request JSON is invalid: {exc}") from None
    if not isinstance(parsed, dict):
        raise BridgeError("trainer request JSON must be an object")
    return parsed


def _env_first(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def _resolve_root(env_root: str | None) -> Path:
    root = env_root or os.environ.get("TELA_AI_TOOLKIT_ROOT") or str(Path.home() / "ai-toolkit")
    path = Path(root).expanduser()
    if not path.is_dir():
        raise BridgeError(f"ai-toolkit root does not exist: {path}")
    return path


def _resolve_python(root: Path, override: str | None) -> Path:
    candidates: list[Path] = []
    if override or os.environ.get("TELA_AI_TOOLKIT_PYTHON"):
        candidates.append(Path(override or os.environ["TELA_AI_TOOLKIT_PYTHON"]))
    candidates.extend(
        [
            root / ".venv" / "Scripts" / "python.exe",
            root / ".venv" / "bin" / "python",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise BridgeError(f"ai-toolkit python executable not found (tried {', '.join(map(str, candidates))})")


def _parse_resolution(raw: str | int | list[Any] | None) -> list[int]:
    if isinstance(raw, list) and raw:
        values = [int(item) for item in raw if str(item).strip()]
        if values:
            return values
    if isinstance(raw, int):
        return [raw]
    text = str(raw or "").strip()
    if not text:
        return [512, 768, 1024]
    parts = [part.strip() for part in text.split(",") if part.strip()]
    try:
        values = [int(part) for part in parts]
    except ValueError:
        raise BridgeError(f"invalid resolution {raw!r}") from None
    if not values:
        raise BridgeError("resolution list is empty")
    return values


def _trigger_word(request: dict[str, Any], config: dict[str, Any]) -> str:
    raw = (
        _env_first("TELA_AI_TOOLKIT_TRIGGER")
        or config.get("trigger_word")
        or request.get("skill_name")
        or ""
    )
    text = _SAFE_RE.sub("_", str(raw)).strip("_")
    return text if text else "tela_lora"


def _config_name(request: dict[str, Any]) -> str:
    job_id = _SAFE_RE.sub("_", str(request.get("job_id") or "job")).strip("_")
    return f"tela_{job_id}"[:96]


def _prepare_dataset(
    request: dict[str, Any],
    *,
    data_root: Path,
    dataset_dir: Path,
    trigger_word: str,
) -> list[dict[str, Any]]:
    manifest_path = request.get("manifest_path") or os.environ.get("TELA_TRAINER_MANIFEST_PATH")
    if not manifest_path:
        raise BridgeError("manifest_path is missing in the training request")
    manifest_file = Path(str(manifest_path))
    if not manifest_file.is_file():
        raise BridgeError(f"manifest snapshot does not exist: {manifest_file}")
    try:
        manifest_doc = json.loads(manifest_file.read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        raise BridgeError(f"manifest snapshot is not readable JSON: {exc}") from None
    snapshot = manifest_doc.get("snapshot") if isinstance(manifest_doc, dict) else None
    manifest = snapshot if isinstance(snapshot, dict) else manifest_doc
    items = manifest.get("items") if isinstance(manifest, dict) else None
    if not isinstance(items, list) or not items:
        raise BridgeError("dataset manifest has no items")

    dataset_dir.mkdir(parents=True, exist_ok=True)
    prepared: list[dict[str, Any]] = []
    index = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("negative"):
            continue
        split = str(item.get("split") or "train").lower()
        if split != "train":
            continue
        raw_path = str(item.get("path") or "").strip()
        if not raw_path:
            raise BridgeError(f"dataset item {item.get('id')} has no path")
        source = Path(raw_path)
        if not source.is_absolute():
            source = data_root / source
        source = source.resolve()
        root = data_root.resolve()
        if not source.is_relative_to(root):
            raise BridgeError(f"dataset item path escapes data_root: {raw_path}")
        if not source.is_file():
            raise BridgeError(f"dataset item file does not exist: {source}")
        ext = source.suffix.lower()
        if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
            raise BridgeError(f"dataset item has unsupported media type: {source.suffix}")
        index += 1
        target = dataset_dir / f"{index:04d}{ext}"
        if target.exists():
            target.unlink()
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)
        caption = str(item.get("caption") or "").strip()
        if not caption:
            tags = item.get("tags")
            if isinstance(tags, list):
                caption = ", ".join(str(tag).strip() for tag in tags if str(tag).strip())
        if trigger_word and trigger_word.lower() not in caption.lower():
            caption = f"{trigger_word}, {caption}".strip(", ")
        (dataset_dir / f"{index:04d}.txt").write_text(caption + "\n", encoding="utf8", newline="\n")
        prepared.append(
            {
                "item_id": item.get("id"),
                "source_type": item.get("source_type"),
                "source_id": item.get("source_id"),
                "source_path": str(source),
                "dataset_file": str(target),
                "caption": caption,
            }
        )
    if not prepared:
        raise BridgeError("dataset manifest has no train-split items")
    return prepared


def _model_config(
    *,
    arch: str,
    base_model: str,
    env: dict[str, str],
) -> dict[str, Any]:
    model: dict[str, Any] = {"name_or_path": base_model, "arch": arch}
    if arch.startswith("qwen_image"):
        model["quantize"] = True
        model["quantize_te"] = True
    elif arch.startswith("minimax_h3"):
        # Keep the shipped pre-quantized weights instead of dequantizing a 33B
        # DiT + 32B text encoder to full precision (OOM on 85 GB GPUs).
        model["quantize"] = True
        model["qtype"] = env.get("TELA_AI_TOOLKIT_QTYPE") or "convrot8"
        model["quantize_te"] = True
        model["qtype_te"] = env.get("TELA_AI_TOOLKIT_QTYPE_TE") or "nvfp4"
    kwargs: dict[str, Any] = {}
    partition = env.get("TELA_AI_TOOLKIT_PARTITION")
    if arch.startswith("minimax_h3"):
        kwargs["partition"] = partition or ("ref2va_pruned" if arch == "minimax_h3_ref2va" else "fl2va_pruned")
    overrides = (
        ("TELA_AI_TOOLKIT_DIT_PATH", "dit_path"),
        ("TELA_AI_TOOLKIT_TEXT_ENCODER_PATH", "text_encoder_path"),
        ("TELA_AI_TOOLKIT_VIDEO_VAE_PATH", "video_vae_path"),
        ("TELA_AI_TOOLKIT_AUDIO_VAE_PATH", "audio_vae_path"),
    )
    resolved_partition = kwargs.get("partition")
    for env_name, key in overrides:
        value = env.get(env_name)
        if not value:
            continue
        if key == "dit_path" and resolved_partition:
            kwargs[f"dit_{resolved_partition}_path"] = value
        else:
            kwargs[key] = value
    if kwargs:
        model["model_kwargs"] = kwargs
    return model


def _config_int(
    config: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int = 1,
    fallback_key: str | None = None,
) -> int:
    raw = config.get(key)
    if raw in (None, "") and fallback_key:
        raw = config.get(fallback_key)
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        raise BridgeError(f"config.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise BridgeError(f"config.{key} must be an integer") from None
    if value < minimum:
        raise BridgeError(f"config.{key} must be >= {minimum}")
    return value


def _config_float(config: dict[str, Any], key: str, default: float) -> float:
    raw = config.get(key)
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        raise BridgeError(f"config.{key} must be a number")
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise BridgeError(f"config.{key} must be a number") from None


def build_config(
    request: dict[str, Any],
    *,
    dataset_dir: Path,
    training_folder: Path,
    arch: str,
    base_model: str,
    trigger_word: str,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the ai-toolkit JSON config for one training job."""

    env = env or {}
    config = request.get("config") if isinstance(request.get("config"), dict) else {}
    steps = _config_int(config, "steps", 1)
    rank = _config_int(config, "rank", 16)
    alpha = _config_int(config, "alpha", rank)
    lr = _config_float(config, "lr", 0.0001)
    batch = _config_int(config, "batch", 1, fallback_key="batch_size")
    resolution = _parse_resolution(
        config.get("resolution") or env.get("TELA_AI_TOOLKIT_RESOLUTION")
    )
    save_raw = env.get("TELA_AI_TOOLKIT_SAVE_EVERY") or config.get("save_every")
    if save_raw in (None, ""):
        save_every = steps
    else:
        try:
            save_every = max(1, min(steps, int(save_raw)))
        except (TypeError, ValueError):
            raise BridgeError("save_every must be an integer") from None
    sampling = env.get("TELA_AI_TOOLKIT_SAMPLING", "").strip().lower() in ("1", "true", "yes", "on")
    dataset_cfg: dict[str, Any] = {
        "folder_path": str(dataset_dir),
        "caption_ext": "txt",
        "caption_dropout_rate": 0.0,
        "resolution": resolution,
    }
    if trigger_word:
        dataset_cfg["trigger_word"] = trigger_word
    train_cfg: dict[str, Any] = {
        "batch_size": batch,
        "cache_text_embeddings": True,
        "steps": steps,
        "gradient_accumulation": 1,
        "timestep_type": "weighted",
        "train_unet": True,
        "train_text_encoder": False,
        "gradient_checkpointing": True,
        "noise_scheduler": "flowmatch",
        "optimizer": "adamw8bit",
        "lr": lr,
        "dtype": "bf16",
    }
    if not sampling:
        train_cfg["disable_sampling"] = True
    seed: int | None = (
        _config_int(config, "seed", 0, minimum=0)
        if config.get("seed") not in (None, "")
        else None
    )
    process: dict[str, Any] = {
        "type": "diffusion_trainer",
        "training_folder": str(training_folder),
        "device": env.get("TELA_AI_TOOLKIT_DEVICE") or "cuda:0",
        "network": {"type": "lora", "linear": rank, "linear_alpha": alpha},
        "save": {
            "dtype": "float16",
            "save_every": save_every,
            "max_step_saves_to_keep": 2,
        },
        "datasets": [dataset_cfg],
        "train": train_cfg,
        "model": _model_config(arch=arch, base_model=base_model, env=env),
    }
    if sampling:
        process["sample"] = {
            "sampler": "flowmatch",
            "sample_every": steps,
            "sample_start_step": 0,
            "width": 512,
            "height": 512,
            "samples": [{"prompt": f"{trigger_word}, a simple test image"}],
        }
    if seed is not None:
        process["seed"] = seed
    return {
        "job": "extension",
        "config": {
            "name": _config_name(request),
            "process": [process],
        },
    }


def _child_env(
    *,
    request: dict[str, Any],
    data_root: Path,
    root: Path,
    env: dict[str, str],
) -> dict[str, str]:
    child = dict(os.environ)
    child.update(env)
    child["PYTHONUNBUFFERED"] = "1"
    child["PYTHONIOENCODING"] = "utf-8"
    child.setdefault("MODELS_PATH", str(Path(env.get("TELA_AI_TOOLKIT_MODELS_PATH") or (root / "models"))))
    cache_raw = env.get("TELA_AI_TOOLKIT_CACHE_DIR")
    if cache_raw:
        cache_base = Path(cache_raw).expanduser()
    else:
        cache_base = data_root / "cache"
        if os.name == "nt" and not str(data_root).isascii():
            # Triton (and some CUDA helpers) read cache env vars through a
            # non-UTF-8 path; keep them on an ASCII directory under the ASCII
            # ai-toolkit root instead of a CJK data_root.
            cache_base = root / ".tela-cache"
    hf_home = env.get("TELA_AI_TOOLKIT_HF_HOME")
    if not hf_home and os.name == "nt":
        for candidate in _WINDOWS_HF_CANDIDATES:
            if (candidate / "hub").is_dir():
                hf_home = str(candidate)
                break
    if not hf_home:
        # Never leave HF_HOME unset (it would fall back to the C: user profile).
        hf_home = str(cache_base / "hf")
    Path(hf_home).mkdir(parents=True, exist_ok=True)
    child["HF_HOME"] = hf_home
    child.setdefault("HF_HUB_CACHE", str(Path(hf_home) / "hub"))
    offline = (env.get("TELA_AI_TOOLKIT_OFFLINE") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if offline:
        child["HF_HUB_OFFLINE"] = "1"
    endpoint = env.get("TELA_AI_TOOLKIT_HF_ENDPOINT")
    if endpoint:
        child["HF_HUB_ENDPOINT"] = endpoint
    # The parent adapter already exports TMP/TRITON/TORCHINDUCTOR under
    # ``data_root/cache``; replace non-ASCII values on Windows.
    for key, subdir in (
        ("TORCHINDUCTOR_CACHE_DIR", "torchinductor"),
        ("TRITON_CACHE_DIR", "triton"),
        ("CUDA_CACHE_PATH", "cuda"),
    ):
        current = child.get(key)
        if os.name == "nt" and (not current or not str(current).isascii()):
            cache_base.mkdir(parents=True, exist_ok=True)
            child[key] = str(cache_base / subdir)
        elif not current:
            child[key] = str(cache_base / subdir)
    child.setdefault("TORCH_HOME", str(cache_base / "torch"))
    child.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    return child


def _run_child(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    total_steps: int,
    output_root: Path,
    timeout: float,
    run_name: str = "",
) -> tuple[int, list[Path], list[float]]:
    """Run ai-toolkit, streaming progress events and checkpoint files."""

    saved_files: dict[str, Path] = {}
    losses: list[float] = []
    last_step = 0
    process: subprocess.Popen[bytes] | None = None
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def _emit_checkpoint(path: Path, step: int | None = None) -> None:
        if not path.is_file():
            return
        key = str(path.resolve()).lower()
        if key in saved_files:
            return
        saved_files[key] = path
        if step is None:
            match = _STEP_FILE_RE.search(path.name)
            step = int(match.group(1)) if match else last_step or total_steps
        _emit(
            {
                "type": "checkpoint",
                "step": int(step),
                "path": str(path.resolve()),
                "metrics": {},
            }
        )

    def _handle_line(raw_line: str) -> None:
        nonlocal last_step
        line = raw_line.strip()
        if not line:
            return
        _log(line)
        with log_path.open("a", encoding="utf8", newline="\n") as handle:
            handle.write(line + "\n")
        saved = _SAVED_RE.search(line)
        if saved:
            candidate = Path(saved.group(1).strip().strip('"'))
            if not candidate.is_absolute():
                candidate = cwd / candidate
            _emit_checkpoint(candidate)
        # ai-toolkit prefixes the training progress bar with the config name;
        # auxiliary bars (text-embedding caching, downloads) must be ignored.
        match = _TQDM_RE.search(line) if run_name and line.startswith(f"{run_name}:") else None
        if match and total_steps and int(match.group(2) or 0) not in (0, total_steps):
            match = None
        if match:
            step = int(match.group(1))
            total = int(match.group(2)) or total_steps
            if 0 < step <= total and step > last_step:
                last_step = step
                payload: dict[str, Any] = {
                    "type": "progress",
                    "step": step,
                    "total_steps": total,
                    "progress": round(step / max(total, 1) * 100.0, 4),
                }
                loss_match = _LOSS_RE.search(line)
                if loss_match:
                    try:
                        payload["loss"] = float(loss_match.group(1))
                        losses.append(payload["loss"])
                    except ValueError:
                        pass
                _emit(payload)

    try:
        process = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
    except FileNotFoundError as exc:
        raise BridgeError(f"ai-toolkit python not found: {exc}", exit_code=3) from None
    except OSError as exc:
        raise BridgeError(f"ai-toolkit could not start: {exc}", exit_code=3) from None

    def _terminate_process() -> None:
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=5.0)
            return
        except subprocess.TimeoutExpired:
            pass
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass

    def _terminate(*_args: Any) -> None:
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    previous_handlers: dict[int, Any] = {}
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _terminate)
        except (ValueError, OSError):
            pass
    reader_errors: list[str] = []

    def _reader() -> None:
        buffer = ""
        try:
            assert process is not None and process.stdout is not None
            fd = process.stdout.fileno()
            while True:
                chunk = os.read(fd, 8192)
                if not chunk:
                    break
                buffer += chunk.decode("utf8", errors="replace")
                parts = re.split(r"[\r\n]", buffer)
                buffer = parts.pop()
                for part in parts:
                    _handle_line(part)
            if buffer:
                _handle_line(buffer)
        except Exception as exc:  # pragma: no cover - defensive reader
            reader_errors.append(f"{type(exc).__name__}: {exc}")

    reader_thread = threading.Thread(
        target=_reader, name="ai-toolkit-log-reader", daemon=True
    )
    reader_thread.start()
    deadline = time.time() + timeout if timeout > 0 else None
    try:
        while process.poll() is None:
            if deadline is not None and time.time() > deadline:
                raise BridgeError(f"ai-toolkit timed out after {timeout:.0f}s", exit_code=3)
            time.sleep(0.1)
        returncode = process.wait()
    except BaseException:
        _terminate_process()
        raise
    finally:
        if process.poll() is None:
            _terminate_process()
        reader_thread.join(timeout=10.0)
        for sig, handler in previous_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    if reader_errors:
        raise BridgeError(
            f"failed to read ai-toolkit output: {reader_errors[0]}", exit_code=3
        )
    if returncode != 0:
        raise BridgeError(f"ai-toolkit exited with {returncode}", exit_code=3)
    step_files = sorted(output_root.glob("*.safetensors"))
    return returncode, step_files, losses


def _find_final_lora(training_folder: Path, name: str, step_files: list[Path]) -> Path:
    candidate = training_folder / name / f"{name}.safetensors"
    if candidate.is_file():
        return candidate
    if step_files:
        return step_files[-1]
    if candidate.parent.is_dir():
        matches = sorted(candidate.parent.glob("*.safetensors"))
        if matches:
            return matches[-1]
    raise BridgeError(f"ai-toolkit did not produce a LoRA under {candidate.parent}", exit_code=3)


def run(args: argparse.Namespace) -> int:
    request = _load_request(args)
    data_root = Path(
        str(request.get("data_root") or os.environ.get("TELA_TRAINER_DATA_ROOT") or os.getcwd())
    ).expanduser().resolve()
    run_dir = Path(str(request.get("run_dir") or os.environ.get("TELA_TRAINER_RUN_DIR") or os.getcwd()))
    output_dir = Path(str(request.get("output_dir") or (run_dir / "output")))
    checkpoint_dir = Path(str(request.get("checkpoint_dir") or (run_dir / "checkpoints")))
    run_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_dir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    root = _resolve_root(args.root)
    python = _resolve_python(root, args.python)
    arch = (args.arch or env.get("TELA_AI_TOOLKIT_ARCH") or "qwen_image_2").strip().lower()
    base_model = (
        args.base_model
        or env.get("TELA_AI_TOOLKIT_BASE")
        or str(request.get("base_model") or "")
        or "Comfy-Org/Qwen-Image-2.1"
    ).strip()
    config = request.get("config") if isinstance(request.get("config"), dict) else {}
    trigger_word = _trigger_word(request, config)
    dataset_dir = run_dir / "dataset"
    prepared = _prepare_dataset(
        request,
        data_root=data_root,
        dataset_dir=dataset_dir,
        trigger_word=trigger_word,
    )
    name = _config_name(request)
    training_root = run_dir / "ai_toolkit_output"
    training_root.mkdir(parents=True, exist_ok=True)
    ai_config = build_config(
        request,
        dataset_dir=dataset_dir,
        training_folder=training_root,
        arch=arch,
        base_model=base_model,
        trigger_word=trigger_word,
        env=env,
    )
    config_path = run_dir / "ai_toolkit_config.json"
    config_path.write_text(
        json.dumps(ai_config, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf8",
        newline="\n",
    )
    total_steps = int(config.get("steps") or 1)
    summary = {
        "type": "plan",
        "job_id": request.get("job_id"),
        "name": name,
        "arch": arch,
        "base_model": base_model,
        "trigger_word": trigger_word,
        "dataset_items": len(prepared),
        "dataset_dir": str(dataset_dir),
        "config_path": str(config_path),
        "training_folder": str(training_root),
        "steps": total_steps,
        "ai_toolkit_root": str(root),
        "ai_toolkit_python": str(python),
        "dry_run": bool(args.dry_run),
    }
    if args.dry_run:
        _emit(summary)
        return 0

    log_path = run_dir / "ai_toolkit.log"
    child_env = _child_env(request=request, data_root=data_root, root=root, env=env)
    argv = [str(python), "run.py", str(config_path)]
    timeout = float(args.timeout or env.get("TELA_AI_TOOLKIT_TIMEOUT") or 0)
    started = time.time()
    _log(f"ai-toolkit: {argv} (cwd={root}, items={len(prepared)}, steps={total_steps})")
    _returncode, step_files, losses = _run_child(
        argv,
        cwd=root,
        env=child_env,
        log_path=log_path,
        total_steps=total_steps,
        output_root=training_root / name,
        timeout=timeout,
        run_name=name,
    )
    final_lora = _find_final_lora(training_root, name, step_files)
    target = output_dir / "lora.safetensors"
    if target.exists():
        target.unlink()
    try:
        os.link(final_lora, target)
    except OSError:
        shutil.copy2(final_lora, target)
    artifact_sha = _sha256(target)
    artifact_size = target.stat().st_size
    if artifact_size <= 0:
        raise BridgeError("ai-toolkit produced an empty LoRA file", exit_code=3)
    checkpoint_files = [str(path.resolve()) for path in step_files]
    metrics: dict[str, Any] = {
        "steps": total_steps,
        "arch": arch,
        "base_model": base_model,
        "trigger_word": trigger_word,
        "dataset_items": len(prepared),
        "ai_toolkit_root": str(root),
        "ai_toolkit_config": str(config_path),
        "ai_toolkit_log": str(log_path),
        "source_lora": str(final_lora.resolve()),
        "checkpoint_files": checkpoint_files,
        "elapsed_sec": round(time.time() - started, 3),
    }
    if losses:
        metrics["final_loss"] = round(losses[-1], 6)
        metrics["train_loss"] = [round(item, 6) for item in losses]
    result = {
        "status": "succeeded",
        "artifact": {
            "kind": "lora",
            "path": str(target.resolve()),
            "size_bytes": artifact_size,
            "model_sha256": artifact_sha,
            "sha256": artifact_sha,
        },
        "metrics": metrics,
        "model_sha256": artifact_sha,
    }
    (run_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf8",
        newline="\n",
    )
    _emit({"type": "result", **result})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ai-toolkit trainer bridge for Tela Studio")
    parser.add_argument("--request", help="request JSON path (default stdin / TELA_TRAINER_REQUEST_JSON)")
    parser.add_argument("--root", help="ai-toolkit checkout root")
    parser.add_argument("--python", help="ai-toolkit python executable")
    parser.add_argument("--arch", help="ai-toolkit model arch")
    parser.add_argument("--base-model", dest="base_model", help="model name_or_path")
    parser.add_argument("--timeout", type=float, default=0.0, help="child timeout seconds (0=none)")
    parser.add_argument("--dry-run", action="store_true", help="prepare dataset/config only")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except BridgeError as exc:
        _log(f"ai_toolkit_trainer: {exc}")
        return exc.exit_code
    except Exception as exc:  # pragma: no cover - defensive
        _log(f"ai_toolkit_trainer: unexpected {type(exc).__name__}: {exc}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
