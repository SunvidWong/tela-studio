"""Tela adapters: HTTP (``tela serve``) and subprocess (``tela render``) skeleton.

Nothing here assumes the v0.1.0 three-endpoint surface is complete: ``GET /health``,
``POST /render`` and ``POST /free`` are kept as compatibility fallbacks, every other
capability (async, progress, cancel, 0.5.20 request schema) is reported ``unknown``
until M0 verifies it. Request field names below are *provisional* (M0 to confirm).
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import httpx

from .base import (
    AudioMode,
    CancelToken,
    CapabilityReport,
    EngineError,
    EngineRejected,
    EngineTimeout,
    EngineUnavailable,
    FreeResult,
    HealthReport,
    ProgressCallback,
    RenderResult,
    RenderSpec,
    Tri,
)

DEFAULT_URL = "http://127.0.0.1:8080"
DEFAULT_RENDER_TIMEOUT = 1800.0
DEFAULT_CONTROL_TIMEOUT = 10.0

# runner(["tela","doctor","--json"], timeout) -> parsed dict (or raises)
DoctorRunner = Callable[[float], Mapping[str, Any]]


def _map_http_error(resp: httpx.Response) -> EngineError:
    text = resp.text[:500]
    code = resp.status_code
    if code in (400, 404, 405, 409, 422):
        return EngineRejected(f"tela rejected request ({code}): {text}", code=f"http_{code}")
    if code in (401, 403):
        return EngineRejected(f"tela auth error ({code})", code=f"http_{code}")
    if code in (502, 503, 504):
        return EngineUnavailable(f"tela unavailable ({code}): {text}", code=f"http_{code}")
    lowered = text.lower()
    if code == 507 or "out of memory" in lowered or re.search(r"\boom\b", lowered):
        return EngineError(f"tela out of memory ({code}): {text}", code="oom")
    return EngineError(f"tela server error ({code}): {text}", code=f"http_{code}")


def _map_exception(exc: Exception) -> EngineError:
    if isinstance(exc, EngineError):
        return exc
    if isinstance(exc, httpx.TimeoutException):
        return EngineTimeout(f"tela request timed out: {exc}")
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return EngineUnavailable(f"tela unreachable: {exc}")
    if isinstance(exc, httpx.HTTPError):
        return EngineError(f"tela http error: {exc}", code="http_error")
    return EngineError(f"{type(exc).__name__}: {exc}", code="unexpected")


def _json_or_empty(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {"value": data}


def build_render_payload(spec: RenderSpec) -> dict[str, Any]:
    """Provisional ``POST /render`` body (field names unverified until M0)."""
    payload: dict[str, Any] = {
        "prompt": spec.prompt,
        "frames": spec.frames,
        "fps": spec.fps,
        "audio": spec.audio.value if spec.audio is not AudioMode.PATH else spec.audio_path,
    }
    if spec.refs:
        payload["ref"] = list(spec.refs)
    if spec.seed is not None:
        payload["seed"] = spec.seed
    if spec.lora:
        payload["lora"] = [{"name": n, "weight": w} for n, w in spec.lora]
    if spec.sampling:
        payload["sampling"] = dict(spec.sampling)
    if spec.checkpoint:
        payload["checkpoint"] = spec.checkpoint
    if spec.model:
        payload["model"] = spec.model
    if spec.output_dir:
        payload["output_dir"] = spec.output_dir
    if spec.output_name:
        payload["output_name"] = spec.output_name
    payload.update(dict(spec.extra))
    return payload


def _result_from_json(spec: RenderSpec, data: Mapping[str, Any], elapsed: float) -> RenderResult:
    path = data.get("output_path") or data.get("output") or data.get("path")
    if not path:
        return RenderResult(
            success=False,
            elapsed=elapsed,
            metadata=dict(data),
            error="tela response has no output path",
            error_code="bad_response",
        )
    frames = data.get("frames", spec.frames)
    duration = data.get("duration")
    if duration is None and isinstance(frames, int):
        duration = frames / spec.fps
    audio = data.get("audio_present", data.get("has_audio"))
    return RenderResult(
        success=True,
        output_path=str(path),
        frames=frames,
        duration=duration,
        audio_present=audio,
        elapsed=elapsed,
        metadata=dict(data),
        sidecar_path=data.get("sidecar_path"),
    )


class TelaAdapter:
    """HTTP adapter for ``tela serve``. Inject ``client`` (e.g. MockTransport) in tests."""

    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        *,
        name: str = "tela",
        client: httpx.Client | None = None,
        render_timeout: float = DEFAULT_RENDER_TIMEOUT,
        control_timeout: float = DEFAULT_CONTROL_TIMEOUT,
        doctor_runner: DoctorRunner | None = None,
    ) -> None:
        self.name = name
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.Client()
        self._render_timeout = render_timeout
        self._control_timeout = control_timeout
        self._doctor_runner = doctor_runner

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _url(self, path: str) -> str:
        return f"{self._base_url}{path}"

    # -- health / free ---------------------------------------------------
    def health(self) -> HealthReport:
        started = time.monotonic()
        try:
            resp = self._client.get(self._url("/health"), timeout=self._control_timeout)
        except Exception as exc:  # noqa: BLE001 - mapped to a report, never raised
            err = _map_exception(exc)
            return HealthReport(ok=False, status=err.code, error=str(err))
        latency = time.monotonic() - started
        if resp.status_code >= 400:
            err = _map_http_error(resp)
            return HealthReport(ok=False, status=err.code, error=str(err), latency=latency)
        data = _json_or_empty(resp)
        status = str(data.get("status", "ok"))
        return HealthReport(ok=status.lower() in ("ok", "healthy", "ready"), status=status, detail=data, latency=latency)

    def free(self) -> FreeResult:
        try:
            resp = self._client.post(self._url("/free"), timeout=self._control_timeout)
        except Exception as exc:  # noqa: BLE001
            return FreeResult(ok=False, error=str(_map_exception(exc)))
        if resp.status_code >= 400:
            return FreeResult(ok=False, error=str(_map_http_error(resp)))
        data = _json_or_empty(resp)
        freed = data.get("freed_mb")
        return FreeResult(ok=True, freed_mb=freed if isinstance(freed, int) else None)

    # -- probe -----------------------------------------------------------
    def probe(self) -> CapabilityReport:
        health = self.health()
        notes = ["render/free/health endpoints are the v0.1.0 fallback; 0.5.20 surface pending M0"]
        if not health.ok:
            return CapabilityReport(
                engine=self.name,
                notes=tuple(notes),
                error=health.error or f"health status {health.status}",
            )
        doctor: dict[str, Any] = {}
        if self._doctor_runner is not None:
            try:
                doctor = dict(self._doctor_runner(self._control_timeout * 3))
            except Exception as exc:  # noqa: BLE001
                notes.append(f"doctor --json failed: {exc}")
        else:
            notes.append("doctor --json not configured")

        version = doctor.get("version") or health.detail.get("version")
        features = {
            "http_render": Tri.UNKNOWN,
            "http_free": Tri.UNKNOWN,
            "audio_path": Tri.UNKNOWN,
            "sidecar": Tri.UNKNOWN,
        }
        for key, value in (doctor.get("features") or {}).items():
            features[key] = Tri.YES if value is True else Tri.NO if value is False else Tri.UNKNOWN
        caps = {c: _tri(doctor.get("capabilities", {}).get(c)) for c in ("async", "progress", "cancel")}
        return CapabilityReport(
            engine=self.name,
            version=str(version) if version else None,
            features=features,
            sync_render=Tri.UNKNOWN,
            async_render=caps["async"],
            progress=caps["progress"],
            cancel=caps["cancel"],
            doctor=doctor,
            verified=False,
            notes=tuple(notes),
        )

    # -- render ----------------------------------------------------------
    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult:
        # tela cancel/progress support is unknown until M0: only pre-flight cancel is honoured.
        if cancel is not None and cancel.cancelled:
            return RenderResult(success=False, error="cancelled", error_code="cancelled", retryable=False, cancelled=True)
        started = time.monotonic()
        try:
            resp = self._client.post(
                self._url("/render"), json=build_render_payload(spec), timeout=self._render_timeout
            )
        except Exception as exc:  # noqa: BLE001
            err = _map_exception(exc)
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(err),
                error_code=err.code,
                retryable=err.retryable,
            )
        elapsed = time.monotonic() - started
        if resp.status_code >= 400:
            err = _map_http_error(resp)
            return RenderResult(success=False, elapsed=elapsed, error=str(err), error_code=err.code, retryable=err.retryable)
        data = _json_or_empty(resp)
        if on_progress:
            on_progress(1.0, "done")
        return _result_from_json(spec, data, elapsed)


def _tri(value: Any) -> Tri:
    return Tri.YES if value is True else Tri.NO if value is False else Tri.UNKNOWN


# runner(args, env, timeout) -> (returncode, stdout, stderr)
CliRunner = Callable[[Sequence[str], Mapping[str, str], float], "tuple[int, str, str]"]


def default_cli_runner(args: Sequence[str], env: Mapping[str, str], timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(list(args), env=dict(env), capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise EngineTimeout(f"tela render timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise EngineUnavailable(f"tela executable not found: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


class TelaCliAdapter:
    """Skeleton for ``tela render`` via subprocess. Flag names UNVERIFIED (M0 on Windows)."""

    def __init__(
        self,
        *,
        name: str = "tela-cli",
        executable: str = "tela",
        env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_RENDER_TIMEOUT,
        runner: CliRunner = default_cli_runner,
    ) -> None:
        self.name = name
        self._exe = executable
        self._env = dict(env or {})
        self._timeout = timeout
        self._runner = runner

    def build_command(self, spec: RenderSpec) -> list[str]:
        out_dir = spec.output_dir or "."
        stem = spec.output_name or "render"
        cmd = [self._exe, "render", "--prompt", spec.prompt, "--frames", str(spec.frames), "--fps", str(spec.fps)]
        for ref in spec.refs:
            cmd += ["--ref", ref]
        if spec.seed is not None:
            cmd += ["--seed", str(spec.seed)]
        cmd += ["--audio", spec.audio_path if spec.audio is AudioMode.PATH else spec.audio.value]
        for lora, weight in spec.lora:
            cmd += ["--lora", f"{lora}:{weight}"]
        if spec.checkpoint:
            cmd += ["--checkpoint", spec.checkpoint]
        cmd += ["--output", str(Path(out_dir) / f"{stem}.mp4")]
        return cmd

    def probe(self) -> CapabilityReport:
        try:
            code, out, err = self._runner([self._exe, "doctor", "--json"], self._env, 30.0)
            doctor = json.loads(out) if code == 0 else {}
        except (EngineError, ValueError) as exc:
            return CapabilityReport(engine=self.name, error=str(exc), notes=("doctor --json failed",))
        if code != 0:
            return CapabilityReport(engine=self.name, error=f"doctor exited {code}: {err[:200]}")
        return CapabilityReport(
            engine=self.name,
            version=str(doctor.get("version")) if doctor.get("version") else None,
            sync_render=Tri.YES,
            async_render=Tri.NO,
            progress=Tri.UNKNOWN,
            cancel=Tri.UNKNOWN,
            doctor=doctor,
            notes=("CLI flags unverified until M0",),
        )

    def health(self) -> HealthReport:
        try:
            code, out, err = self._runner([self._exe, "doctor", "--json"], self._env, 30.0)
        except EngineError as exc:
            return HealthReport(ok=False, status=exc.code, error=str(exc))
        return HealthReport(ok=code == 0, status="ok" if code == 0 else "error", error=None if code == 0 else err[:200])

    def free(self) -> FreeResult:
        return FreeResult(ok=True, freed_mb=None)  # subprocess exits release VRAM

    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult:
        if cancel is not None and cancel.cancelled:
            return RenderResult(success=False, error="cancelled", error_code="cancelled", retryable=False, cancelled=True)
        started = time.monotonic()
        cmd = self.build_command(spec)
        try:
            code, out, err = self._runner(cmd, self._env, self._timeout)
        except EngineError as exc:
            return RenderResult(
                success=False, elapsed=time.monotonic() - started, error=str(exc), error_code=exc.code, retryable=exc.retryable
            )
        elapsed = time.monotonic() - started
        if code != 0:
            return RenderResult(
                success=False, elapsed=elapsed, error=f"tela render exited {code}: {err[:300]}", error_code="exit_nonzero"
            )
        output = cmd[cmd.index("--output") + 1]
        return RenderResult(
            success=True,
            output_path=output,
            frames=spec.frames,
            duration=spec.duration,
            elapsed=elapsed,
            metadata={"stdout": out[-500:]},
        )
