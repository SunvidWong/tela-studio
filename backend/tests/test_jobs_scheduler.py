import json
import threading
import time
from pathlib import Path

from app.engine.base import RenderSpec
from app.engine.mock import MockEngine
from app.jobs.gpu import FakeGpuLeaseClient
from app.jobs.memory_store import InMemoryJobStore
from app.jobs.models import JobState, VersionConflict
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.scheduler import (
    OUTPUT_SUFFIXES,
    ReconcileReport,
    Scheduler,
    SchedulerConfig,
    reconcile_orphans,
)

GB = 1024


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def payload(prompt="fox", **kw):
    return {"spec": RenderSpec(prompt=prompt, **kw).to_dict()}


def build(tmp_path, engine=None, *, gpu=None, cfg=None, clock=None, **policy):
    clock = clock or Clock()
    q = JobQueue(InMemoryJobStore(), QueuePolicy(aging_interval=0, backoff_base=1, **policy), clock=clock)
    eng = engine or MockEngine()
    sched = Scheduler(q, {"mock": eng}, output_dir=tmp_path / "out", gpu=gpu, config=cfg or SchedulerConfig(poll_interval=0.01, heartbeat_interval=0.02))
    return q, sched, eng, clock


def test_runs_job_with_mock_engine(tmp_path):
    q, sched, _eng, _ = build(tmp_path)
    job, _ = q.submit(payload(), group_key="ck1")
    out = sched.run_once()
    assert out.state == "succeeded" and out.job.state is JobState.SUCCEEDED
    assert (tmp_path / "out" / f"{job.id}.mp4").exists() and (tmp_path / "out" / f"{job.id}.json").exists()
    assert out.job.result["frames"] == 294
    assert sched.run_once() is None


def test_priority_order_executed(tmp_path):
    q, sched, eng, _ = build(tmp_path)
    q.submit(payload("low"), priority=1)
    q.submit(payload("high"), priority=9)
    sched.run_until_idle()
    assert [s.prompt for s in eng.specs] == ["high", "low"]


def test_failure_retries_then_parks(tmp_path):
    q, sched, eng, clock = build(tmp_path, MockEngine(fail_first=99))
    j, _ = q.submit(payload())
    states = []
    for _ in range(3):
        out = sched.run_once()
        states.append(out.state)
        clock.advance(100)
    assert states == ["retrying", "retrying", "parked"]
    assert q.store.get(j.id).state is JobState.PARKED and eng.render_calls == 3
    assert sched.run_once() is None


def test_retry_then_success(tmp_path):
    q, sched, _eng, clock = build(tmp_path, MockEngine(fail_first=1))
    j, _ = q.submit(payload())
    assert sched.run_once().state == "retrying"
    assert sched.run_once() is None  # backing off
    clock.advance(5)
    assert sched.run_once().state == "succeeded"
    assert q.store.get(j.id).attempts == 2


def test_non_retryable_failure(tmp_path):
    q, sched, *_ = build(tmp_path, MockEngine(fail_first=1, fail_retryable=False))
    _j, _ = q.submit(payload())
    assert sched.run_once().state == "failed"


def test_unknown_engine_is_bad_job(tmp_path):
    q, sched, *_ = build(tmp_path)
    _j, _ = q.submit({**payload(), "engine": "nope"})
    out = sched.run_once()
    assert out.state == "failed" and "bad job" in out.job.last_error


def test_cancel_running_job(tmp_path):
    q, sched, eng, _ = build(tmp_path, MockEngine(render_seconds=10))
    j, _ = q.submit(payload())
    box = {}
    t = threading.Thread(target=lambda: box.update(out=sched.run_once()))
    t.start()
    deadline = time.time() + 5
    while q.store.get(j.id).state is not JobState.RUNNING and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    sched.request_cancel(j.id)
    t.join(5)
    assert not t.is_alive() and box["out"].state == "cancelled"
    assert q.store.get(j.id).state is JobState.CANCELLED and eng.free_calls == 1
    assert not list((tmp_path / "out").glob("*.mp4"))


def test_cancel_queued(tmp_path):
    q, sched, *_ = build(tmp_path)
    j, _ = q.submit(payload())
    assert sched.request_cancel(j.id).state is JobState.CANCELLED
    assert sched.run_once() is None


