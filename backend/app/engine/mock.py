"""Deterministic MockEngine for scheduler / API tests (no GPU, no network)."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .base import (
    AudioMode,
    CancelToken,
    CapabilityReport,
    FreeResult,
    HealthReport,
    ProgressCallback,
    RenderResult,
    RenderSpec,
    Tri,
)
from .refs import summarize_ref, summarize_sampling

# fail_on(spec, attempt_number) -> error message or None
FailPolicy = Callable[[RenderSpec, int], "str | None"]
STEPS = 10


class MockEngine:
    def __init__(
        self,
        name: str = "mock",
        *,
        output_root: str | Path | None = None,
        render_seconds: float = 0.0,
        estimated_seconds: float = 60.0,
        fail_first: int = 0,
        fail_on: FailPolicy | None = None,
        fail_retryable: bool = True,
        write_files: bool = True,
        sleeper: Callable[[float], None] | None = None,
        version: str = "mock-1.0",
    ) -> None:
        self.name = name
        self.output_root = Path(output_root) if output_root else None
        self.render_seconds = render_seconds
        self.estimated_seconds = estimated_seconds
        self._fail_first = fail_first
        self._fail_on = fail_on
        self._fail_retryable = fail_retryable
        self._write_files = write_files
        self._sleeper = sleeper
        self.version = version
        self._lock = threading.Lock()
        self.render_calls = 0
        self.free_calls = 0
        self.healthy = True
        self.specs: list[RenderSpec] = []

    # -- adapter surface -------------------------------------------------
    def estimate(self, spec: RenderSpec) -> float:
        """Deterministic ETA: scales with frame count (294 frames == estimated_seconds)."""
        return self.estimated_seconds * spec.frames / 294

    def probe(self) -> CapabilityReport:
        return CapabilityReport(
            engine=self.name,
            version=self.version,
            features={"sidecar": Tri.YES, "audio_path": Tri.YES},
            sync_render=Tri.YES,
            async_render=Tri.NO,
            progress=Tri.YES,
            cancel=Tri.YES,
            verified=True,
            notes=("mock engine",),
        )

    def health(self) -> HealthReport:
        return HealthReport(ok=self.healthy, status="ok" if self.healthy else "down", detail={"mock": True})

    def free(self) -> FreeResult:
        with self._lock:
            self.free_calls += 1
        return FreeResult(ok=True, freed_mb=0)

    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult:
        started = time.monotonic()
        with self._lock:
            self.render_calls += 1
            attempt = self.render_calls
            self.specs.append(spec)

        step_delay = self.render_seconds / STEPS
        for i in range(STEPS):
            if cancel is not None and cancel.cancelled:
                return self._cancelled(started)
            if step_delay:
                self._sleep(step_delay, cancel)
            if on_progress:
                on_progress((i + 1) / STEPS, "rendering")
        if cancel is not None and cancel.cancelled:
            return self._cancelled(started)

        error = self._failure(spec, attempt)
        if error is not None:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=error,
                error_code="mock_failure",
                retryable=self._fail_retryable,
            )

        hashable = {k: v for k, v in spec.to_dict().items() if k not in ("output_dir", "output_name")}
        digest = hashlib.sha256(json.dumps(hashable, sort_keys=True, default=str).encode()).hexdigest()
        meta = {"engine": self.name, "version": self.version, "spec_hash": digest, "seed": spec.seed}
        out_path = sidecar = None
        if self._write_files:
            out_path, sidecar = self._write_outputs(spec, digest, meta)
        return RenderResult(
            success=True,
            output_path=out_path,
            frames=spec.frames,
            duration=spec.duration,
            audio_present=spec.audio is not AudioMode.NONE,
            elapsed=time.monotonic() - started,
            metadata=meta,
            sidecar_path=sidecar,
        )

    # -- internals -------------------------------------------------------
    def _sleep(self, seconds: float, cancel: CancelToken | None) -> None:
        if self._sleeper:
            self._sleeper(seconds)
        elif cancel is not None:
            cancel.wait(seconds)
        else:
            time.sleep(seconds)

    def _cancelled(self, started: float) -> RenderResult:
        return RenderResult(
            success=False,
            elapsed=time.monotonic() - started,
            error="cancelled",
            error_code="cancelled",
            retryable=False,
            cancelled=True,
        )

    def _failure(self, spec: RenderSpec, attempt: int) -> str | None:
        if attempt <= self._fail_first:
            return f"mock failure (attempt {attempt})"
        if self._fail_on is not None:
            return self._fail_on(spec, attempt)
        return None

    def _write_outputs(self, spec: RenderSpec, digest: str, meta: dict) -> tuple[str, str]:
        out_dir = Path(spec.output_dir) if spec.output_dir else self.output_root
        if out_dir is None:
            raise ValueError("MockEngine needs spec.output_dir or output_root to write files")
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = spec.output_name or f"mock_{digest[:12]}"
        video = out_dir / f"{stem}.mp4"
        sidecar = out_dir / f"{stem}.json"
        part = out_dir / f"{stem}.mp4.part"
        part.write_bytes(b"MOCKMP4" + bytes.fromhex(digest[:32]))
        os.replace(part, video)  # video appears atomically
        spec_doc = spec.to_dict()
        spec_doc["refs"] = [summarize_ref(ref) for ref in spec.refs]
        spec_doc["sampling"] = summarize_sampling(spec_doc.get("sampling") or {})
        sidecar_doc = {
            **meta,
            "complete": True,
            "output": video.name,
            "frames": spec.frames,
            "fps": spec.fps,
            "duration": spec.duration,
            "audio": spec.audio.value,
            "spec": spec_doc,
        }
        tmp = out_dir / f"{stem}.json.part"
        tmp.write_text(json.dumps(sidecar_doc, sort_keys=True, indent=2), encoding="utf-8")
        os.replace(tmp, sidecar)  # sidecar is the completion marker
        return str(video), str(sidecar)
