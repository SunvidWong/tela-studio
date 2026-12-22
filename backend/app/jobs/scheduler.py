"""Single-step scheduler: claim -> GPU gate -> render -> heartbeat/cancel/timeout -> finish."""
from __future__ import annotations

import inspect
import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from app.engine.base import CancelToken, EngineAdapter, EngineError, RenderResult, RenderSpec
from app.engine.refs import resolve_refs, resolve_sampling
from app.engine.tela_rules import RetrySuggestion, RuleContext, suggest_retry_without

from .gpu import RENDER_TAG, FakeGpuLeaseClient, GpuLease, GpuLeaseClient, LeaseRequest
from .memory_store import InMemoryJobStore  # noqa: F401
from .models import Job, JobState, JobStore, LeaseError, NotFound, VersionConflict
from .queue import JobFilter, JobQueue, QueuePolicy

logger = logging.getLogger(__name__)

__all__ = ["FakeGpuLeaseClient", "GpuLeaseClient", "ReconcileReport", "RunOutcome", "Scheduler", "SchedulerConfig", "reconcile_orphans"]

# Recognised output/sidecar suffixes for orphan reconciliation. Image outputs
# (first frames) are PNG; JPEG/WebP are accepted defensively as still formats.
OUTPUT_SUFFIXES = (
    ".mp4.part",
    ".json.part",
    ".png.part",
    ".jpg.part",
    ".jpeg.part",
    ".webp.part",
    ".mp4",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".sidecar.json",
    ".json",
)
VIDEO_SUFFIXES = (".mp4",)
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".mp4")


@dataclass(frozen=True)
class SchedulerConfig:
    heartbeat_interval: float = 10.0
    poll_interval: float = 0.05
    job_timeout: float = 1800.0
    cancel_grace: float = 5.0
    gpu_lease_ttl: float = 60.0
    defer_delay: float = 5.0
    free_on_abort: bool = True


@dataclass(frozen=True)
class RunOutcome:
    job: Job
    state: str  # succeeded | failed | retrying | parked | cancelled | timeout | lease_lost
    result: RenderResult | None = None
    detail: str = ""
    retry_downgrade: Mapping[str, Any] | None = None


@dataclass
class ReconcileReport:
    adopted: list[str] = field(default_factory=list)  # output already complete -> marked succeeded
    requeued: list[str] = field(default_factory=list)  # lost work -> retry (or parked)
    still_running: list[str] = field(default_factory=list)
    partials_removed: list[str] = field(default_factory=list)
    orphan_files: list[str] = field(default_factory=list)  # files no job owns
    orphans_deleted: list[str] = field(default_factory=list)


def _spec_for(job: Job, default_output_dir: Path) -> RenderSpec:
    spec = RenderSpec.from_dict(job.payload["spec"])
    ref_store = default_output_dir / "refs"
    refs = resolve_refs(spec.refs, root=ref_store)
    sampling = resolve_sampling(spec.sampling, root=ref_store)
    # Legacy job payloads written before the #9 fix stored the first_frame
    # token in ``extra`` instead of ``sampling``; resolve tokens there too so
    # queued jobs never send a raw refstore:// token to the engine.
    extra = resolve_sampling(spec.extra, root=ref_store)
    return replace(
        spec,
        refs=refs,
        sampling=sampling,
        extra=extra,
        output_dir=spec.output_dir or str(default_output_dir),
        output_name=spec.output_name or job.id,
    )