def test_job_timeout_fails_and_frees(tmp_path):
    cfg = SchedulerConfig(poll_interval=0.01, heartbeat_interval=1, job_timeout=0.1, cancel_grace=1)
    q, sched, eng, _ = build(tmp_path, MockEngine(render_seconds=30), cfg=cfg)
    j, _ = q.submit(payload())
    t0 = time.time()
    out = sched.run_once()
    assert out.state == "timeout" and time.time() - t0 < 3
    stored = q.store.get(j.id)
    assert stored.state is JobState.QUEUED and "timeout" in stored.last_error and eng.free_calls == 1


def test_heartbeat_extends_lease_during_render(tmp_path):
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.3), lease_ttl=60)
    _j, _ = q.submit(payload())
    versions = []
    orig = q.heartbeat
    q.heartbeat = lambda *a, **k: (versions.append(1), orig(*a, **k))[1]
    assert sched.run_once().state == "succeeded"
    assert len(versions) >= 2


def test_heartbeat_version_conflict_is_transient_not_lease_lost(tmp_path):
    """Regression: a concurrent cancel/priority update must not strand a job."""
    cfg = SchedulerConfig(poll_interval=0.005, heartbeat_interval=0.01)
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.2), cfg=cfg)
    job, _ = q.submit(payload())
    orig = q.heartbeat
    calls = {"n": 0}

    def flaky_heartbeat(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise VersionConflict("simulated concurrent cancel flag update")
        return orig(*args, **kwargs)

    q.heartbeat = flaky_heartbeat
    out = sched.run_once()
    assert out.state == "succeeded"
    assert calls["n"] >= 2
    assert q.store.get(job.id).state is JobState.SUCCEEDED


def test_completion_barrier_keeps_heartbeat_alive(tmp_path):
    cfg = SchedulerConfig(poll_interval=0.005, heartbeat_interval=0.01)
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.0), cfg=cfg)
    started = threading.Event()
    release = threading.Event()

    class Prepared:
        pass

    def slow_barrier(job, result):
        started.set()
        release.wait(2)
        return Prepared()

    sched.before_complete = slow_barrier
    _job, _ = q.submit(payload())
    orig = q.heartbeat
    beats = []

    def counting_heartbeat(*args, **kwargs):
        beats.append(1)
        return orig(*args, **kwargs)

    q.heartbeat = counting_heartbeat
    box = {}
    thread = threading.Thread(target=lambda: box.update(out=sched.run_once()))
    thread.start()
    assert started.wait(2)
    deadline = time.time() + 2
    while len(beats) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert len(beats) >= 2
    release.set()
    thread.join(3)
    assert not thread.is_alive()
    assert box["out"].state == "succeeded"


def test_completion_barrier_cancel_rolls_back_and_marks_cancelled(tmp_path):
    cfg = SchedulerConfig(poll_interval=0.005, heartbeat_interval=0.01)
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.0), cfg=cfg)
    started = threading.Event()
    release = threading.Event()
    rolled_back = {"n": 0}

    class Prepared:
        def rollback(self):
            rolled_back["n"] += 1

    def slow_barrier(job, result):
        started.set()
        release.wait(2)
        return Prepared()

    sched.before_complete = slow_barrier
    job, _ = q.submit(payload())
    box = {}
    thread = threading.Thread(target=lambda: box.update(out=sched.run_once()))
    thread.start()
    assert started.wait(2)
    requested = sched.request_cancel(job.id)
    assert requested.cancel_requested is True
    release.set()
    thread.join(3)
    assert not thread.is_alive()
    assert box["out"].state == "cancelled"
    assert rolled_back["n"] == 1
    assert q.store.get(job.id).state is JobState.CANCELLED


