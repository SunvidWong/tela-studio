"""Configurable real training adapters (external trainer/evaluator/tela bake).

Defaults stay deterministic fakes.  ``TELA_TRAINING_ADAPTER=command`` (or a
per-component ``TELA_TRAINER_ADAPTER`` / ``TELA_EVALUATOR_ADAPTER`` /
``TELA_BAKER_ADAPTER``) enables external commands.  Everything runs with argv
lists (never ``shell=True``), the <data_root>/ environment from
``core.guards.build_env``, bounded timeouts and optional cancellation.  No
model is downloaded, no GPU is touched directly and missing binaries/outputs
fail with structured errors instead of fabricating a trained artifact.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core.config import (
    Settings,
    adapter_flag,
    adapter_float,
    adapter_mode,
    adapter_setting,
)
from ..core.errors import Error
from ..core.gpu_lease import GpuLeaseManager
from ..core.guards import build_env
from ..core.models import GpuLeaseRequest
from ..core.paths import to_ascii_path_info
from ..jobs.subprocess_runner import ProcessResult, run_process
from .adapters import (
    DEFAULT_EVAL_SEED,
    FakeBaker,
    FakeEvaluator,
    FakeGpuLeaseClient,
    FakeSourceLookup,
    FakeTrainer,
    TrainingAdapters,
    TrainingCancelled,
    TrainingFailed,
    TrainResult,
)
from .common import atomic_write_text, canonical_hash, now_iso, redact, safe_component
from .quality import (
    QUALITY_DIMENSION_KEYS,
    QUALITY_REQUIRED_METRIC_KEYS,
    QualitySamplesError,
    load_quality_samples_for_validation,
    quality_min_samples,
)

_SCORE_KEYS = (
    "style_consistency",
    "character_consistency",
    "qa_pass_rate",
    "fail_recall",
)
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_STEP_RE = re.compile(r"\bstep\s*[=: ]\s*(\d+)(?:\s*/\s*(\d+))?", re.IGNORECASE)
_LOSS_RE = re.compile(r"\bloss\s*[=: ]\s*([-+0-9.eE]+)", re.IGNORECASE)
_TRAINING_MODES = ("mock", "command")
_DEFAULT_TELA_BIN = str(
    Path(os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
    / "tools"
    / "tela"
    / "bin"
    / "tela.exe"
)
_BAKER_QUANT_FORMATS = {"int4": "int4", "nvfp4": "nvfp4"}
_BAKER_LORA_MODES = frozenset({"fold"})
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

TrainingRunner = Callable[..., Any]


def _job_artifact(job: Mapping[str, Any]) -> dict[str, Any]:
    """Best-effort artifact dict from a job row or serialized job view."""

    raw = job.get("artifact")
    if isinstance(raw, Mapping):
        return dict(raw)
    text = job.get("artifact_json")
    if isinstance(text, str) and text.strip():
        try:
            parsed = json.loads(text)
        except ValueError:
            return {}
        if isinstance(parsed, Mapping):
            return dict(parsed)
    return {}


def _finite_metric(name: str, value: Any) -> float:
    if isinstance(value, bool):
        raise TrainingFailed(
            "evaluator_invalid_output",
            detail=f"metric {name} must be a number",
        )
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise TrainingFailed(
            "evaluator_invalid_output",
            detail=f"metric {name} must be a number",
        ) from None
    if number != number or number in (float("inf"), float("-inf")):
        raise TrainingFailed(
            "evaluator_invalid_output",
            detail=f"metric {name} must be finite",
        )
    return number


def _env_flag(name: str) -> bool:
    value = os.getenv(name)
    if value is None:
        return False
    return value.strip().lower() in ("1", "true", "yes", "on")


def _windows_drive_path(raw: str) -> bool:
    return bool(_WINDOWS_DRIVE_RE.match(str(raw).strip()))


def _tokenize_command(raw: str, *, code: str) -> list[str]:
    text = raw.strip()
    if not text:
        raise TrainingFailed(code, detail="command template is empty")
    if len(text) > 16384:
        raise TrainingFailed(code, detail="command template is too long")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            raise TrainingFailed(code, detail="command JSON argv is not valid JSON") from None
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(item, str) for item in parsed)
        ):
            raise TrainingFailed(code, detail="command JSON argv must be a non-empty string array")
        argv = list(parsed)
    else:
        if os.name == "nt":
            parts = shlex.split(text, posix=False)
            argv = [
                part[1:-1]
                if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"')
                else part
                for part in parts
            ]
        else:
            argv = shlex.split(text)
        if not argv:
            raise TrainingFailed(code, detail="command template produced no argv tokens")
    if any(not isinstance(item, str) or "\x00" in item for item in argv):
        raise TrainingFailed(code, detail="command argv entries must be NUL-free strings")
    return argv


def _encode_command(command: str | list[str] | tuple[str, ...]) -> str:
    if isinstance(command, str):
        return command
    return json.dumps([str(item) for item in command], ensure_ascii=False)


def _substitute(
    tokens: list[str],
    substitutions: Mapping[str, Any],
    *,
    code: str = "invalid_command_template",
) -> list[str]:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in substitutions:
            raise TrainingFailed(code, detail=f"unknown command placeholder {{{key}}}")
        value = substitutions[key]
        return "" if value is None else str(value)

    return [_PLACEHOLDER.sub(replace, token) for token in tokens]


def _attr(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(name, default)
    return getattr(result, name, default)


def _tail(text: Any, limit: int = 400) -> str:
    return " ".join(str(text or "").split())[-limit:]


def _resolve_under_root(root: Any, raw: str | os.PathLike[str], *, field_name: str) -> Path:
    root_path = Path(root).expanduser().resolve()
    raw_text = str(raw).strip()
    if _windows_drive_path(raw_text) and raw_text[:2].upper() == "C:":
        raise TrainingFailed(
            "invalid_path",
            detail=f"{field_name} must stay inside data_root",
        )
    candidate = Path(raw).expanduser()
    target = candidate.resolve() if candidate.is_absolute() else (root_path / candidate).resolve()
    if target.drive.upper() == "C:" or not target.is_relative_to(root_path):
        raise TrainingFailed(
            "invalid_path",
            detail=f"{field_name} must stay inside data_root",
        )
    return target


def _relative_to_root(root: Any, path: Path) -> str:
    try:
        return path.resolve().relative_to(Path(root).expanduser().resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def _hash_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_runner(
    argv: list[str],
    *,
    stdin_data: bytes | None,
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
    cancel: Any = None,
) -> ProcessResult:
    return run_process(
        argv,
        base_env=env,
        inherit_env=False,
        cwd=cwd,
        timeout=timeout,
        cancel=cancel,
        stdin_data=stdin_data,
    )


# ---------------------------------------------------------------------------
# Command trainer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrainerCommandConfig:
    command_raw: str | None
    workdir: str
    timeout: float
    data_root: Path
    use_stdin: bool
    output_file: str
    output_subdir: str
    checkpoint_subdir: str
    name: str
    version: str
    collect_pip: bool
    python_exe: str


def load_trainer_config(
    settings: Settings | None = None,
    *,
    data_root: str | os.PathLike[str] | None = None,
) -> TrainerCommandConfig:
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    return TrainerCommandConfig(
        command_raw=adapter_setting(settings, "TELA_TRAINER_CMD"),
        workdir=adapter_setting(settings, "TELA_TRAINER_WORKDIR", "training/runs")
        or "training/runs",
        timeout=adapter_float(
            settings,
            "TELA_TRAINER_TIMEOUT",
            86400.0,
            minimum=0.1,
            maximum=30 * 86400.0,
        ),
        data_root=root,
        use_stdin=adapter_flag(settings, "TELA_TRAINER_CMD_STDIN", True),
        output_file=adapter_setting(settings, "TELA_TRAINER_OUTPUT_FILE", "lora.safetensors")
        or "lora.safetensors",
        output_subdir=adapter_setting(settings, "TELA_TRAINER_OUTPUT_SUBDIR", "output")
        or "output",
        checkpoint_subdir=adapter_setting(
            settings, "TELA_TRAINER_CHECKPOINT_SUBDIR", "checkpoints"
        )
        or "checkpoints",
        name=adapter_setting(settings, "TELA_TRAINER_NAME", "command-trainer")
        or "command-trainer",
        version=adapter_setting(settings, "TELA_TRAINER_VERSION", "command") or "command",
        collect_pip=adapter_flag(settings, "TELA_TRAINER_COLLECT_PIP", False),
        python_exe=adapter_setting(settings, "TELA_TRAINER_PYTHON", sys.executable)
        or sys.executable,
    )


class CommandTrainerAdapter:
    """External trainer command implementing prepare/run/resume/export-hook."""

    def __init__(
        self,
        config: TrainerCommandConfig | None = None,
        *,
        settings: Settings | None = None,
        data_root: str | os.PathLike[str] | None = None,
        command: str | list[str] | None = None,
        workdir: str | None = None,
        timeout: float | None = None,
        runner: TrainingRunner | None = None,
        cancel: Any = None,
        cancel_check: Callable[[], bool] | None = None,
        env_lock_provider: Callable[[], Mapping[str, Any]] | None = None,
    ):
        if config is None:
            config = load_trainer_config(settings, data_root=data_root)
        overrides: dict[str, Any] = {}
        if command is not None:
            overrides["command_raw"] = _encode_command(command)
        if workdir is not None:
            overrides["workdir"] = workdir
        if timeout is not None:
            overrides["timeout"] = float(timeout)
        if data_root is not None:
            overrides["data_root"] = Path(data_root)
        if overrides:
            config = replace(config, **overrides)
        self.config = config
        self.name = config.name
        self.version = config.version
        self.data_root = config.data_root
        self._runner = runner or _default_runner
        self._cancel = cancel
        self._cancel_check = cancel_check
        self._env_lock_provider = env_lock_provider
        self._settings = settings

    # -- cancellation / config ------------------------------------------
    def _is_cancelled(self) -> bool:
        if self._cancel is not None and getattr(self._cancel, "cancelled", False):
            return True
        if self._cancel_check is not None:
            try:
                return bool(self._cancel_check())
            except Exception:
                return False
        return False

    def _workroot(self) -> Path:
        return _resolve_under_root(
            self.data_root, self.config.workdir, field_name="TELA_TRAINER_WORKDIR"
        )

    def _run_dir(self, job_id: str) -> Path:
        safe_id = safe_component(job_id, "job_id")
        return _resolve_under_root(
            self._workroot(), safe_id, field_name="trainer run directory"
        )

    def _command_tokens(self) -> list[str]:
        raw = self.config.command_raw
        if raw is None or not raw.strip():
            raise TrainingFailed(
                "trainer_not_configured",
                detail="TELA_TRAINER_CMD is not configured",
            )
        return _tokenize_command(raw, code="trainer_not_configured")

    # -- env.lock ---------------------------------------------------------
    def _read_json_under_root(self, raw: str, *, field_name: str) -> Any:
        text = raw.strip()
        if text.startswith(("{", "[")):
            try:
                return json.loads(text)
            except ValueError:
                raise TrainingFailed(
                    "env_lock_unavailable",
                    detail=f"{field_name} is not valid JSON",
                ) from None
        path = _resolve_under_root(self.data_root, raw, field_name=field_name)
        if not path.is_file():
            raise TrainingFailed(
                "env_lock_unavailable",
                detail=f"{field_name} file does not exist under data_root",
            )
        try:
            return json.loads(path.read_text(encoding="utf8"))
        except (ValueError, OSError):
            raise TrainingFailed(
                "env_lock_unavailable",
                detail=f"{field_name} is not valid JSON",
            ) from None

    def _pip_freeze(self, base: Mapping[str, Any]) -> tuple[list[str], str]:
        existing = base.get("pip_freeze")
        if isinstance(existing, list):
            return [str(item) for item in existing], str(base.get("pip_freeze_source") or "env_lock")
        file_setting = adapter_setting(self._settings, "TELA_TRAINER_PIP_FREEZE_FILE")
        if file_setting:
            path = _resolve_under_root(
                self.data_root,
                file_setting,
                field_name="TELA_TRAINER_PIP_FREEZE_FILE",
            )
            if not path.is_file():
                raise TrainingFailed(
                    "env_lock_unavailable",
                    detail="TELA_TRAINER_PIP_FREEZE_FILE does not exist under data_root",
                )
            lines = [
                line.strip()
                for line in path.read_text(encoding="utf8").splitlines()
                if line.strip()
            ]
            return lines, _relative_to_root(self.data_root, path)
        list_setting = adapter_setting(self._settings, "TELA_TRAINER_PIP_FREEZE")
        if list_setting:
            try:
                parsed = json.loads(list_setting)
            except ValueError:
                parsed = [line.strip() for line in list_setting.splitlines() if line.strip()]
            if isinstance(parsed, list):
                return [str(item) for item in parsed], "env:TELA_TRAINER_PIP_FREEZE"
        if self.config.collect_pip:
            env = build_env(self.data_root)
            try:
                result = self._runner(
                    [self.config.python_exe, "-m", "pip", "freeze"],
                    stdin_data=None,
                    env=env,
                    cwd=_resolve_under_root(self.data_root, ".", field_name="data_root"),
                    timeout=30.0,
                    cancel=self._cancel,
                )
            except Exception:
                return [], "pip_freeze_failed"
            if _attr(result, "returncode", None) == 0:
                lines = [
                    line.strip()
                    for line in str(_attr(result, "stdout", "") or "").splitlines()
                    if line.strip()
                ]
                return lines, "pip freeze"
            return [], "pip_freeze_failed"
        return [], "unavailable"

    def _collect_env_lock(self, job: Mapping[str, Any] | None = None) -> dict[str, Any]:
        base: dict[str, Any] = {}
        provider = self._env_lock_provider
        if provider is not None:
            try:
                provided = provider()
            except Exception as exc:
                raise TrainingFailed(
                    "env_lock_unavailable",
                    detail=f"env_lock_provider failed: {type(exc).__name__}",
                ) from None
            if isinstance(provided, Mapping):
                base.update(dict(provided))
        raw_lock = adapter_setting(self._settings, "TELA_TRAINER_ENV_LOCK")
        if raw_lock:
            parsed = self._read_json_under_root(raw_lock, field_name="TELA_TRAINER_ENV_LOCK")
            if not isinstance(parsed, Mapping):
                raise TrainingFailed(
                    "env_lock_unavailable",
                    detail="TELA_TRAINER_ENV_LOCK must be a JSON object",
                )
            base.update(dict(parsed))
        pip_freeze, pip_source = self._pip_freeze(base)
        gpu_info: Any = base.get("gpu", base.get("gpu_summary"))
        if gpu_info is None:
            raw_gpu = adapter_setting(self._settings, "TELA_TRAINER_GPU_INFO")
            if raw_gpu:
                if raw_gpu.strip().startswith(("{", "[")):
                    try:
                        gpu_info = json.loads(raw_gpu)
                    except ValueError:
                        gpu_info = raw_gpu
                else:
                    gpu_info = raw_gpu
            else:
                gpu_info = {"probed": False, "devices": [], "source": "not_configured"}
        env_lock = {
            **base,
            "pip_freeze": pip_freeze,
            "pip_freeze_source": pip_source,
            "trainer": self.name,
            "trainer_version": self.version,
            "trainer_commit": str(
                base.get("trainer_commit")
                or adapter_setting(self._settings, "TELA_TRAINER_COMMIT")
                or "unknown"
            ),
            "cuda": str(
                base.get("cuda")
                or adapter_setting(self._settings, "TELA_TRAINER_CUDA")
                or "unknown"
            ),
            "python": str(
                base.get("python")
                or adapter_setting(self._settings, "TELA_TRAINER_PYTHON_VERSION")
                or platform.python_version()
            ),
            "python_executable": str(
                base.get("python_executable") or self.config.python_exe
            ),
            "gpu": gpu_info,
            "platform": platform.platform(),
            "collected_at": now_iso(),
        }
        if job is not None:
            env_lock["job_id"] = str(job.get("id"))
            env_lock["config_hash"] = job.get("config_hash")
            env_lock["manifest_hash"] = job.get("manifest_hash")
        return redact(env_lock)

    def env_lock(self) -> dict[str, Any]:
        return self._collect_env_lock()

    # -- prepare / run ----------------------------------------------------
    def prepare(self, job: Mapping[str, Any], manifest: Mapping[str, Any]) -> dict[str, Any]:
        job_id = str(job.get("id"))
        run_dir = self._run_dir(job_id)
        checkpoint_dir = _resolve_under_root(
            run_dir, self.config.checkpoint_subdir, field_name="checkpoint subdir"
        )
        output_dir = _resolve_under_root(
            run_dir, self.config.output_subdir, field_name="output subdir"
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest_snapshot = dict(manifest or {})
        manifest_hash = str(
            job.get("manifest_hash")
            or manifest_snapshot.get("manifest_hash")
            or canonical_hash(manifest_snapshot)
        )
        manifest_path = run_dir / "manifest.json"
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, manifest_path),
            json.dumps(
                {
                    "job_id": job_id,
                    "manifest_hash": manifest_hash,
                    "dataset_id": job.get("dataset_id"),
                    "snapshot": manifest_snapshot,
                },
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            ),
        )
        env_lock = self._collect_env_lock(job)
        env_lock["manifest_hash"] = manifest_hash
        env_lock["manifest_path"] = _relative_to_root(self.data_root, manifest_path)
        env_lock_path = run_dir / "env.lock"
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, env_lock_path),
            json.dumps(env_lock, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        )
        config = dict(job.get("config") or {})
        return {
            "trainer": self.name,
            "trainer_version": self.version,
            "config": config,
            "behavior": {},
            "dataset_id": job.get("dataset_id"),
            "manifest_hash": manifest_hash,
            "manifest_path": str(manifest_path),
            "manifest_rel": _relative_to_root(self.data_root, manifest_path),
            "run_dir": str(run_dir),
            "run_rel": _relative_to_root(self.data_root, run_dir),
            "checkpoint_dir": str(checkpoint_dir),
            "checkpoint_rel": _relative_to_root(self.data_root, checkpoint_dir),
            "output_dir": str(output_dir),
            "output_rel": _relative_to_root(self.data_root, output_dir),
            "env_lock": env_lock,
            "env_lock_path": str(env_lock_path),
            "env_lock_rel": _relative_to_root(self.data_root, env_lock_path),
            "resume_from": job.get("latest_checkpoint"),
        }

    def _normalize_checkpoint_path(
        self,
        raw: Any,
        *,
        run_dir: Path,
        checkpoint_dir: Path,
        step: int,
    ) -> Path:
        if raw:
            candidate = Path(str(raw)).expanduser()
            if candidate.is_absolute():
                target = candidate.resolve()
            else:
                first = (Path(self.data_root) / candidate).resolve()
                second = (run_dir / candidate).resolve()
                target = first if first.exists() else second
        else:
            target = (checkpoint_dir / f"step_{step:04d}.safetensors").resolve()
        root = Path(self.data_root).expanduser().resolve()
        if target.drive.upper() == "C:" or not target.is_relative_to(root):
            raise TrainingFailed(
                "invalid_checkpoint_path",
                detail="checkpoint path escapes data_root",
                step=step,
            )
        return target

    def _emit_checkpoint(
        self,
        payload: Mapping[str, Any],
        *,
        run_dir: Path,
        checkpoint_dir: Path,
        emit: Callable[[str, dict[str, Any]], None],
    ) -> None:
        step_raw = payload.get("step")
        try:
            step = int(step_raw) if step_raw is not None else 0
        except (TypeError, ValueError):
            step = 0
        raw_path = payload.get("path") or payload.get("checkpoint_path")
        target = self._normalize_checkpoint_path(
            raw_path, run_dir=run_dir, checkpoint_dir=checkpoint_dir, step=step
        )
        if not target.is_file():
            raise TrainingFailed(
                "checkpoint_missing",
                detail=f"checkpoint file was not created: {target.name}",
                step=step or None,
            )
        size = target.stat().st_size
        if size <= 0:
            raise TrainingFailed(
                "checkpoint_empty",
                detail="checkpoint file is empty",
                step=step or None,
            )
        actual_sha = _hash_file(target)
        provided_sha = payload.get("sha256") or payload.get("hash")
        if provided_sha and str(provided_sha).lower() != actual_sha:
            raise TrainingFailed(
                "checkpoint_sha_mismatch",
                detail="checkpoint sha256 does not match the file on disk",
                step=step or None,
            )
        raw_metrics = payload.get("metrics")
        metrics = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
        try:
            epoch = int(payload.get("epoch") or 1)
        except (TypeError, ValueError):
            epoch = 1
        emit(
            "checkpoint",
            {
                "step": step,
                "epoch": epoch,
                "path": _relative_to_root(self.data_root, target),
                "sha256": actual_sha,
                "size_bytes": size,
                "placeholder": False,
                "metrics": metrics,
            },
        )

    def _emit_progress(
        self,
        payload: Mapping[str, Any],
        *,
        default_steps: int,
        emit: Callable[[str, dict[str, Any]], None],
    ) -> None:
        try:
            step = int(payload.get("step") or 0)
        except (TypeError, ValueError):
            return
        try:
            total_steps = int(
                payload.get("total_steps")
                or payload.get("total")
                or default_steps
                or 0
            )
        except (TypeError, ValueError):
            total_steps = default_steps
        if total_steps < 0:
            total_steps = 0
        progress_raw = payload.get("progress")
        try:
            progress = float(progress_raw) if progress_raw is not None else None
        except (TypeError, ValueError):
            progress = None
        if progress is None:
            progress = (step / total_steps * 100.0) if total_steps > 0 else 0.0
        progress = max(0.0, min(100.0, round(progress, 4)))
        data: dict[str, Any] = {
            "step": max(0, step),
            "total_steps": total_steps,
            "progress": progress,
            "epoch": 1,
        }
        try:
            data["epoch"] = int(payload.get("epoch") or 1)
        except (TypeError, ValueError):
            data["epoch"] = 1
        loss_raw = payload.get("loss")
        if loss_raw is not None:
            try:
                loss = float(loss_raw)
            except (TypeError, ValueError):
                loss = None
            if loss is not None and loss == loss:
                data["loss"] = round(loss, 6)
        emit("progress", data)

    def _parse_events(
        self,
        *,
        stdout: str,
        stderr: str,
        run_dir: Path,
        default_steps: int,
        emit: Callable[[str, dict[str, Any]], None],
        checkpoint_dir: Path,
    ) -> tuple[list[float], int, dict[str, Any] | None]:
        losses: list[float] = []
        last_step = 0
        result_payload: dict[str, Any] | None = None
        seen: set[tuple[Any, ...]] = set()

        def handle_object(obj: Mapping[str, Any]) -> None:
            nonlocal result_payload, last_step
            body: Mapping[str, Any] = obj
            kind = str(obj.get("type") or obj.get("event") or "").strip().lower()
            if isinstance(obj.get("data"), Mapping) and kind:
                body = {**dict(obj["data"]), "type": kind}
            if kind in ("progress", "checkpoint"):
                if kind == "progress":
                    key = ("p", body.get("step"))
                    if key not in seen:
                        seen.add(key)
                        self._emit_progress(
                            body, default_steps=default_steps, emit=emit
                        )
                        loss_value = body.get("loss")
                        try:
                            loss_float = float(loss_value) if loss_value is not None else None
                        except (TypeError, ValueError):
                            loss_float = None
                        if loss_float is not None and loss_float == loss_float:
                            losses.append(loss_float)
                        try:
                            last_step = max(
                                last_step, int(body.get("step") or 0)
                            )
                        except (TypeError, ValueError):
                            pass
                else:
                    key = ("c", body.get("step"), body.get("path"))
                    if key not in seen:
                        seen.add(key)
                        self._emit_checkpoint(
                            body,
                            run_dir=run_dir,
                            checkpoint_dir=checkpoint_dir,
                            emit=emit,
                        )
                        try:
                            last_step = max(
                                last_step, int(body.get("step") or 0)
                            )
                        except (TypeError, ValueError):
                            pass
                return
            if kind in ("result", "done", "summary") or any(
                key in obj for key in ("metrics", "artifact", "model_sha256")
            ):
                result_payload = dict(obj)
                return
            if "step" in obj and ("loss" in obj or "total_steps" in obj or "progress" in obj):
                if ("p", obj.get("step")) not in seen:
                    seen.add(("p", obj.get("step")))
                    self._emit_progress(
                        obj, default_steps=default_steps, emit=emit
                    )
                    loss_value = obj.get("loss")
                    try:
                        loss_float = float(loss_value) if loss_value is not None else None
                    except (TypeError, ValueError):
                        loss_float = None
                    if loss_float is not None and loss_float == loss_float:
                        losses.append(loss_float)
                    try:
                        last_step = max(last_step, int(obj.get("step") or 0))
                    except (TypeError, ValueError):
                        pass

        def handle_lines(text: str, *, plain: bool) -> None:
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("{"):
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        obj = None
                    if isinstance(obj, Mapping):
                        handle_object(obj)
                        continue
                if not plain:
                    continue
                match = _STEP_RE.search(line)
                if not match:
                    continue
                step_value = int(match.group(1))
                if ("p", step_value) in seen:
                    continue
                total = int(match.group(2)) if match.group(2) else default_steps
                loss_match = _LOSS_RE.search(line)
                payload: dict[str, Any] = {"step": step_value, "total_steps": total}
                if loss_match:
                    try:
                        payload["loss"] = float(loss_match.group(1))
                    except ValueError:
                        pass
                handle_object(payload)

        handle_lines(stdout, plain=True)
        handle_lines(stderr, plain=True)
        for name in ("events.jsonl", "progress.jsonl"):
            path = run_dir / name
            if path.is_file() and path.stat().st_size <= 4 * 1024 * 1024:
                try:
                    handle_lines(path.read_text(encoding="utf8"), plain=False)
                except OSError:
                    pass
        result_file = run_dir / "result.json"
        if result_file.is_file():
            try:
                parsed = json.loads(result_file.read_text(encoding="utf8"))
            except (ValueError, OSError):
                raise TrainingFailed(
                    "trainer_invalid_result",
                    detail="result.json is not valid JSON",
                ) from None
            if not isinstance(parsed, Mapping):
                raise TrainingFailed(
                    "trainer_invalid_result",
                    detail="result.json must be a JSON object",
                )
            result_payload = dict(parsed)
        if losses:
            last_step = max(last_step, len(losses))
        return losses, last_step, result_payload

    def run(
        self,
        job: Mapping[str, Any],
        prepared: Mapping[str, Any],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> TrainResult:
        if self._is_cancelled():
            raise TrainingCancelled("cancelled before trainer start")
        tokens = self._command_tokens()
        job_id = str(job.get("id"))
        run_dir = _resolve_under_root(
            self.data_root,
            prepared.get("run_dir") or self._run_dir(job_id),
            field_name="trainer run directory",
        )
        checkpoint_dir = _resolve_under_root(
            run_dir, self.config.checkpoint_subdir, field_name="checkpoint subdir"
        )
        output_dir = _resolve_under_root(
            run_dir, self.config.output_subdir, field_name="output subdir"
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        config = dict(prepared.get("config") or job.get("config") or {})
        default_steps = int(config.get("steps") or 0) if isinstance(config, dict) else 0
        manifest_path = Path(
            str(prepared.get("manifest_path") or (run_dir / "manifest.json"))
        )
        env_lock_path = Path(
            str(prepared.get("env_lock_path") or (run_dir / "env.lock"))
        )
        resume_from = job.get("latest_checkpoint") or prepared.get("resume_from")
        request = {
            "job_id": job_id,
            "dataset_id": job.get("dataset_id"),
            "skill_type": job.get("skill_type"),
            "skill_name": job.get("skill_name"),
            "base_model": job.get("base_model"),
            "base_checkpoint": job.get("base_checkpoint"),
            "config": config,
            "manifest_hash": prepared.get("manifest_hash") or job.get("manifest_hash"),
            "manifest_path": str(manifest_path),
            "data_root": str(Path(self.data_root).expanduser().resolve()),
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            "checkpoint_dir": str(checkpoint_dir),
            "env_lock_path": str(env_lock_path),
            "resume_from": resume_from,
        }
        request_path = run_dir / "request.json"
        request_bytes = (
            json.dumps(request, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf8")
        request_path.write_bytes(request_bytes)
        substitutions: dict[str, Any] = {
            "job_id": job_id,
            "dataset_id": job.get("dataset_id") or "",
            "skill_type": job.get("skill_type") or "",
            "skill_name": job.get("skill_name") or "",
            "base_model": job.get("base_model") or "",
            "base_checkpoint": job.get("base_checkpoint") or "",
            "manifest_path": str(manifest_path),
            "manifest_hash": prepared.get("manifest_hash") or job.get("manifest_hash") or "",
            "request_json": str(request_path),
            "config_path": str(request_path),
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            "checkpoint_dir": str(checkpoint_dir),
            "env_lock_path": str(env_lock_path),
            "resume_from": resume_from or "",
            "steps": config.get("steps", ""),
            "rank": config.get("rank", ""),
            "alpha": config.get("alpha", ""),
            "lr": config.get("lr", ""),
            "batch": config.get("batch", config.get("batch_size", "")),
            "seed": config.get("seed", ""),
        }
        argv = _substitute(tokens, substitutions)
        env = build_env(self.data_root)
        env.update(
            {
                "TELA_TRAINING_ADAPTER": "command",
                "TELA_TRAINER_JOB_ID": job_id,
                "TELA_TRAINER_RUN_DIR": str(run_dir),
                "TELA_TRAINER_OUTPUT_DIR": str(output_dir),
                "TELA_TRAINER_CHECKPOINT_DIR": str(checkpoint_dir),
                "TELA_TRAINER_REQUEST_JSON": str(request_path),
                "TELA_TRAINER_MANIFEST_PATH": str(manifest_path),
                "TELA_TRAINER_ENV_LOCK_PATH": str(env_lock_path),
                "TELA_TRAINER_DATA_ROOT": str(
                    Path(self.data_root).expanduser().resolve()
                ),
            }
        )
        if resume_from:
            env["TELA_TRAINER_RESUME_FROM"] = str(resume_from)
        try:
            result = self._runner(
                argv,
                stdin_data=request_bytes if self.config.use_stdin else None,
                env=env,
                cwd=run_dir,
                timeout=self.config.timeout,
                cancel=self._cancel,
            )
        except FileNotFoundError:
            raise TrainingFailed(
                "trainer_not_configured",
                detail="trainer executable was not found",
            ) from None
        except (TimeoutError, subprocess.TimeoutExpired):
            raise TrainingFailed(
                "trainer_timeout",
                detail=f"trainer timed out after {self.config.timeout:.1f}s",
            ) from None
        except OSError as exc:
            raise TrainingFailed(
                "trainer_execution_failed",
                detail=f"trainer could not start ({type(exc).__name__})",
            ) from None
        stdout = str(_attr(result, "stdout", "") or "")
        stderr = str(_attr(result, "stderr", "") or "")
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, run_dir / "stdout.log"),
            stdout[:2_000_000],
        )
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, run_dir / "stderr.log"),
            stderr[:2_000_000],
        )
        checkpoint_count = 0

        def _emit_counted(kind: str, payload: Mapping[str, Any]) -> None:
            nonlocal checkpoint_count
            if kind == "checkpoint":
                checkpoint_count += 1
            emit(kind, dict(payload or {}))

        losses, last_step, result_payload = self._parse_events(
            stdout=stdout,
            stderr=stderr,
            run_dir=run_dir,
            default_steps=default_steps,
            emit=_emit_counted,
            checkpoint_dir=checkpoint_dir,
        )
        if bool(_attr(result, "timed_out", False)):
            raise TrainingFailed(
                "trainer_timeout",
                detail=f"trainer timed out after {self.config.timeout:.1f}s",
                step=last_step or None,
            )
        if bool(_attr(result, "cancelled", False)) or self._is_cancelled():
            raise TrainingCancelled("trainer cancelled")
        returncode = _attr(result, "returncode", None)
        if returncode != 0:
            raise TrainingFailed(
                "trainer_failed",
                detail=(
                    f"trainer exited with {returncode}"
                    + (f": {_tail(stderr)}" if stderr.strip() else "")
                ),
                step=last_step or None,
            )
        # Validate/find output artifact.
        artifact_declared: Mapping[str, Any] = {}
        if isinstance(result_payload, Mapping):
            declared = result_payload.get("artifact")
            if isinstance(declared, Mapping):
                artifact_declared = declared
        raw_artifact = (
            artifact_declared.get("path")
            or (result_payload.get("artifact_path") if isinstance(result_payload, Mapping) else None)
        )
        if raw_artifact:
            candidate = Path(str(raw_artifact)).expanduser()
            if candidate.is_absolute():
                artifact_path = candidate.resolve()
            else:
                first = (Path(self.data_root) / candidate).resolve()
                second = (run_dir / candidate).resolve()
                artifact_path = first if first.exists() else second
        else:
            artifact_path = _resolve_under_root(
                output_dir, self.config.output_file, field_name="trainer output file"
            )
        root = Path(self.data_root).expanduser().resolve()
        if artifact_path.drive.upper() == "C:" or not artifact_path.is_relative_to(root):
            raise TrainingFailed(
                "invalid_artifact_path",
                detail="trainer artifact path escapes data_root",
            )
        if not artifact_path.is_file():
            raise TrainingFailed(
                "artifact_missing",
                detail="trainer succeeded but did not create the expected model file",
                step=last_step or None,
            )
        artifact_size = artifact_path.stat().st_size
        if artifact_size <= 0:
            raise TrainingFailed(
                "artifact_empty",
                detail="trainer model file is empty",
                step=last_step or None,
            )
        artifact_sha = _hash_file(artifact_path)
        declared_sha = None
        if isinstance(result_payload, Mapping):
            declared_sha = result_payload.get("model_sha256") or result_payload.get(
                "sha256"
            )
        declared_sha = declared_sha or artifact_declared.get("model_sha256") or artifact_declared.get("sha256")
        if declared_sha and str(declared_sha).lower() != artifact_sha:
            raise TrainingFailed(
                "artifact_sha_mismatch",
                detail="trainer reported sha256 does not match the model file",
                step=last_step or None,
            )
        metrics: dict[str, Any] = {}
        if isinstance(result_payload, Mapping):
            raw_metrics = result_payload.get("metrics")
            if isinstance(raw_metrics, Mapping):
                metrics.update(dict(raw_metrics))
        if losses:
            metrics.setdefault("final_loss", round(losses[-1], 6))
            metrics.setdefault("train_loss", [round(item, 6) for item in losses])
        if last_step:
            metrics.setdefault("steps", last_step)
        metrics.setdefault("configured_steps", default_steps)
        metrics["simulated"] = False
        metrics["trainer_mode"] = "command"
        metrics["checkpoint_count"] = checkpoint_count
        artifact = {
            "kind": "lora",
            "path": _relative_to_root(self.data_root, artifact_path),
            "size_bytes": artifact_size,
            "model_sha256": artifact_sha,
            "sha256": artifact_sha,
            "placeholder": False,
            "trainer": self.name,
        }
        env_lock = dict(prepared.get("env_lock") or {})
        env_lock.setdefault("manifest_hash", prepared.get("manifest_hash"))
        env_lock.setdefault("manifest_path", prepared.get("manifest_rel"))
        env_lock["artifact_sha256"] = artifact_sha
        env_lock["finished_at"] = now_iso()
        try:
            atomic_write_text(
                self.data_root,
                _relative_to_root(self.data_root, env_lock_path),
                json.dumps(env_lock, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            )
        except Exception:
            pass
        return TrainResult(
            status="succeeded",
            metrics=metrics,
            model_sha256=artifact_sha,
            env_lock=env_lock,
            artifact=artifact,
            checkpoint_count=checkpoint_count,
        )

    def resume(
        self,
        job: Mapping[str, Any],
        prepared: Mapping[str, Any],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> TrainResult:
        resumed = dict(prepared)
        if job.get("latest_checkpoint") and not resumed.get("resume_from"):
            resumed["resume_from"] = job.get("latest_checkpoint")
        return self.run(job, resumed, emit)

    def export(
        self,
        job: Mapping[str, Any],
        prepared: Mapping[str, Any],
        result: TrainResult | None = None,
    ) -> dict[str, Any]:
        """Export metadata hook (no model weights; caller still needs approval)."""

        return {
            "trainer": self.name,
            "trainer_version": self.version,
            "job_id": str(job.get("id") or ""),
            "manifest_hash": prepared.get("manifest_hash") or job.get("manifest_hash"),
            "env_lock": redact(dict(prepared.get("env_lock") or self.env_lock())),
            "artifact": dict(result.artifact) if result is not None else {},
            "model_sha256": result.model_sha256 if result is not None else None,
            "contains_model_weights": False,
            "placeholder": False,
        }


# ---------------------------------------------------------------------------
# Command evaluator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvaluatorCommandConfig:
    command_raw: str | None
    workdir: str
    timeout: float
    data_root: Path
    use_stdin: bool
    name: str
    version: str


def load_evaluator_config(
    settings: Settings | None = None,
    *,
    data_root: str | os.PathLike[str] | None = None,
) -> EvaluatorCommandConfig:
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    return EvaluatorCommandConfig(
        command_raw=adapter_setting(settings, "TELA_EVALUATOR_CMD"),
        workdir=adapter_setting(settings, "TELA_EVALUATOR_WORKDIR", "training/evals/runs")
        or "training/evals/runs",
        timeout=adapter_float(
            settings,
            "TELA_EVALUATOR_TIMEOUT",
            300.0,
            minimum=0.1,
            maximum=86400.0,
        ),
        data_root=root,
        use_stdin=adapter_flag(settings, "TELA_EVALUATOR_CMD_STDIN", True),
        name=adapter_setting(settings, "TELA_EVALUATOR_NAME", "command-evaluator")
        or "command-evaluator",
        version=adapter_setting(settings, "TELA_EVALUATOR_VERSION", "command")
        or "command",
    )


class CommandEvaluatorAdapter:
    def __init__(
        self,
        config: EvaluatorCommandConfig | None = None,
        *,
        settings: Settings | None = None,
        data_root: str | os.PathLike[str] | None = None,
        command: str | list[str] | None = None,
        timeout: float | None = None,
        runner: TrainingRunner | None = None,
        cancel: Any = None,
    ):
        if config is None:
            config = load_evaluator_config(settings, data_root=data_root)
        overrides: dict[str, Any] = {}
        if command is not None:
            overrides["command_raw"] = _encode_command(command)
        if timeout is not None:
            overrides["timeout"] = float(timeout)
        if data_root is not None:
            overrides["data_root"] = Path(data_root)
        if overrides:
            config = replace(config, **overrides)
        self.config = config
        self.name = config.name
        self.version = config.version
        self.data_root = config.data_root
        self._runner = runner or _default_runner
        self._cancel = cancel

    def evaluate(
        self, job: Mapping[str, Any], request: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw = self.config.command_raw
        if raw is None or not raw.strip():
            raise TrainingFailed(
                "evaluator_not_configured",
                detail="TELA_EVALUATOR_CMD is not configured",
            )
        tokens = _tokenize_command(raw, code="evaluator_not_configured")
        workroot = _resolve_under_root(
            self.data_root, self.config.workdir, field_name="TELA_EVALUATOR_WORKDIR"
        )
        run_dir = _resolve_under_root(
            workroot, "eval_" + uuid4().hex, field_name="evaluator run directory"
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        out_path = run_dir / "metrics.json"
        request_path = run_dir / "request.json"
        artifact = _job_artifact(job)
        data_root_str = str(Path(self.data_root).expanduser().resolve())
        eval_payload = {
            "job_id": job.get("id"),
            "skill_id": request.get("skill_id"),
            "model_sha256": job.get("model_sha256"),
            "skill_type": job.get("skill_type"),
            "base_model": job.get("base_model"),
            "base_checkpoint": job.get("base_checkpoint"),
            "dataset_id": job.get("dataset_id"),
            "artifact": artifact or None,
            "artifact_path": artifact.get("path"),
            "artifact_sha256": artifact.get("model_sha256") or artifact.get("sha256"),
            "data_root": data_root_str,
            "eval_set": list(request.get("eval_set") or []),
            "sample_pairs": list(request.get("sample_pairs") or []),
            "samples_manifest": request.get("samples_manifest")
            or os.environ.get("TELA_EVALUATOR_SAMPLES_MANIFEST"),
            "sample_count": request.get("sample_count"),
            "seed": request.get("seed") or DEFAULT_EVAL_SEED,
            "eval_set_hash": request.get("eval_set_hash"),
            "baseline_metrics": request.get("baseline_metrics"),
            "trigger_word": request.get("trigger_word"),
            "out_path": str(out_path),
        }
        request_bytes = (
            json.dumps(eval_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf8")
        request_path.write_bytes(request_bytes)
        substitutions = {
            "job_id": job.get("id") or "",
            "skill_id": request.get("skill_id") or "",
            "seed": eval_payload["seed"],
            "eval_set_hash": request.get("eval_set_hash") or "",
            "model_sha256": job.get("model_sha256") or "",
            "artifact_path": artifact.get("path") or "",
            "data_root": data_root_str,
            "trigger_word": request.get("trigger_word") or "",
            "request_json": str(request_path),
            "out_path": str(out_path),
            "output_path": str(out_path),
            "run_dir": str(run_dir),
        }
        argv = _substitute(tokens, substitutions, code="evaluator_not_configured")
        env = build_env(self.data_root)
        env.update(
            {
                "TELA_EVALUATOR_JOB_ID": str(job.get("id") or ""),
                "TELA_EVALUATOR_RUN_DIR": str(run_dir),
                "TELA_EVALUATOR_OUT_PATH": str(out_path),
                "TELA_EVALUATOR_REQUEST_JSON": str(request_path),
                "TELA_EVALUATOR_SEED": str(eval_payload["seed"]),
                "TELA_EVALUATOR_DATA_ROOT": data_root_str,
                "TELA_EVALUATOR_ARTIFACT_PATH": str(artifact.get("path") or ""),
            }
        )
        try:
            result = self._runner(
                argv,
                stdin_data=request_bytes if self.config.use_stdin else None,
                env=env,
                cwd=run_dir,
                timeout=self.config.timeout,
                cancel=self._cancel,
            )
        except FileNotFoundError:
            raise TrainingFailed(
                "evaluator_not_configured",
                detail="evaluator executable was not found",
            ) from None
        except (TimeoutError, subprocess.TimeoutExpired):
            raise TrainingFailed(
                "evaluator_timeout",
                detail=f"evaluator timed out after {self.config.timeout:.1f}s",
            ) from None
        except OSError as exc:
            raise TrainingFailed(
                "evaluator_execution_failed",
                detail=f"evaluator could not start ({type(exc).__name__})",
            ) from None
        stdout = str(_attr(result, "stdout", "") or "")
        stderr = str(_attr(result, "stderr", "") or "")
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, run_dir / "stdout.log"),
            stdout[:1_000_000],
        )
        atomic_write_text(
            self.data_root,
            _relative_to_root(self.data_root, run_dir / "stderr.log"),
            stderr[:1_000_000],
        )
        if bool(_attr(result, "timed_out", False)):
            raise TrainingFailed(
                "evaluator_timeout",
                detail=f"evaluator timed out after {self.config.timeout:.1f}s",
            )
        if bool(_attr(result, "cancelled", False)):
            raise TrainingCancelled("evaluator cancelled")
        returncode = _attr(result, "returncode", None)
        if returncode != 0:
            raise TrainingFailed(
                "evaluator_failed",
                detail=(
                    f"evaluator exited with {returncode}"
                    + (f": {_tail(stderr)}" if stderr.strip() else "")
                ),
            )
        raw_output: Any = None
        if out_path.is_file():
            try:
                raw_output = json.loads(out_path.read_text(encoding="utf8"))
            except (ValueError, OSError):
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="evaluator metrics JSON file is invalid",
                ) from None
        else:
            text = stdout.strip()
            if text:
                try:
                    raw_output = json.loads(text)
                except ValueError:
                    start = text.find("{")
                    end = text.rfind("}")
                    if start >= 0 and end > start:
                        try:
                            raw_output = json.loads(text[start : end + 1])
                        except ValueError:
                            raw_output = None
            if raw_output is None:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="evaluator did not produce JSON metrics",
                )
        if not isinstance(raw_output, Mapping):
            raise TrainingFailed(
                "evaluator_invalid_output",
                detail="evaluator metrics must be a JSON object",
            )
        nested = raw_output.get("metrics")
        source = dict(nested) if isinstance(nested, Mapping) else dict(raw_output)
        grade_raw = str(
            raw_output.get("score_grade") or raw_output.get("evaluation_grade") or ""
        ).strip().lower()
        details = raw_output.get("details")
        method = (
            str(details.get("method") or "").strip().lower()
            if isinstance(details, Mapping)
            else ""
        )
        structural_only = (
            bool(raw_output.get("structural_only"))
            or grade_raw in ("structural", "structural_smoke", "structural_smoke_v1")
            or method.startswith("structural")
        )
        if structural_only:
            structural_scores: dict[str, float] = {}
            for key, value in source.items():
                name = str(key)
                if not name.startswith("structural_"):
                    continue
                structural_scores[name] = _finite_metric(name, value)
            if not structural_scores:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="structural evaluator metrics missing structural_* keys",
                )
            allow_override = _env_flag("TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE")
            override_scores: dict[str, float] = {}
            if allow_override:
                proxy_raw = raw_output.get("proxy_quality_scores")
                proxy_source = dict(proxy_raw) if isinstance(proxy_raw, Mapping) else {}
                if not proxy_source:
                    raise TrainingFailed(
                        "evaluator_invalid_output",
                        detail="structural evaluator proxy_quality_scores missing",
                    )
                for key in _SCORE_KEYS:
                    if key not in proxy_source:
                        raise TrainingFailed(
                            "evaluator_invalid_output",
                            detail=f"structural evaluator proxy metric {key} missing",
                        )
                    override_scores[key] = _finite_metric(key, proxy_source[key])
            return {
                "metrics": override_scores,
                "structural_metrics": structural_scores,
                "evaluation_grade": "structural",
                "quality_judgement": False,
                "structural_only": True,
                "structural_promote_override": allow_override,
                "sample_count": request.get("sample_count"),
                "seed": request.get("seed"),
                "eval_set_hash": request.get("eval_set_hash"),
                "ab_blind_review_required": True,
                "ab_blind_review_completed": False,
                "self_evaluated": False,
                "evaluator": {
                    "name": self.name,
                    "version": self.version,
                    "independent": True,
                    "self_evaluated": False,
                    "command": True,
                    "evaluation_grade": "structural",
                    "quality_judgement": False,
                    "structural_only": True,
                    "structural_promote_override": allow_override,
                },
            }
        quality_grade_required = (
            grade_raw in ("quality", "quality_vlm", "quality_grade")
            or method.startswith("quality_")
        )
        quality_scores: dict[str, float] = {}
        quality_metadata: dict[str, Any] = {}
        for key, value in source.items():
            name = str(key)
            if not name.startswith("quality_") or name == "quality_judgement":
                continue
            if name in (
                "quality_sample_provenance",
                "quality_samples_manifest_sha256",
                "quality_image_sha256s",
            ):
                quality_metadata[name] = value
                continue
            quality_scores[name] = _finite_metric(name, value)
        if quality_grade_required and not quality_scores:
            raise TrainingFailed(
                "evaluator_invalid_output",
                detail=(
                    "quality grade requires quality_* metrics and paired_comparison "
                    "evidence (legacy score keys are not accepted for quality grade)"
                ),
            )
        if quality_scores:
            details_map = details if isinstance(details, Mapping) else {}
            paired_flag = raw_output.get("paired_comparison")
            paired_metric = quality_scores.get("quality_paired_comparison")
            if paired_metric != 1.0:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality evaluator requires paired_comparison=true",
                )
            if paired_flag is not True:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality evaluator requires paired_comparison=true "
                        "(base vs candidate paired samples)"
                    ),
                )
            if raw_output.get("quality_judgement") is False:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality evaluator reported quality_judgement=false",
                )
            missing_quality = [
                key
                for key in QUALITY_REQUIRED_METRIC_KEYS
                if key not in quality_scores
            ]
            if missing_quality:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality evaluator metrics missing required quality_* keys: "
                        + ", ".join(missing_quality)
                    ),
                )
            ratio_keys = (
                "quality_mean_score",
                "quality_base_mean_score",
                "quality_min_dimension_score",
                "quality_win_rate",
                "quality_strict_win_rate",
                "quality_order_consistency",
                *QUALITY_DIMENSION_KEYS,
            )
            for key in ratio_keys:
                if not 0.0 <= quality_scores[key] <= 1.0:
                    raise TrainingFailed(
                        "evaluator_invalid_output",
                        detail=f"quality metric {key} must be between 0 and 1",
                    )
            if not -1.0 <= quality_scores["quality_score_delta"] <= 1.0:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality metric quality_score_delta must be between -1 and 1",
                )
            for key in (
                "quality_paired_comparison",
                "quality_provenance_bound",
                "quality_bidirectional",
            ):
                if quality_scores[key] not in (0.0, 1.0):
                    raise TrainingFailed(
                        "evaluator_invalid_output",
                        detail=f"quality metric {key} must be 0 or 1",
                    )
            raw_sample_count = raw_output.get("sample_count")
            if raw_sample_count is None:
                raw_sample_count = source.get("sample_count")
            if raw_sample_count is None:
                raw_sample_count = quality_scores.get("quality_sample_count")
            try:
                sample_count = int(raw_sample_count)
            except (TypeError, ValueError):
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality evaluator sample_count must be an integer",
                ) from None
            metric_sample_count = quality_scores.get("quality_sample_count")
            if metric_sample_count is not None and int(metric_sample_count) != sample_count:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality evaluator sample_count does not match "
                        "quality_sample_count"
                    ),
                )
            integer_keys = [
                "quality_sample_count",
                "quality_candidate_wins",
                "quality_base_wins",
                "quality_ties",
                "quality_unique_image_count",
                "quality_inconsistent_pairs",
            ]
            for key in integer_keys:
                value = quality_scores[key]
                if value < 0 or not float(value).is_integer():
                    raise TrainingFailed(
                        "evaluator_invalid_output",
                        detail=f"quality metric {key} must be a non-negative integer",
                    )
            int_metrics = {key: int(quality_scores[key]) for key in integer_keys}
            wins = int_metrics["quality_candidate_wins"]
            losses = int_metrics["quality_base_wins"]
            ties = int_metrics["quality_ties"]
            if wins + losses + ties != sample_count:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality evaluator win/loss/tie counts do not add up to "
                        "sample_count"
                    ),
                )
            expected_win_rate = (wins + 0.5 * ties) / sample_count
            if abs(quality_scores["quality_win_rate"] - expected_win_rate) > 1e-3:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality_win_rate is inconsistent with win/loss/tie counts",
                )
            if (
                abs(
                    quality_scores["quality_strict_win_rate"]
                    - wins / sample_count
                )
                > 1e-3
            ):
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality_strict_win_rate is inconsistent with winner counts",
                )
            if int_metrics["quality_unique_image_count"] != 2 * sample_count:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality_unique_image_count must equal 2 * sample_count "
                        "(duplicate image content is not allowed)"
                    ),
                )
            if int_metrics["quality_inconsistent_pairs"] > sample_count:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality_inconsistent_pairs cannot exceed sample_count",
                )
            if (
                abs(
                    quality_scores["quality_score_delta"]
                    - (
                        quality_scores["quality_mean_score"]
                        - quality_scores["quality_base_mean_score"]
                    )
                )
                > 2e-3
            ):
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail="quality_score_delta is inconsistent with mean scores",
                )
            try:
                request_samples = load_quality_samples_for_validation(
                    self.data_root,
                    job.get("id"),
                    request,
                    artifact_sha256=job.get("model_sha256")
                    or artifact.get("model_sha256")
                    or artifact.get("sha256"),
                    env=os.environ,
                )
            except QualitySamplesError as exc:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=f"quality samples invalid: {exc}",
                ) from None
            if len(request_samples["samples"]) != sample_count:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality evaluator sample_count does not match validated "
                        "sample pairs"
                    ),
                )
            provenance_doc = raw_output.get("quality_provenance")
            if not isinstance(provenance_doc, Mapping):
                provenance_doc = details_map.get("quality_provenance")
            if not isinstance(provenance_doc, Mapping):
                provenance_doc = {}
            sample_provenance = provenance_doc.get("sample_provenance")
            if not isinstance(sample_provenance, str):
                sample_provenance = source.get(
                    "quality_sample_provenance",
                    quality_metadata.get("quality_sample_provenance"),
                )
            manifest_sha = provenance_doc.get("samples_manifest_sha256")
            if manifest_sha is None:
                manifest_sha = source.get(
                    "quality_samples_manifest_sha256",
                    quality_metadata.get("quality_samples_manifest_sha256"),
                )
            image_sha_list = provenance_doc.get("image_sha256s")
            if not isinstance(image_sha_list, list):
                image_sha_list = source.get(
                    "quality_image_sha256s",
                    quality_metadata.get("quality_image_sha256s"),
                )
            expected_provenance = request_samples["sample_provenance"]
            expected_manifest_sha = request_samples["samples_manifest_sha256"]
            expected_bound = (
                1.0 if request_samples["server_manifest"] else 0.0
            )
            if quality_scores["quality_provenance_bound"] != expected_bound:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality provenance bound does not match server-validated "
                        "sample provenance"
                    ),
                )
            if sample_provenance != expected_provenance:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality sample provenance does not match server-validated "
                        "sample source"
                    ),
                )
            if manifest_sha != expected_manifest_sha:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality samples_manifest_sha256 does not match validated "
                        "manifest"
                    ),
                )
            expected_images = [
                {
                    "id": item["id"],
                    "base_image_sha256": item["base_sha256"],
                    "candidate_image_sha256": item["candidate_sha256"],
                }
                for item in request_samples["samples"]
            ]
            normalized_output_images: list[dict[str, str]] = []
            if isinstance(image_sha_list, list):
                for entry in image_sha_list:
                    if not isinstance(entry, Mapping):
                        raise TrainingFailed(
                            "evaluator_invalid_output",
                            detail="quality_image_sha256s entries must be objects",
                        )
                    normalized_output_images.append(
                        {
                            "id": str(entry.get("id") or ""),
                            "base_image_sha256": str(
                                entry.get("base_image_sha256") or ""
                            ).lower(),
                            "candidate_image_sha256": str(
                                entry.get("candidate_image_sha256") or ""
                            ).lower(),
                        }
                    )
            if normalized_output_images != expected_images:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        "quality image sha256 evidence does not match validated "
                        "sample pairs"
                    ),
                )
            try:
                minimum_samples = quality_min_samples()
            except ValueError as exc:
                raise TrainingFailed(
                    "evaluator_not_configured", detail=str(exc)
                ) from None
            if sample_count < minimum_samples:
                raise TrainingFailed(
                    "evaluator_invalid_output",
                    detail=(
                        f"quality evaluator requires at least {minimum_samples} paired "
                        f"samples (got {sample_count}); set TELA_QUALITY_MIN_SAMPLES"
                    ),
                )
            vlm_judge = raw_output.get("vlm_judge")
            if not isinstance(vlm_judge, bool):
                vlm_judge = bool(details_map.get("vlm_judge", True))
            method = str(details_map.get("method") or "").strip()
            metrics: dict[str, Any] = dict(quality_scores)
            metrics.update(int_metrics)
            metrics["quality_sample_provenance"] = sample_provenance
            metrics["quality_samples_manifest_sha256"] = manifest_sha
            metrics["quality_image_sha256s"] = normalized_output_images
            return {
                "metrics": metrics,
                "evaluation_grade": "quality",
                "quality_judgement": True,
                "structural_only": False,
                "structural_promote_override": False,
                "paired_comparison": True,
                "sample_count": sample_count,
                "seed": request.get("seed"),
                "eval_set_hash": request.get("eval_set_hash"),
                "ab_blind_review_required": True,
                "ab_blind_review_completed": False,
                "self_evaluated": False,
                "quality_provenance": {
                    "sample_provenance": sample_provenance,
                    "samples_manifest_sha256": manifest_sha,
                    "samples_manifest_path": request_samples[
                        "samples_manifest_path"
                    ],
                    "image_sha256s": normalized_output_images,
                },
                "evaluator": {
                    "name": self.name,
                    "version": self.version,
                    "independent": True,
                    "self_evaluated": False,
                    "command": True,
                    "evaluation_grade": "quality",
                    "quality_judgement": True,
                    "structural_only": False,
                    "structural_promote_override": False,
                    "vlm_judge": vlm_judge,
                    "method": method or None,
                    "paired_comparison": True,
                    "minimum_samples": minimum_samples,
                    "sample_provenance": sample_provenance,
                },
            }
        if grade_raw not in ("", "legacy"):
            raise TrainingFailed(
                "evaluator_invalid_output",
                detail=f"unsupported evaluation grade {grade_raw!r}",
            )
        scores: dict[str, float] = {}
        for key in _SCORE_KEYS:
            if key not in source:
                continue
            scores[key] = _finite_metric(key, source.get(key))
        if not scores:
            raise TrainingFailed(
                "evaluator_invalid_output",
                detail="evaluator metrics missing required score keys",
            )
        legacy_override = _env_flag("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE")
        return {
            "metrics": scores,
            "evaluation_grade": "legacy",
            "quality_judgement": False,
            "structural_only": False,
            "structural_promote_override": False,
            "legacy_promote_override": legacy_override,
            "sample_count": request.get("sample_count"),
            "seed": request.get("seed"),
            "eval_set_hash": request.get("eval_set_hash"),
            "ab_blind_review_required": True,
            "ab_blind_review_completed": False,
            "self_evaluated": False,
            "evaluator": {
                "name": self.name,
                "version": self.version,
                "independent": True,
                "self_evaluated": False,
                "command": True,
                "evaluation_grade": "legacy",
                "quality_judgement": False,
                "structural_only": False,
                "legacy_promote_override": legacy_override,
            },
        }


# ---------------------------------------------------------------------------
# Command baker (tela quantize --lora)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BakerCommandConfig:
    tela_bin: str
    output_dir: str
    timeout: float
    data_root: Path
    dry_run: bool
    name: str
    version: str
    lora_strength: float = 1.0
    lora_mode: str = "fold"
    models_dir: str | None = None


def load_baker_config(
    settings: Settings | None = None,
    *,
    data_root: str | os.PathLike[str] | None = None,
) -> BakerCommandConfig:
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    tela_bin = (
        adapter_setting(settings, "TELA_TELA_BIN")
        or adapter_setting(settings, "TELA_DOCTOR_EXECUTABLE")
        or _DEFAULT_TELA_BIN
    )
    return BakerCommandConfig(
        tela_bin=tela_bin,
        output_dir=adapter_setting(settings, "TELA_BAKER_OUTPUT_DIR", "models/loras/baked")
        or "models/loras/baked",
        timeout=adapter_float(
            settings,
            "TELA_BAKER_TIMEOUT",
            3600.0,
            minimum=0.1,
            maximum=86400.0,
        ),
        data_root=root,
        dry_run=adapter_flag(settings, "TELA_BAKER_DRY_RUN", False),
        name=adapter_setting(settings, "TELA_BAKER_NAME", "command-tela-quantize")
        or "command-tela-quantize",
        version=adapter_setting(settings, "TELA_TELA_VERSION", "0.5.20-command")
        or "0.5.20-command",
        lora_strength=adapter_float(
            settings,
            "TELA_BAKER_LORA_STRENGTH",
            1.0,
            minimum=0.0,
            maximum=10.0,
        ),
        lora_mode=(
            adapter_setting(settings, "TELA_BAKER_LORA_MODE", "fold") or "fold"
        ).strip().lower(),
        models_dir=adapter_setting(settings, "TELA_BAKER_MODELS_DIR"),
    )


class CommandBakerAdapter:
    """Runs ``tela quantize --lora`` (or returns a dry-run plan)."""

    def __init__(
        self,
        config: BakerCommandConfig | None = None,
        *,
        settings: Settings | None = None,
        data_root: str | os.PathLike[str] | None = None,
        tela_bin: str | None = None,
        dry_run: bool | None = None,
        lora_strength: float | None = None,
        lora_mode: str | None = None,
        models_dir: str | None = None,
        runner: TrainingRunner | None = None,
        cancel: Any = None,
    ):
        if config is None:
            config = load_baker_config(settings, data_root=data_root)
        overrides: dict[str, Any] = {}
        if tela_bin is not None:
            overrides["tela_bin"] = tela_bin
        if dry_run is not None:
            overrides["dry_run"] = bool(dry_run)
        if data_root is not None:
            overrides["data_root"] = Path(data_root)
        if lora_strength is not None:
            overrides["lora_strength"] = float(lora_strength)
        if lora_mode is not None:
            overrides["lora_mode"] = str(lora_mode).strip().lower()
        if models_dir is not None:
            overrides["models_dir"] = models_dir
        if overrides:
            config = replace(config, **overrides)
        self.config = config
        self.name = config.name
        self.version = config.version
        self.data_root = config.data_root
        self._runner = runner or _default_runner
        self._cancel = cancel

    def _resolve_base_checkpoint(self, raw: str) -> Path:
        root = Path(self.data_root).expanduser().resolve()
        if _windows_drive_path(raw) and str(raw).strip()[:2].upper() == "C:":
            raise TrainingFailed(
                "invalid_path",
                detail="base_checkpoint must stay inside data_root",
            )
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            target = candidate.resolve()
            if target.drive.upper() == "C:" or not target.is_relative_to(root):
                raise TrainingFailed(
                    "invalid_path",
                    detail="base_checkpoint must stay inside data_root",
                )
            candidates = [target]
        else:
            direct = (root / candidate).resolve()
            if direct.drive.upper() == "C:" or not direct.is_relative_to(root):
                raise TrainingFailed(
                    "invalid_path",
                    detail="base_checkpoint must stay inside data_root",
                )
            candidates = [
                direct,
                (root / "models" / "h3" / "diffusion_models" / candidate).resolve(),
                (root / "models" / "h3" / candidate).resolve(),
                (root / "models" / candidate).resolve(),
                (root / "checkpoints" / candidate).resolve(),
                (root / "models" / "checkpoints" / candidate).resolve(),
            ]
        for path in candidates:
            if path.is_file():
                return path
        raise TrainingFailed(
            "base_checkpoint_missing",
            detail="base checkpoint file does not exist under data_root",
        )

    def _resolve_lora_path(self, raw: str) -> Path:
        root = Path(self.data_root).expanduser().resolve()
        if _windows_drive_path(raw) and str(raw).strip()[:2].upper() == "C:":
            raise TrainingFailed(
                "invalid_path",
                detail="lora_path must stay inside data_root",
            )
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            target = candidate.resolve()
            if target.drive.upper() == "C:" or not target.is_relative_to(root):
                raise TrainingFailed(
                    "invalid_path",
                    detail="lora_path must stay inside data_root",
                )
            candidates = [target]
        else:
            direct = (root / candidate).resolve()
            if direct.drive.upper() == "C:" or not direct.is_relative_to(root):
                raise TrainingFailed(
                    "invalid_path",
                    detail="lora_path must stay inside data_root",
                )
            candidates = [
                direct,
                (root / "models" / "loras" / candidate).resolve(),
                (root / "models" / candidate).resolve(),
                (root / "training" / candidate).resolve(),
            ]
        for path in candidates:
            if path.is_file():
                return path
        raise TrainingFailed(
            "lora_missing",
            detail="LoRA artifact file does not exist under data_root",
        )

    def _alias_path(
        self,
        path: Path,
        *,
        is_dir: bool,
        create_missing: bool = False,
    ) -> tuple[str, dict[str, Any] | None]:
        try:
            info = to_ascii_path_info(
                path,
                is_dir=is_dir,
                data_root=self.data_root,
                create_missing=create_missing,
            )
        except Exception:  # pragma: no cover - defensive; alias layer never raises
            return str(path), None
        record = info.to_dict()
        record.pop("source_abspath", None)
        if not info.aliased and not info.reason:
            return info.path, None
        return info.path, record

    def _models_dir_arg(self) -> tuple[str | None, dict[str, Any] | None]:
        raw = self.config.models_dir
        if not raw:
            return None, None
        models_path = _resolve_under_root(
            self.data_root, raw, field_name="TELA_BAKER_MODELS_DIR"
        )
        if not models_path.is_dir():
            raise TrainingFailed(
                "models_dir_missing",
                detail="TELA_BAKER_MODELS_DIR does not exist under data_root",
            )
        return self._alias_path(models_path, is_dir=True)

    def bail(self, code: str, detail: str) -> TrainingFailed:
        return TrainingFailed(code, detail=detail)

    def _check_base_compatibility(
        self, skill: Mapping[str, Any], base_path: Path
    ) -> None:
        base_model = str(skill.get("base_model") or "").lower()
        base_name = base_path.name.lower()
        base_model_is_qwen = "qwen" in base_model
        base_model_is_h3 = "h3" in base_model or "minimax" in base_model
        base_file_is_h3 = "h3" in base_name or "minimax" in base_name
        base_file_is_qwen = "qwen" in base_name
        if base_model_is_qwen and base_file_is_h3:
            raise TrainingFailed(
                "incompatible_base",
                detail=(
                    "tela quantize --lora folds H3 LoRAs into H3 checkpoints; "
                    "Qwen-Image LoRAs cannot be baked against an H3 base checkpoint"
                ),
            )
        if base_model_is_h3 and base_file_is_qwen:
            raise TrainingFailed(
                "incompatible_base",
                detail=(
                    "H3 skill base_model does not match a Qwen base checkpoint"
                ),
            )

    def bake(self, skill: Mapping[str, Any], request: Mapping[str, Any]) -> dict[str, Any]:
        quant = str(request.get("quant") or "int4").strip().lower()
        if not re.fullmatch(r"[a-z0-9]{1,16}", quant):
            raise TrainingFailed("invalid_quant", detail="quant must be alphanumeric")
        fmt = _BAKER_QUANT_FORMATS.get(quant)
        if fmt is None:
            raise TrainingFailed(
                "invalid_quant",
                detail="tela quantize --format supports only int4 or nvfp4",
            )
        lora_mode = self.config.lora_mode
        if lora_mode not in _BAKER_LORA_MODES:
            raise TrainingFailed(
                "invalid_lora_mode",
                detail="tela quantize --lora only supports :fold (TELA_BAKER_LORA_MODE must be fold)",
            )
        base_raw = str(
            request.get("base_checkpoint")
            or skill.get("base_model")
            or "unknown-base"
        )
        base_path = self._resolve_base_checkpoint(base_raw)
        self._check_base_compatibility(skill, base_path)
        lora_raw = (
            request.get("lora_path")
            or skill.get("lora_path")
            or skill.get("artifact_path")
            or ""
        )
        if not str(lora_raw).strip():
            raise TrainingFailed(
                "lora_missing",
                detail="skill has no LoRA artifact path; train a job first or pass lora_path",
            )
        lora_path = self._resolve_lora_path(str(lora_raw))
        if lora_path.stat().st_size <= 0:
            raise TrainingFailed(
                "lora_empty",
                detail="LoRA artifact file is empty",
            )
        lora_sha = _hash_file(lora_path)
        expected_lora_sha = str(skill.get("model_sha256") or "").strip().lower()
        if (
            re.fullmatch(r"[0-9a-f]{64}", expected_lora_sha)
            and expected_lora_sha != lora_sha
        ):
            raise TrainingFailed(
                "lora_sha_mismatch",
                detail="skill model_sha256 does not match the LoRA file on disk",
            )
        skill_id = safe_component(skill.get("id"), "skill_id")
        output_root = _resolve_under_root(
            self.data_root, self.config.output_dir, field_name="TELA_BAKER_OUTPUT_DIR"
        )
        output_dir = _resolve_under_root(
            output_root, skill_id, field_name="bake output directory"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = _resolve_under_root(
            output_dir, f"{quant}.safetensors", field_name="bake output path"
        )
        relative_output = _relative_to_root(self.data_root, output_path)
        alias_records: list[dict[str, Any]] = []
        base_arg, base_alias = self._alias_path(base_path, is_dir=False)
        if base_alias:
            alias_records.append({"role": "base_checkpoint", **base_alias})
        lora_arg_path, lora_alias = self._alias_path(lora_path, is_dir=False)
        if lora_alias:
            alias_records.append({"role": "lora", **lora_alias})
        output_dir_arg, out_dir_alias = self._alias_path(
            output_dir, is_dir=True, create_missing=True
        )
        if out_dir_alias:
            alias_records.append({"role": "output_dir", **out_dir_alias})
        out_arg = str(Path(output_dir_arg) / output_path.name)
        lora_spec = f"{lora_arg_path}:{self.config.lora_strength:g}:{lora_mode}"
        models_arg, models_alias = self._models_dir_arg()
        if models_alias:
            alias_records.append({"role": "models_dir", **models_alias})
        argv = [
            self.config.tela_bin,
            "quantize",
            "--in",
            base_arg,
            "-o",
            out_arg,
            "--format",
            fmt,
            "--lora",
            lora_spec,
        ]
        if models_arg:
            argv.extend(["--models", models_arg])
        bake_id = "bake_" + uuid4().hex
        run_dir = _resolve_under_root(
            self.data_root,
            f"training/bakes/{bake_id.removeprefix('bake_')[:16]}",
            field_name="bake run directory",
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        request_payload = {
            "bake_id": bake_id,
            "skill_id": skill_id,
            "skill_name": skill.get("name"),
            "quant": quant,
            "base_checkpoint": base_raw,
            "base_checkpoint_path": _relative_to_root(self.data_root, base_path),
            "lora_path": _relative_to_root(self.data_root, lora_path),
            "lora_sha256": lora_sha,
            "lora_strength": self.config.lora_strength,
            "lora_mode": lora_mode,
            "output_path": relative_output,
            "command": argv,
            "dry_run": bool(self.config.dry_run),
        }
        (run_dir / "request.json").write_text(
            json.dumps(request_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf8",
            newline="\n",
        )
        metadata: dict[str, Any] = {
            "method": "dry_run_plan" if self.config.dry_run else "tela_quantize_lora_command",
            "skill_id": skill_id,
            "semver": skill.get("semver"),
            "trigger_word": skill.get("trigger_word"),
            "real_model_modified": False,
            "dry_run": bool(self.config.dry_run),
            "base_checkpoint_path": _relative_to_root(self.data_root, base_path),
            "lora_path": _relative_to_root(self.data_root, lora_path),
            "lora_sha256": lora_sha,
            "format": fmt,
            "run_dir": _relative_to_root(self.data_root, run_dir),
        }
        if alias_records:
            metadata["path_aliasing"] = alias_records
        if self.config.dry_run:
            return {
                "kind": "bake_plan",
                "quant": quant,
                "base_checkpoint": base_raw,
                "lora_sha256": lora_sha,
                "model_sha256": None,
                "path": relative_output,
                "checkpoint_path": relative_output,
                "command": argv,
                "engine": "tela",
                "engine_version": self.config.version,
                "placeholder": False,
                "planned": True,
                "size_bytes": 0,
                "metadata": metadata,
            }
        env = build_env(self.data_root)
        env.update(
            {
                "TELA_BAKER_QUANT": quant,
                "TELA_BAKER_FORMAT": fmt,
                "TELA_BAKER_SKILL_ID": skill_id,
                "TELA_BAKER_BASE": str(base_path),
                "TELA_BAKER_LORA": str(lora_path),
                "TELA_BAKER_OUTPUT": str(output_path),
                "TELA_BAKER_RUN_DIR": str(run_dir),
            }
        )
        try:
            result = self._runner(
                argv,
                stdin_data=None,
                env=env,
                cwd=Path(self.data_root).expanduser().resolve(),
                timeout=self.config.timeout,
                cancel=self._cancel,
            )
        except FileNotFoundError:
            raise TrainingFailed(
                "baker_not_configured",
                detail="tela executable was not found (set TELA_TELA_BIN)",
            ) from None
        except (TimeoutError, subprocess.TimeoutExpired):
            raise TrainingFailed(
                "baker_timeout",
                detail=f"tela quantize timed out after {self.config.timeout:.1f}s",
            ) from None
        except OSError as exc:
            raise TrainingFailed(
                "baker_execution_failed",
                detail=f"tela quantize could not start ({type(exc).__name__})",
            ) from None
        stdout = str(_attr(result, "stdout", "") or "")
        stderr = str(_attr(result, "stderr", "") or "")
        (run_dir / "stdout.log").write_text(stdout[:1_000_000], encoding="utf8", newline="\n")
        (run_dir / "stderr.log").write_text(stderr[:1_000_000], encoding="utf8", newline="\n")
        metadata["stdout_log"] = f"{metadata['run_dir']}/stdout.log"
        metadata["stderr_log"] = f"{metadata['run_dir']}/stderr.log"
        if bool(_attr(result, "timed_out", False)):
            raise TrainingFailed(
                "baker_timeout",
                detail=f"tela quantize timed out after {self.config.timeout:.1f}s",
            )
        if bool(_attr(result, "cancelled", False)):
            raise TrainingCancelled("tela quantize cancelled")
        returncode = _attr(result, "returncode", None)
        if returncode != 0:
            raise TrainingFailed(
                "baker_failed",
                detail=(
                    f"tela quantize exited with {returncode}"
                    + (f": {_tail(stderr)}" if stderr.strip() else "")
                ),
            )
        if not output_path.is_file():
            raise TrainingFailed(
                "bake_output_missing",
                detail="tela quantize succeeded but did not create the baked checkpoint",
            )
        size = output_path.stat().st_size
        if size <= 0:
            raise TrainingFailed("bake_output_empty", detail="baked checkpoint file is empty")
        baked_sha = _hash_file(output_path)
        metadata["real_model_modified"] = True
        metadata["size_bytes"] = size
        return {
            "kind": "baked_checkpoint",
            "quant": quant,
            "base_checkpoint": base_raw,
            "lora_sha256": lora_sha,
            "model_sha256": baked_sha,
            "path": relative_output,
            "checkpoint_path": relative_output,
            "command": argv,
            "engine": "tela",
            "engine_version": self.config.version,
            "placeholder": False,
            "planned": False,
            "size_bytes": size,
            "metadata": metadata,
        }


# ---------------------------------------------------------------------------
# Core GPU lease adapter + factory
# ---------------------------------------------------------------------------


class CoreTrainingGpuLeaseClient:
    """Exclusive training lease hook backed by the shared core GpuLeaseManager."""

    def __init__(self, manager: GpuLeaseManager | None = None):
        self.manager = manager or GpuLeaseManager()
        self.history: list[dict[str, Any]] = []

    def acquire(
        self, job_id: str, *, vram_mb: int = 80000, mode: str = "exclusive"
    ) -> dict[str, Any]:
        request = GpuLeaseRequest(
            job_type="training",
            target=str(job_id),
            vram_mb=int(vram_mb),
            mode="exclusive",
            preemptible=False,
        )
        try:
            grant = self.manager.acquire(request)
        except Error as exc:
            raise TrainingFailed(
                exc.code or "gpu_busy",
                detail=f"training GPU lease denied: {exc.code}",
            ) from None
        record = {
            "id": "glease_" + hashlib.sha256(grant.lease_token.encode()).hexdigest()[:16],
            "lease_token": grant.lease_token,
            "job_id": str(job_id),
            "vram_mb": int(vram_mb),
            "mode": "exclusive",
            "state": "active",
        }
        self.history.append({"event": "acquire", **record})
        return dict(record)

    def release(self, token: str) -> bool:
        released = token in self.manager.active
        try:
            self.manager.release(token)
        except Exception:
            released = False
        self.history.append({"event": "release", "lease_token": token, "released": released})
        return released


def resolve_training_modes(settings: Settings | None = None) -> dict[str, str]:
    global_mode = adapter_mode(
        settings, "training_adapter", "TELA_TRAINING_ADAPTER", "mock"
    )
    if global_mode not in _TRAINING_MODES:
        raise ValueError(
            f"invalid TELA_TRAINING_ADAPTER={global_mode!r}; "
            f"expected one of {', '.join(_TRAINING_MODES)}"
        )
    modes = {"training": global_mode}
    for component, field_name, env in (
        ("trainer", "trainer_adapter", "TELA_TRAINER_ADAPTER"),
        ("evaluator", "evaluator_adapter", "TELA_EVALUATOR_ADAPTER"),
        ("baker", "baker_adapter", "TELA_BAKER_ADAPTER"),
    ):
        mode = adapter_mode(settings, field_name, env, global_mode)
        if mode not in _TRAINING_MODES:
            raise ValueError(
                f"invalid {env}={mode!r}; expected one of {', '.join(_TRAINING_MODES)}"
            )
        modes[component] = mode
    return modes


def build_training_adapters(
    settings: Settings | None = None,
    *,
    app: Any = None,
    runner: TrainingRunner | None = None,
    cancel: Any = None,
    env_lock_provider: Callable[[], Mapping[str, Any]] | None = None,
    gpu_lease: Any = None,
) -> TrainingAdapters:
    modes = resolve_training_modes(settings)
    if modes["trainer"] == "command":
        trainer: Any = CommandTrainerAdapter(
            settings=settings,
            runner=runner,
            cancel=cancel,
            env_lock_provider=env_lock_provider,
        )
    else:
        trainer = FakeTrainer()
    if modes["evaluator"] == "command":
        evaluator: Any = CommandEvaluatorAdapter(
            settings=settings, runner=runner, cancel=cancel
        )
    else:
        evaluator = FakeEvaluator()
    if modes["baker"] == "command":
        baker: Any = CommandBakerAdapter(
            settings=settings, runner=runner, cancel=cancel
        )
    else:
        baker = FakeBaker()
    lease_mode = (
        adapter_mode(settings, "training_gpu_lease", "TELA_TRAINING_GPU_LEASE", "fake")
        if settings is not None
        else (os.getenv("TELA_TRAINING_GPU_LEASE", "fake").strip().lower() or "fake")
    )
    if gpu_lease is not None:
        lease_client = gpu_lease
    elif lease_mode == "core":
        manager = None
        if app is not None:
            generation = getattr(app.state, "generation", None)
            manager = getattr(generation, "gpu_manager", None)
        lease_client = CoreTrainingGpuLeaseClient(manager)
    elif lease_mode == "fake":
        lease_client = FakeGpuLeaseClient()
    else:
        raise ValueError(
            f"invalid TELA_TRAINING_GPU_LEASE={lease_mode!r}; expected core or fake"
        )
    return TrainingAdapters(
        source_lookup=FakeSourceLookup(),
        trainer=trainer,
        evaluator=evaluator,
        baker=baker,
        gpu_lease=lease_client,
    )


__all__ = [
    "BakerCommandConfig",
    "CommandBakerAdapter",
    "CommandEvaluatorAdapter",
    "CommandTrainerAdapter",
    "CoreTrainingGpuLeaseClient",
    "EvaluatorCommandConfig",
    "TrainerCommandConfig",
    "TrainingRunner",
    "build_training_adapters",
    "load_baker_config",
    "load_evaluator_config",
    "load_trainer_config",
    "resolve_training_modes",
]