class Scheduler:
    def __init__(
        self,
        queue: JobQueue,
        engines: Mapping[str, EngineAdapter],
        *,
        output_dir: str | Path,
        gpu: GpuLeaseClient | None = None,
        config: SchedulerConfig | None = None,
        worker_id: str = "worker-1",
        gate: JobFilter | None = None,
        default_engine: str | None = None,
        before_complete: Callable[[Job, RenderResult], Any] | None = None,
    ) -> None:
        self.queue = queue
        self.engines = engines
        self.output_dir = Path(output_dir)
        self.gpu = gpu
        self.config = config or SchedulerConfig()
        self.worker_id = worker_id
        self.gate = gate  # extra admission hook (e.g. Resolve busy, <12GB rule)
        self.default_engine = default_engine
        # Optional completion barrier invoked after a successful engine render
        # and strictly *before* the job transitions to succeeded (and before
        # the success event is appended). If it raises, the job is marked
        # failed instead of succeeded. A returned object may expose
        # ``result_updates`` (mapping merged into the stored job result) and
        # ``rollback()`` (called if the completion transaction fails).
        self.before_complete = before_complete
        self._last_group: str | None = None
        self._tokens: dict[str, CancelToken] = {}
        self._lock = threading.Lock()

    # -- public single-step API -----------------------------------------
    def claim_next(self) -> tuple[Job, GpuLease | None] | None:
        """Claim the best runnable job whose GPU request is admitted."""
        deferred: set[str] = set()
        while True:
            gate = self.gate
            if deferred:
                base_gate = self.gate

                def gate(
                    candidate: Job,
                    base_gate: Callable[[Job], bool] | None = base_gate,
                ) -> bool:
                    if candidate.id in deferred:
                        return False
                    return base_gate is None or base_gate(candidate)

            job = self.queue.claim_next(self.worker_id, last_group=self._last_group, accept=gate)
            if job is None:
                return None
            if self.gpu is None or (job.vram_mb == 0 and job.gpu_mode == "shared"):
                return job, None
            lease = self.gpu.acquire(
                LeaseRequest(
                    job.id,
                    job.vram_mb,
                    job.gpu_mode,
                    job.preemptible,
                    tag=RENDER_TAG if job.kind == "render" else job.kind,
                    gpu_index=job.payload.get("gpu_index"),
                ),
                ttl=self.config.gpu_lease_ttl,
            )
            if lease is not None:
                return job, lease
            self.queue.defer(job.id, job.lease_token, self.config.defer_delay)
            deferred.add(job.id)

    def heartbeat(self, job_id: str) -> Job:
        job = self.queue.store.get(job_id)
        return self.queue.heartbeat(job_id, job.lease_token or "")

    def request_cancel(self, job_id: str) -> Job:
        job = self.queue.cancel(job_id)
        with self._lock:
            token = self._tokens.get(job_id)
        if token is not None:
            token.cancel("user")
        return job

    def cancel_requested(self, job_id: str) -> bool:
        """True when this worker's token or the stored job has cancel pending."""
        with self._lock:
            token = self._tokens.get(job_id)
        if token is not None and token.cancelled:
            return True
        try:
            return bool(self.queue.store.get(job_id).cancel_requested)
        except NotFound:
            return False

    def _heartbeat_job(self, job: Job, token: str, lease: GpuLease | None) -> str | None:
        """Extend the job + GPU leases; return a loss reason or None.

        A ``VersionConflict`` here is usually a transient concurrent metadata
        update (for example the cancel_requested flag written by the HTTP
        cancel endpoint), not a lost lease. Treat it as retryable so a cancel
        racing with a heartbeat does not strand the job in RUNNING.
        """
        try:
            self.queue.heartbeat(job.id, token)
        except VersionConflict:
            pass
        except (LeaseError, NotFound):
            return "lease lost"
        if lease is not None and self.gpu is not None and not self.gpu.heartbeat(
            lease.lease_id, ttl=self.config.gpu_lease_ttl
        ):
            return "gpu lease lost"
        return None

    def run_once(self) -> RunOutcome | None:
        claimed = self.claim_next()
        if claimed is None:
            return None
        job, lease = claimed
        try:
            return self.run_job(job, lease)
        finally:
            if lease is not None and self.gpu is not None:
                self.gpu.release(lease.lease_id)

    def run_until_idle(self, max_jobs: int = 1000) -> list[RunOutcome]:
        out: list[RunOutcome] = []
        while len(out) < max_jobs and (o := self.run_once()) is not None:
            out.append(o)
        return out

    # -- execution -------------------------------------------------------
    def run_job(self, job: Job, lease: GpuLease | None = None) -> RunOutcome:
        token_str = job.lease_token or ""
        cancel = CancelToken()
        with self._lock:
            self._tokens[job.id] = cancel
        try:
            engine = self._engine_for(job)
            spec = _spec_for(job, self.output_dir)
        except (KeyError, ValueError, TypeError) as exc:
            failed = self.queue.fail(job.id, token_str, f"bad job: {exc}", retryable=False)
            with self._lock:
                self._tokens.pop(job.id, None)
            return RunOutcome(failed, "failed", detail=str(exc))
        try:
            return self._run_with_engine(job, token_str, engine, spec, lease, cancel)
        finally:
            with self._lock:
                self._tokens.pop(job.id, None)

    @staticmethod
    def _rollback_prepared(prepared: Any, job_id: str) -> None:
        rollback = getattr(prepared, "rollback", None) if prepared is not None else None
        if callable(rollback):
            try:
                rollback()
            except Exception as exc:
                path = getattr(prepared, "path", None)
                logger.warning(
                    "failed to rollback prepared completion artifacts for job %s (%s): %s",
                    job_id,
                    path,
                    exc,
                )

    def _invoke_before_complete(
        self, job: Job, result: RenderResult, cancel: CancelToken
    ) -> Any:
        callback = self.before_complete
        if callback is None:
            return None
        try:
            parameters = inspect.signature(callback).parameters
        except (TypeError, ValueError):
            parameters = {}
        supports_cancel = "cancel" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if supports_cancel:
            return callback(job, result, cancel=cancel)
        return callback(job, result)

    def _engine_for(self, job: Job) -> EngineAdapter:
        name = job.payload.get("engine") or self.default_engine
        if name is None and len(self.engines) == 1:
            name = next(iter(self.engines))
        return self.engines[name]  # KeyError -> bad job

    def _retry_suggestion(
        self, job: Job, spec: RenderSpec, failure_text: str
    ) -> RetrySuggestion | None:
        try:
            payload = spec.option_payload()
            extra = spec.extra or {}
            context = RuleContext(
                mode="video" if spec.frames != 1 else "image",
                chain=bool(extra.get("chain") or job.payload.get("chain")),
                params={
                    "task_kind": str(
                        extra.get("task_kind") or job.payload.get("type") or "render"
                    )
                },
            )
            return suggest_retry_without(failure_text, payload, context=context)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("retry downgrade suggestion failed for job %s: %s", job.id, exc)
            return None

    @staticmethod
    def _downgrade_spec(spec: RenderSpec, drop_options: tuple[str, ...]) -> RenderSpec:
        drop: set[str] = set()
        for option in drop_options:
            if option in ("step_cache", "liteca"):
                drop.update(("step_cache", "liteca"))
            else:
                drop.add(str(option))
        sampling = {
            key: value
            for key, value in dict(spec.sampling or {}).items()
            if key not in drop
        }
        extra = {
            key: value
            for key, value in dict(spec.extra or {}).items()
            if key not in drop
        }
        return replace(spec, sampling=sampling, extra=extra)

    def _attempt_render(
        self,
        job: Job,
        token: str,
        engine: EngineAdapter,
        spec: RenderSpec,
        lease: GpuLease | None,
        cancel: CancelToken,
        *,
        overall_started: float,
    ) -> dict[str, Any]:
        box: dict[str, object] = {}
        done = threading.Event()

        def target() -> None:
            try:
                box["result"] = engine.render(spec, cancel=cancel)
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        cfg = self.config
        threading.Thread(target=target, name=f"render-{job.id}", daemon=True).start()
        next_beat = time.monotonic() + cfg.heartbeat_interval
        timed_out = lost = False
        while not done.wait(cfg.poll_interval):
            now = time.monotonic()
            if now - overall_started > cfg.job_timeout:
                timed_out = True
                cancel.cancel("timeout")
                done.wait(cfg.cancel_grace)
                break
            if now >= next_beat:
                next_beat = now + cfg.heartbeat_interval
                heartbeat_error = self._heartbeat_job(job, token, lease)
                if heartbeat_error is not None:
                    lost = True
                    cancel.cancel(heartbeat_error)
                    break
            try:
                if self.queue.store.get(job.id).cancel_requested:
                    cancel.cancel("user")
            except NotFound:
                pass
        return {
            "result": box.get("result"),
            "error": box.get("error"),
            "timed_out": timed_out,
            "lost": lost,
        }

    def _run_with_engine(
        self, job: Job, token: str, engine: EngineAdapter, spec: RenderSpec, lease: GpuLease | None, cancel: CancelToken
    ) -> RunOutcome:
        cfg = self.config
        started = time.monotonic()
        next_beat = started + cfg.heartbeat_interval
        attempt = self._attempt_render(
            job,
            token,
            engine,
            spec,
            lease,
            cancel,
            overall_started=started,
        )
        if attempt["lost"]:
            self._free(engine)
            return RunOutcome(self.queue.store.get(job.id), "lease_lost", detail=cancel.reason or "")
        if attempt["timed_out"]:
            self._free(engine)
            failed = self.queue.fail(job.id, token, f"timeout after {cfg.job_timeout}s")
            state = "cancelled" if failed.state is JobState.CANCELLED else "timeout"
            return RunOutcome(failed, state, detail=f"-> {failed.state.value}")

        error = attempt["error"]
        result = attempt["result"]
        retry_info: dict[str, Any] | None = None
        failure_text: str | None = None
        if error is not None:
            failure_text = str(error)
        elif isinstance(result, RenderResult) and not result.success:
            if not result.cancelled and not (cancel.cancelled and not result.success):
                failure_text = result.error or "render failed"
        if failure_text is not None and not cancel.cancelled:
            suggestion = self._retry_suggestion(job, spec, failure_text)
            if suggestion is not None:
                retry_spec = self._downgrade_spec(spec, suggestion.drop_options)
                retry_info = {
                    **suggestion.to_dict(),
                    "first_error": failure_text[:500],
                    "retried": True,
                    "retry_succeeded": False,
                    "semantics_changing": "first_frame" in suggestion.drop_options,
                    "accepted": False,
                }
                logger.info(
                    "job %s failed (%s); retrying once without %s (rule=%s)",
                    job.id,
                    failure_text[:200],
                    list(suggestion.drop_options),
                    suggestion.rule,
                )
                retry_attempt = self._attempt_render(
                    job,
                    token,
                    engine,
                    retry_spec,
                    lease,
                    cancel,
                    overall_started=started,
                )
                if retry_attempt["lost"]:
                    self._free(engine)
                    return RunOutcome(
                        self.queue.store.get(job.id),
                        "lease_lost",
                        detail=cancel.reason or "",
                        retry_downgrade=retry_info,
                    )
                if retry_attempt["timed_out"]:
                    self._free(engine)
                    failed = self.queue.fail(
                        job.id, token, f"timeout after {cfg.job_timeout}s"
                    )
                    state = (
                        "cancelled"
                        if failed.state is JobState.CANCELLED
                        else "timeout"
                    )
                    return RunOutcome(
                        failed,
                        state,
                        detail=f"-> {failed.state.value}",
                        retry_downgrade=retry_info,
                    )
                retry_error = retry_attempt["error"]
                retry_result = retry_attempt["result"]
                drops_first_frame = "first_frame" in suggestion.drop_options
                if retry_error is None and isinstance(retry_result, RenderResult) and retry_result.success:
                    retry_info["retry_succeeded"] = True
                    retry_info["accepted"] = not drops_first_frame
                    degraded = replace(
                        retry_result,
                        metadata={
                            **dict(retry_result.metadata or {}),
                            "retry_downgrade": retry_info,
                        },
                    )
                    if drops_first_frame:
                        # Dropping first_frame turns an I2VA/FL2VA request into
                        # plain T2VA; never mark that degraded fallback as
                        # succeeded (issue #9).
                        retry_info["downgrade_rejected"] = True
                        retry_info["rejected_reason"] = "first_frame_dropped"
                        message = (
                            "first_frame_dropped: retry downgrade "
                            f"({suggestion.rule}) dropped first_frame; the fallback "
                            "render is not an acceptable I2VA/FL2VA result and the "
                            "job is not marked succeeded "
                            f"(first error: {failure_text[:200]})"
                        )
                        logger.warning("job %s: %s", job.id, message)
                        return self._finish_failure(
                            job,
                            token,
                            message,
                            False,
                            degraded,
                            retry_info=retry_info,
                        )
                    result = degraded
                    error = None
                else:
                    error = retry_error
                    result = retry_result
                    if isinstance(result, RenderResult) and not result.success:
                        result = replace(
                            result,
                            metadata={
                                **dict(result.metadata or {}),
                                "retry_downgrade": retry_info,
                            },
                        )
        if error is not None:
            retryable = error.retryable if isinstance(error, EngineError) else True
            return self._finish_failure(
                job,
                token,
                f"{type(error).__name__}: {error}",
                retryable,
                result if isinstance(result, RenderResult) else None,
                retry_info=retry_info,
            )
        assert isinstance(result, RenderResult)
        if result.cancelled or (cancel.cancelled and not result.success):
            self._free(engine)
            return RunOutcome(self.queue.mark_cancelled(job.id, token), "cancelled", result)
        if not result.success:
            return self._finish_failure(
                job,
                token,
                result.error or "render failed",
                result.retryable,
                result,
                retry_info=retry_info,
            )
        prepared: Any = None
        if self.before_complete is not None:
            box2: dict[str, object] = {}
            barrier_done = threading.Event()

            def barrier_target() -> None:
                try:
                    prepared_result = self._invoke_before_complete(job, result, cancel)
                    if cancel.cancelled and prepared_result is not None:
                        # The scheduler may already have returned (timeout or
                        # lost lease) and dropped its token map: a late barrier
                        # must not leave a succeeded sidecar behind.
                        self._rollback_prepared(prepared_result, job.id)
                        prepared_result = None
                    box2["prepared"] = prepared_result
                except Exception as exc:
                    box2["error"] = exc
                finally:
                    barrier_done.set()

            threading.Thread(
                target=barrier_target,
                name=f"complete-{job.id}",
                daemon=True,
            ).start()
            barrier_lost = False
            barrier_timed_out = False
            while not barrier_done.wait(cfg.poll_interval):
                now = time.monotonic()
                if now - started > cfg.job_timeout:
                    barrier_timed_out = True
                    cancel.cancel("timeout")
                    barrier_done.wait(cfg.cancel_grace)
                    break
                if now >= next_beat:
                    next_beat = now + cfg.heartbeat_interval
                    heartbeat_error = self._heartbeat_job(job, token, lease)
                    if heartbeat_error is not None:
                        barrier_lost = True
                        cancel.cancel(heartbeat_error)
                        break
                try:
                    if self.queue.store.get(job.id).cancel_requested:
                        cancel.cancel("user")
                except NotFound:
                    pass
            if barrier_lost:
                if not barrier_done.is_set():
                    barrier_done.wait(cfg.cancel_grace)
                self._rollback_prepared(box2.get("prepared"), job.id)
                self._free(engine)
                return RunOutcome(
                    self.queue.store.get(job.id),
                    "lease_lost",
                    detail=cancel.reason or "",
                )
            if barrier_timed_out:
                if not barrier_done.is_set():
                    barrier_done.wait(cfg.cancel_grace)
                self._rollback_prepared(box2.get("prepared"), job.id)
                self._free(engine)
                # A timeout during the completion barrier is a terminal
                # failure: whether the late barrier notices the cancel token
                # and exits inside cancel_grace or is still running must not
                # change the job state (retrying would requeue it only on
                # slower hosts and rerun an already-completed engine render).
                failed = self.queue.fail(
                    job.id,
                    token,
                    f"timeout after {cfg.job_timeout}s during completion barrier",
                    retryable=False,
                )
                state = "cancelled" if failed.state is JobState.CANCELLED else "timeout"
                return RunOutcome(failed, state, detail=f"-> {failed.state.value}")
            error = box2.get("error")
            if error is not None:
                # The sidecar/artifact was not durably produced: never mark
                # succeeded and never emit a success event.
                return self._finish_failure(
                    job,
                    token,
                    f"completion failed: {type(error).__name__}: {error}",
                    False,
                    result,
                )
            prepared = box2.get("prepared")
            try:
                cancelled_now = bool(self.queue.store.get(job.id).cancel_requested)
            except NotFound:
                cancelled_now = True
            if cancel.cancelled or cancelled_now:
                self._rollback_prepared(prepared, job.id)
                self._free(engine)
                return RunOutcome(self.queue.mark_cancelled(job.id, token), "cancelled", result)
        result_payload = result.to_dict()
        updates = getattr(prepared, "result_updates", None) if prepared is not None else None
        if isinstance(updates, Mapping):
            result_payload.update(updates)
        try:
            done_job = self.queue.complete(job.id, token, result_payload)
        except VersionConflict:
            # A cancel request (or another metadata update) raced with
            # complete()'s compare-and-set even after its internal retries.
            # Re-check the stored flag and settle the job instead of leaving
            # it stuck in running.
            try:
                current = self.queue.store.get(job.id)
            except NotFound:
                current = None
            if (
                current is not None
                and current.state is JobState.RUNNING
                and current.cancel_requested
            ):
                self._rollback_prepared(prepared, job.id)
                self._free(engine)
                return RunOutcome(
                    self.queue.mark_cancelled(job.id, token),
                    "cancelled",
                    result,
                )
            self._rollback_prepared(prepared, job.id)
            raise
        except Exception:
            self._rollback_prepared(prepared, job.id)
            raise
        if done_job.state is JobState.CANCELLED:
            # complete() found a pending cancel_requested and settled the job
            # as cancelled: roll back any prepared sidecar/artifacts.
            self._rollback_prepared(prepared, job.id)
            self._free(engine)
            return RunOutcome(done_job, "cancelled", result)
        self._last_group = job.group_key or spec.group_key
        return RunOutcome(done_job, "succeeded", result, retry_downgrade=retry_info)

    def _finish_failure(
        self,
        job: Job,
        token: str,
        message: str,
        retryable: bool,
        result: RenderResult | None,
        *,
        retry_info: Mapping[str, Any] | None = None,
    ) -> RunOutcome:
        failed = self.queue.fail(job.id, token, message, retryable=retryable)
        state = {JobState.QUEUED: "retrying", JobState.PARKED: "parked"}.get(failed.state, failed.state.value)
        return RunOutcome(failed, state, result, message, retry_downgrade=retry_info)

    def _free(self, engine: EngineAdapter) -> None:
        if self.config.free_on_abort:
            try:
                engine.free()
            except Exception:
                pass