def test_completion_barrier_timeout_rolls_back_sidecar(tmp_path):
    """N1: job timeout during the mastering barrier must roll back the sidecar.

    Deterministic: the barrier blocks on an event instead of sleeping, so the
    timeout cannot race a fast barrier finishing first (which used to make the
    job succeed on slow runners) or a slow scheduler thread timing out before
    the barrier even starts.  The test only releases the barrier after
    ``run_once()`` has returned, then waits for the late barrier thread to see
    the cancel token and roll back.
    """
    cfg = SchedulerConfig(
        poll_interval=0.005,
        heartbeat_interval=0.02,
        job_timeout=0.2,
        cancel_grace=0.05,
    )
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.0), cfg=cfg)
    sidecar = tmp_path / "out" / "render.sidecar.json"
    rolled = {"n": 0}
    started = threading.Event()
    release = threading.Event()

    class Prepared:
        def rollback(self):
            rolled["n"] += 1
            if sidecar.exists():
                sidecar.unlink()

    def barrier(job, result):
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text('{"status":"succeeded","audio_mastering":{"status":"normalized"}}', encoding="utf8")
        started.set()
        # Block until the test confirms the scheduler already timed out.
        assert release.wait(5)
        return Prepared()

    sched.before_complete = barrier
    job, _ = q.submit(payload())
    box = {}
    thread = threading.Thread(target=lambda: box.update(out=sched.run_once()))
    thread.start()
    assert started.wait(5)
    # The barrier never completes before the timeout, regardless of host speed.
    thread.join(5)
    assert not thread.is_alive()
    out = box["out"]
    assert out.state == "timeout"
    # Barrier timeout is terminal (no queued/failed race).
    assert q.store.get(job.id).state is JobState.FAILED
    # The blocked barrier did not finish inside cancel_grace; release it now.
    assert rolled["n"] == 0
    release.set()
    deadline = time.time() + 5
    while rolled["n"] < 1 and time.time() < deadline:
        time.sleep(0.01)
    assert rolled["n"] == 1
    deadline = time.time() + 5
    while sidecar.exists() and time.time() < deadline:
        time.sleep(0.01)
    assert not sidecar.exists()
    # The late barrier exits inside cancel_grace after seeing the cancel
    # token; a second rollback must not happen or change the failed state.
    time.sleep(0.05)
    assert rolled["n"] == 1
    assert q.store.get(job.id).state is JobState.FAILED


def test_completion_barrier_gpu_lease_loss_rolls_back_sidecar(tmp_path):
    """N1: losing the GPU lease while mastering must roll back the sidecar."""

    class LosingGpuLeaseClient(FakeGpuLeaseClient):
        def heartbeat(self, lease_id, *, ttl=60.0):
            return False

    gpu = LosingGpuLeaseClient()
    cfg = SchedulerConfig(poll_interval=0.005, heartbeat_interval=0.01, cancel_grace=0.5)
    q, sched, eng, _ = build(tmp_path, MockEngine(render_seconds=0.0), gpu=gpu, cfg=cfg)
    sidecar = tmp_path / "out" / "render.sidecar.json"
    rolled = {"n": 0}
    started = threading.Event()

    class Prepared:
        def rollback(self):
            rolled["n"] += 1
            if sidecar.exists():
                sidecar.unlink()

    def barrier(job, result):
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text('{"status":"succeeded","audio_mastering":{"status":"normalized"}}', encoding="utf8")
        started.set()
        time.sleep(0.08)
        return Prepared()

    sched.before_complete = barrier
    _job, _ = q.submit(payload(), vram_mb=1024)
    out = sched.run_once()
    assert started.is_set()
    assert out.state == "lease_lost"
    assert rolled["n"] == 1
    assert not sidecar.exists()
    assert eng.free_calls == 1


def test_complete_cancel_race_settles_cancelled_and_rolls_back(tmp_path):
    """N2: a cancel landing while complete() writes must not strand the job."""
    cfg = SchedulerConfig(poll_interval=0.005, heartbeat_interval=0.02)
    q, sched, eng, _ = build(tmp_path, MockEngine(render_seconds=0.0), cfg=cfg)
    rolled = {"n": 0}

    class Prepared:
        def rollback(self):
            rolled["n"] += 1

    sched.before_complete = lambda job, result: Prepared()
    job, _ = q.submit(payload())
    store = q.store
    original = store.compare_and_set
    injected = {"n": 0}

    def racy_complete(target_job, expected_version):
        if target_job.state is JobState.SUCCEEDED and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(target_job.id)
            original(current.evolve(cancel_requested=True), current.version)
        return original(target_job, expected_version)

    store.compare_and_set = racy_complete
    out = sched.run_once()
    assert injected["n"] == 1
    assert out.state == "cancelled"
    assert rolled["n"] == 1
    assert eng.free_calls == 1
    stored = q.store.get(job.id)
    assert stored.state is JobState.CANCELLED
    assert stored.lease_token is None
    assert "cancelled" in (stored.last_error or "")


