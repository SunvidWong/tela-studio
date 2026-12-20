import pytest

from app.jobs.memory_store import InMemoryJobStore
from app.jobs.models import InvalidTransition, Job, JobState, LeaseError, VersionConflict
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.sqlite_store import SqliteJobStore


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryJobStore()
    return SqliteJobStore(tmp_path / "q.db", table="job_queue")


def make(store, **policy):
    clock = Clock()
    return JobQueue(store, QueuePolicy(**policy), clock=clock), clock


def test_priority_order_and_fifo_tiebreak(store):
    q, clock = make(store, aging_interval=0)
    a, _ = q.submit({"n": "a"}, priority=1)
    clock.advance(1)
    b, _ = q.submit({"n": "b"}, priority=5)
    clock.advance(1)
    c, _ = q.submit({"n": "c"}, priority=5)
    assert [j.id for j in q.ranked()] == [b.id, c.id, a.id]


def test_aging_lets_old_low_priority_overtake(store):
    q, clock = make(store, aging_interval=10, aging_step=1, aging_cap=100)
    old, _ = q.submit({}, priority=0)
    clock.advance(100)  # +10 aging
    _new, _ = q.submit({}, priority=5)
    assert q.ranked()[0].id == old.id
    q2, c2 = make(InMemoryJobStore(), aging_interval=10, aging_cap=3)
    o, _ = q2.submit({}, priority=0)
    c2.advance(1000)
    assert q2.effective_priority(q2.store.get(o.id), c2()) == 3  # capped


def test_redo_priority_and_group_hook(store):
    q, _clock = make(store, aging_interval=0, redo_bonus=100, group_bonus=5)
    normal, _ = q.submit({}, priority=50, group_key="ckptA")
    other, _ = q.submit({}, priority=52, group_key="ckptB")
    redo, _ = q.submit({}, priority=0, is_redo=True)
    assert q.ranked()[0].id == redo.id
    q.cancel(redo.id)
    assert q.ranked()[0].id == other.id
    assert q.ranked(last_group="ckptA")[0].id == normal.id  # +5 beats +2 gap


def test_custom_group_scorer(store):
    q = JobQueue(store, QueuePolicy(aging_interval=0), clock=Clock(), group_scorer=lambda j, g: 1000 if j.group_key == "x" else 0)
    q.submit({}, priority=9)
    x, _ = q.submit({}, group_key="x")
    assert q.ranked()[0].id == x.id


def test_idempotency_key(store):
    q, _ = make(store)
    j1, created1 = q.submit({"a": 1}, idempotency_key="k")
    j2, created2 = q.submit({"a": 2}, idempotency_key="k")
    assert created1 and not created2 and j1.id == j2.id and len(store.list()) == 1


def test_claim_sets_lease_and_counts_attempt(store):
    q, clock = make(store, lease_ttl=30)
    _j, _ = q.submit({})
    c = q.claim_next("w1")
    assert c.state is JobState.RUNNING and c.attempts == 1 and c.lease_token and c.lease_expires_at == clock() + 30
    assert q.claim_next("w2") is None


def test_claim_accept_filter_skips(store):
    q, _ = make(store, aging_interval=0)
    big, _ = q.submit({}, priority=9, vram_mb=50000)
    small, _ = q.submit({}, priority=1, vram_mb=100)
    got = q.claim_next("w", accept=lambda j: j.vram_mb < 1000)
    assert got.id == small.id and store.get(big.id).state is JobState.QUEUED


def test_heartbeat_extends_and_validates(store):
    q, clock = make(store, lease_ttl=30)
    q.submit({})
    c = q.claim_next("w")
    clock.advance(20)
    h = q.heartbeat(c.id, c.lease_token)
    assert h.lease_expires_at == clock() + 30 and h.version == c.version + 1
    with pytest.raises(LeaseError):
        q.heartbeat(c.id, "wrong")
    with pytest.raises(VersionConflict):
        q.heartbeat(c.id, c.lease_token, expected_version=c.version)  # stale version
    clock.advance(100)
    with pytest.raises(LeaseError):
        q.heartbeat(c.id, c.lease_token)  # expired