# -- reconciliation ------------------------------------------------------
def _expected_stem(job: Job) -> tuple[str, str | None]:
    spec = job.payload.get("spec") or {}
    return spec.get("output_name") or job.id, spec.get("output_dir")


def _expected_output_suffixes(job: Job) -> tuple[str, ...]:
    spec = job.payload.get("spec") or {}
    extra = spec.get("extra") or {}
    render_type = str(
        extra.get("render_type")
        or extra.get("kind")
        or extra.get("type")
        or job.payload.get("type")
        or ""
    ).strip().lower()
    if render_type in ("first_frame", "first-frame", "image", "still") or spec.get(
        "frames"
    ) == 1:
        return IMAGE_SUFFIXES
    return VIDEO_SUFFIXES


def _stem_of(name: str) -> str | None:
    for suffix in OUTPUT_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return None


def reconcile_orphans(
    store: JobStore,
    output_dir: str | Path,
    *,
    policy: QueuePolicy | None = None,
    clock: Callable[[], float] = time.time,
    stale_all: bool = False,
    engine_busy: Callable[[Job], bool] | None = None,
    delete_orphan_files: bool = False,
) -> ReconcileReport:
    """Run after a restart. ``stale_all=True`` treats every running job as orphaned
    (nothing of the previous process survives); otherwise only expired leases are.
    """
    queue = JobQueue(store, policy, clock=clock)
    default_dir = Path(output_dir)
    report = ReconcileReport()
    now = clock()

    for job in store.list(JobState.RUNNING):
        if not (stale_all or (job.lease_expires_at is not None and job.lease_expires_at < now)):
            continue
        if engine_busy is not None and engine_busy(job):
            report.still_running.append(job.id)
            continue
        stem, out_dir = _expected_stem(job)
        base = Path(out_dir) if out_dir else default_dir
        suffixes = _expected_output_suffixes(job)
        outputs = [base / f"{stem}{suffix}" for suffix in suffixes]
        sidecars = [base / f"{stem}.json", base / f"{stem}.sidecar.json"]
        adopted_output = adopted_sidecar = None
        for output in outputs:
            for sidecar in sidecars:
                if _output_complete(output, sidecar):
                    adopted_output, adopted_sidecar = output, sidecar
                    break
            if adopted_output is not None:
                break
        if adopted_output is not None and adopted_sidecar is not None:
            meta = json.loads(adopted_sidecar.read_text(encoding="utf-8"))
            result = {
                "success": True,
                "output_path": str(adopted_output),
                "sidecar_path": str(adopted_sidecar),
                "metadata": meta,
                "adopted": True,
            }
            store.compare_and_set(
                job.evolve(state=JobState.SUCCEEDED, result=result, consecutive_failures=0, finished_at=now, lease_token=None, lease_expires_at=None),
                job.version,
            )
            report.adopted.append(job.id)
            continue
        leftovers = [*sidecars, base / f"{stem}.json.part", base / f"{stem}.sidecar.json.part"]
        for suffix in suffixes:
            leftovers.append(base / f"{stem}{suffix}")
            leftovers.append(base / f"{stem}{suffix}.part")
        for leftover in dict.fromkeys(leftovers):
            if leftover.exists():
                leftover.unlink()
                report.partials_removed.append(str(leftover))
        queue.record_failure(job, "orphaned after restart", True)
        report.requeued.append(job.id)

    _scan_orphan_files(store, default_dir, report, delete_orphan_files)
    return report


def _output_complete(output: Path, sidecar: Path) -> bool:
    if not (output.is_file() and output.stat().st_size > 0 and sidecar.is_file()):
        return False
    try:
        doc = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    if doc.get("complete") is True:
        return True
    # Generation sidecars are written by the completion barrier before the DB
    # transition; their success status is an equivalent completeness marker.
    return doc.get("schema") == "tela.render.sidecar/1" and doc.get("status") == "succeeded"


def _scan_orphan_files(store: JobStore, default_dir: Path, report: ReconcileReport, delete: bool) -> None:
    if not default_dir.is_dir():
        return
    known = {_expected_stem(j)[0] for j in store.list()}
    for path in sorted(default_dir.iterdir()):
        stem = _stem_of(path.name)
        if stem is None or stem in known or not path.is_file():
            continue
        report.orphan_files.append(str(path))
        if delete:
            path.unlink()
            report.orphans_deleted.append(str(path))