def test_rollback_failure_logs_warning_with_job_and_path(tmp_path, caplog):
    """P2-7: a failing rollback must not be swallowed silently."""
    cfg = SchedulerConfig(
        poll_interval=0.005,
        heartbeat_interval=0.02,
        job_timeout=0.05,
        cancel_grace=1.0,
    )
    q, sched, *_ = build(tmp_path, MockEngine(render_seconds=0.0), cfg=cfg)
    started = threading.Event()

    class Prepared:
        path = "/tmp/render.sidecar.json"

        def rollback(self):
            raise OSError("simulated rollback disk failure")

    def barrier(job, result):
        started.set()
        time.sleep(0.15)
        return Prepared()

    sched.before_complete = barrier
    job, _ = q.submit(payload())
    with caplog.at_level("WARNING", logger="app.jobs.scheduler"):
        out = sched.run_once()
    assert started.is_set()
    assert out.state == "timeout"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "rollback" in message
        and job.id in message
        and "/tmp/render.sidecar.json" in message
        and "simulated rollback disk failure" in message
        for message in messages
    )


def test_gpu_gate_defers_and_releases(tmp_path):
    gpu = FakeGpuLeaseClient()
    q, sched, eng, clock = build(tmp_path, gpu=gpu)
    held = gpu.acquire(__import__("app.jobs.gpu", fromlist=["LeaseRequest"]).LeaseRequest("train", 60 * GB, "exclusive"))
    j, _ = q.submit(payload(), vram_mb=14 * GB)
    assert sched.run_once() is None  # denied -> deferred, not failed
    stored = q.store.get(j.id)
    assert stored.state is JobState.QUEUED and stored.attempts == 0 and eng.render_calls == 0
    gpu.release(held.lease_id)
    clock.advance(10)
    assert sched.run_once().state == "succeeded"
    assert gpu.active() == []  # lease released


def test_gate_hook_blocks_heavy_jobs_while_light_allowed(tmp_path):
    q, sched, _eng, _ = build(tmp_path)
    sched.gate = lambda job: job.vram_mb < 12 * GB
    q.submit(payload("heavy"), priority=9, vram_mb=30 * GB)
    q.submit(payload("light"), priority=1, vram_mb=4 * GB)
    assert sched.run_until_idle()[0].job.payload["spec"]["prompt"] == "light"
    assert len(sched.run_until_idle()) == 0


def test_two_workers_never_double_claim(tmp_path):
    store = InMemoryJobStore()
    q = JobQueue(store, QueuePolicy(aging_interval=0))
    for _ in range(20):
        q.submit({})
    got, lock = [], threading.Lock()

    def work(name):
        while (c := q.claim_next(name)) is not None:
            with lock:
                got.append(c.id)

    ts = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(got) == 20 and len(set(got)) == 20


# ---- reconcile -------------------------------------------------------------
def test_reconcile_adopts_complete_output_without_regenerating(tmp_path):
    out = tmp_path / "out"
    q, _sched, eng, clock = build(tmp_path)
    j, _ = q.submit(payload())
    q.claim_next("w")  # running, then "crash"
    eng.render(RenderSpec(prompt="fox", output_dir=str(out), output_name=j.id))
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert report.adopted == [j.id] and report.requeued == []
    stored = q.store.get(j.id)
    assert stored.state is JobState.SUCCEEDED and stored.result["adopted"] is True