def test_expected_version_on_complete(store):
    q, _ = make(store)
    q.submit({})
    c = q.claim_next("w")
    with pytest.raises(VersionConflict):
        q.complete(c.id, c.lease_token, {}, expected_version=c.version + 5)
    done = q.complete(c.id, c.lease_token, {"ok": True}, expected_version=c.version)
    assert done.state is JobState.SUCCEEDED and done.result == {"ok": True} and done.lease_token is None
    with pytest.raises(LeaseError):
        q.complete(c.id, c.lease_token, {})


def test_compare_and_set_conflict(store):
    q, _ = make(store)
    j, _ = q.submit({})
    store.compare_and_set(j.evolve(priority=3), j.version)
    with pytest.raises(VersionConflict):
        store.compare_and_set(j.evolve(priority=4), j.version)


def test_retry_backoff_then_parked_on_third_failure(store):
    q, clock = make(store, backoff_base=10, backoff_cap=1000)
    q.submit({})
    c = q.claim_next("w")
    f1 = q.fail(c.id, c.lease_token, "e1")
    assert f1.state is JobState.QUEUED and f1.available_at == clock() + 10
    assert q.claim_next("w") is None  # still backing off
    clock.advance(10)
    c = q.claim_next("w")
    f2 = q.fail(c.id, c.lease_token, "e2")
    assert f2.state is JobState.QUEUED and f2.available_at == clock() + 20  # exponential
    clock.advance(20)
    c = q.claim_next("w")
    f3 = q.fail(c.id, c.lease_token, "e3")
    assert f3.state is JobState.PARKED and f3.consecutive_failures == 3 and f3.last_error == "e3"
    assert q.claim_next("w") is None
    again = q.unpark(c.id)
    assert again.state is JobState.QUEUED and again.consecutive_failures == 0


def test_non_retryable_fails_immediately(store):
    q, _ = make(store)
    q.submit({})
    c = q.claim_next("w")
    assert q.fail(c.id, c.lease_token, "bad", retryable=False).state is JobState.FAILED


def test_success_resets_consecutive_failures(store):
    q, clock = make(store, backoff_base=1)
    q.submit({})
    c = q.claim_next("w")
    q.fail(c.id, c.lease_token, "x")
    clock.advance(5)
    c = q.claim_next("w")
    assert q.complete(c.id, c.lease_token).consecutive_failures == 0


def test_expired_lease_requeued_as_failure(store):
    q, clock = make(store, lease_ttl=10, backoff_base=1)
    q.submit({})
    c = q.claim_next("w")
    assert q.requeue_expired() == []
    clock.advance(11)
    out = q.requeue_expired()
    assert out[0].state is JobState.QUEUED and out[0].last_error == "lease expired"
    with pytest.raises(LeaseError):
        q.complete(c.id, c.lease_token)  # zombie worker rejected


def test_cancel_queued_and_running_and_defer(store):
    q, clock = make(store)
    a, _ = q.submit({})
    assert q.cancel(a.id).state is JobState.CANCELLED
    _b, _ = q.submit({})
    c = q.claim_next("w")
    assert q.cancel(c.id).cancel_requested is True and store.get(c.id).state is JobState.RUNNING
    assert q.mark_cancelled(c.id, c.lease_token).state is JobState.CANCELLED
    _d, _ = q.submit({})
    c2 = q.claim_next("w")
    deferred = q.defer(c2.id, c2.lease_token, 5)
    assert deferred.state is JobState.QUEUED and deferred.attempts == 0 and deferred.available_at == clock() + 5


def test_cancel_retries_after_concurrent_heartbeat(store):
    q, clock = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    orig = store.compare_and_set
    state = {"injected": 0}

    def racy(job, expected_version):
        if job.cancel_requested and state["injected"] == 0:
            state["injected"] += 1
            current = store.get(job.id)
            orig(current.evolve(heartbeat_at=clock()), current.version)
        return orig(job, expected_version)

    store.compare_and_set = racy
    cancelled = q.cancel(c.id)
    assert cancelled.cancel_requested is True
    assert state["injected"] == 1
    stored = store.get(c.id)
    assert stored.state is JobState.RUNNING and stored.cancel_requested is True


def test_heartbeat_retries_after_concurrent_cancel_flag(store):
    q, clock = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    orig = store.compare_and_set
    state = {"injected": 0}

    def racy(job, expected_version):
        if (
            state["injected"] == 0
            and job.heartbeat_at == clock()
            and job.cancel_requested is False
        ):
            state["injected"] += 1
            current = store.get(job.id)
            orig(current.evolve(cancel_requested=True), current.version)
        return orig(job, expected_version)

    store.compare_and_set = racy
    beaten = q.heartbeat(c.id, c.lease_token)
    assert state["injected"] == 1
    assert beaten.cancel_requested is True
    assert beaten.heartbeat_at == clock()


def test_complete_settles_pending_cancel_as_cancelled(store):
    q, _ = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    assert q.cancel(c.id).cancel_requested is True
    settled = q.complete(c.id, c.lease_token, {"ok": True})
    assert settled.state is JobState.CANCELLED
    assert settled.result is None
    stored = store.get(c.id)
    assert stored.state is JobState.CANCELLED and stored.last_error == "cancelled"


def test_complete_retries_after_concurrent_cancel_and_settles_cancelled(store):
    q, _clock = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    original = store.compare_and_set
    injected = {"n": 0}

    def racy(job, expected_version):
        if job.state is JobState.SUCCEEDED and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(job.id)
            original(current.evolve(cancel_requested=True), current.version)
        return original(job, expected_version)

    store.compare_and_set = racy
    settled = q.complete(c.id, c.lease_token, {"ok": True})
    assert injected["n"] == 1
    assert settled.state is JobState.CANCELLED
    stored = store.get(c.id)
    assert stored.state is JobState.CANCELLED
    assert stored.cancel_requested is True
    assert stored.lease_token is None


def test_mark_cancelled_retries_after_concurrent_cancel_flag(store):
    q, _ = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    original = store.compare_and_set
    injected = {"n": 0}

    def racy(job, expected_version):
        if job.state is JobState.CANCELLED and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(job.id)
            original(current.evolve(cancel_requested=True), current.version)
        return original(job, expected_version)

    store.compare_and_set = racy
    settled = q.mark_cancelled(c.id, c.lease_token)
    assert injected["n"] == 1
    assert settled.state is JobState.CANCELLED
    stored = store.get(c.id)
    assert stored.state is JobState.CANCELLED and stored.lease_token is None


def test_fail_retries_after_concurrent_cancel_and_settles_cancelled(store):
    q, _ = make(store)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    original = store.compare_and_set
    injected = {"n": 0}

    def racy(job, expected_version):
        if job.state is not JobState.RUNNING and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(job.id)
            original(current.evolve(cancel_requested=True), current.version)
        return original(job, expected_version)

    store.compare_and_set = racy
    failed = q.fail(c.id, c.lease_token, "boom", retryable=False)
    assert injected["n"] == 1
    assert failed.state is JobState.CANCELLED
    stored = store.get(c.id)
    assert stored.state is JobState.CANCELLED
    assert stored.last_error == "cancelled"
    assert stored.lease_token is None


def test_fail_retries_after_concurrent_metadata_update(store):
    q, clock = make(store, backoff_base=1)
    _j, _ = q.submit({})
    c = q.claim_next("w")
    original = store.compare_and_set
    injected = {"n": 0}

    def racy(job, expected_version):
        if job.state is not JobState.RUNNING and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(job.id)
            original(current.evolve(priority=5), current.version)
        return original(job, expected_version)

    store.compare_and_set = racy
    failed = q.fail(c.id, c.lease_token, "boom", retryable=True)
    assert injected["n"] == 1
    assert failed.state is JobState.QUEUED
    assert failed.available_at == clock() + 1
    assert store.get(c.id).state is JobState.QUEUED


def test_invalid_transition():
    j = Job(id="x", state=JobState.SUCCEEDED)
    with pytest.raises(InvalidTransition):
        j.evolve(state=JobState.RUNNING)


def test_sqlite_persists_and_validates_table(tmp_path):
    p = tmp_path / "p.db"
    s1 = SqliteJobStore(p)
    q = JobQueue(s1, clock=Clock())
    j, _ = q.submit({"x": 1}, idempotency_key="k")
    s1.close()
    s2 = SqliteJobStore(p)
    assert s2.get(j.id).payload == {"x": 1} and s2.find_by_idempotency_key("k").id == j.id
    with pytest.raises(ValueError):
        SqliteJobStore(tmp_path / "z.db", table="bad; drop")
    assert SqliteJobStore(tmp_path / "z.db", table="my_jobs").list() == []