def test_reconcile_requeues_partials_and_reports_orphans(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    q, sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(payload())
    q.claim_next("w")
    (out / f"{j.id}.mp4.part").write_bytes(b"half")
    (out / f"{j.id}.mp4").write_bytes(b"video-without-sidecar")
    (out / "stranger.mp4").write_bytes(b"x")
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert report.requeued == [j.id] and len(report.partials_removed) == 2
    assert [Path(p).name for p in report.orphan_files] == ["stranger.mp4"]
    assert (out / "stranger.mp4").exists() and not (out / f"{j.id}.mp4").exists()
    assert q.store.get(j.id).state is JobState.QUEUED
    clock.advance(10)
    assert sched.run_once().state == "succeeded"
    r2 = reconcile_orphans(q.store, out, clock=clock, delete_orphan_files=True)
    assert r2.orphans_deleted and not (out / "stranger.mp4").exists()


def test_reconcile_respects_live_leases_and_busy_engine(tmp_path):
    q, _sched, _eng, clock = build(tmp_path, lease_ttl=30)
    a, _ = q.submit(payload())
    q.claim_next("w")
    r = reconcile_orphans(q.store, tmp_path / "out", clock=clock)  # lease still valid
    assert r == ReconcileReport()
    clock.advance(100)
    r = reconcile_orphans(q.store, tmp_path / "out", clock=clock, engine_busy=lambda job: True)
    assert r.still_running == [a.id] and q.store.get(a.id).state is JobState.RUNNING
    r = reconcile_orphans(q.store, tmp_path / "out", clock=clock)
    assert r.requeued == [a.id]


def test_reconcile_parks_after_repeated_orphaning(tmp_path):
    q, _sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(payload())
    for _ in range(3):
        clock.advance(100)
        q.claim_next("w")
        reconcile_orphans(q.store, tmp_path / "out", clock=clock, stale_all=True)
    assert q.store.get(j.id).state is JobState.PARKED


def first_frame_payload():
    return {
        "spec": RenderSpec(
            prompt="fox face closeup",
            frames=1,
            extra={"render_type": "first_frame"},
        ).to_dict()
    }


def test_output_suffixes_cover_png_and_orphan_scan_recognizes_png(tmp_path):
    assert ".png" in OUTPUT_SUFFIXES and ".mp4" in OUTPUT_SUFFIXES
    assert ".png.part" in OUTPUT_SUFFIXES
    out = tmp_path / "out"
    out.mkdir()
    q, _sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(first_frame_payload())
    q.claim_next("w")
    (out / f"{j.id}.png").write_bytes(b"png")
    (out / f"{j.id}.sidecar.json").write_text(
        json.dumps(
            {
                "schema": "tela.render.sidecar/1",
                "render_id": j.id,
                "job_id": j.id,
                "status": "succeeded",
            }
        ),
        encoding="utf-8",
    )
    (out / "stranger.png").write_bytes(b"orphan-png")
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert [Path(p).name for p in report.orphan_files] == ["stranger.png"]
    # Known job .sidecar.json maps back to the render stem, not an orphan.
    assert not any(p.endswith(".sidecar.json") for p in report.orphan_files)


def test_reconcile_adopts_first_frame_png_with_engine_sidecar(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    q, _sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(first_frame_payload())
    q.claim_next("w")
    (out / f"{j.id}.png").write_bytes(b"\x89PNG\r\n")
    (out / f"{j.id}.json").write_text(
        json.dumps({"complete": True, "frames": 1, "output": f"{j.id}.png"}),
        encoding="utf-8",
    )
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert report.adopted == [j.id] and report.requeued == []
    stored = q.store.get(j.id)
    assert stored.state is JobState.SUCCEEDED
    assert stored.result["adopted"] is True
    assert stored.result["output_path"].endswith(f"{j.id}.png")
    assert stored.result["sidecar_path"].endswith(f"{j.id}.json")


def test_reconcile_adopts_first_frame_png_with_generation_sidecar(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    q, _sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(first_frame_payload())
    q.claim_next("w")
    (out / f"{j.id}.png").write_bytes(b"\x89PNG\r\n")
    (out / f"{j.id}.sidecar.json").write_text(
        json.dumps(
            {
                "schema": "tela.render.sidecar/1",
                "render_id": j.id,
                "job_id": j.id,
                "status": "succeeded",
                "output": str(out / f"{j.id}.png"),
                "frames": 1,
            }
        ),
        encoding="utf-8",
    )
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert report.adopted == [j.id] and report.requeued == []
    stored = q.store.get(j.id)
    assert stored.state is JobState.SUCCEEDED
    assert stored.result["output_path"].endswith(f"{j.id}.png")
    assert stored.result["sidecar_path"].endswith(f"{j.id}.sidecar.json")
    assert report.orphan_files == []


def test_reconcile_requeues_and_cleans_first_frame_png_without_sidecar(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    q, _sched, _eng, clock = build(tmp_path)
    j, _ = q.submit(first_frame_payload())
    q.claim_next("w")
    (out / f"{j.id}.png.part").write_bytes(b"half")
    (out / f"{j.id}.png").write_bytes(b"png-without-sidecar")
    report = reconcile_orphans(q.store, out, clock=clock, stale_all=True)
    assert report.requeued == [j.id] and report.adopted == []
    assert sorted(Path(p).name for p in report.partials_removed) == [
        f"{j.id}.png",
        f"{j.id}.png.part",
    ]
    assert list(out.glob(f"{j.id}.*")) == []
    assert q.store.get(j.id).state is JobState.QUEUED
