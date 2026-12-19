from app.jobs.gpu import LIGHT_LIMIT_MB, FakeGpuLeaseClient, LeaseRequest, check_admission

GB = 1024


def req(vram, mode="shared", tag="", owner="o"):
    return LeaseRequest(owner, vram * GB, mode, False, tag)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_render_allows_only_light_tasks_alongside():
    gpu = FakeGpuLeaseClient()
    assert gpu.acquire(req(14, tag="render"))
    assert gpu.acquire(req(8, tag="vlm"))  # <12GB OK
    assert gpu.acquire(req(11, tag="tts"))
    assert gpu.acquire(req(30, tag="ollama")) is None  # >=12GB denied during render
    assert gpu.acquire(req(14, tag="render")) is None  # single render
    assert "render active" in gpu.denials[0]


def test_heavy_allowed_when_no_render():
    gpu = FakeGpuLeaseClient()
    assert gpu.acquire(req(30, tag="ollama"))
    assert gpu.acquire(req(14, tag="render"))  # render itself fits next to resident text model


def test_exclusive_requires_idle_and_blocks_others():
    gpu = FakeGpuLeaseClient()
    a = gpu.acquire(req(2))
    assert gpu.acquire(req(60, "exclusive")) is None
    gpu.release(a.lease_id)
    ex = gpu.acquire(req(60, "exclusive"))
    assert ex and gpu.acquire(req(1)) is None
    gpu.release(ex.lease_id)
    assert gpu.acquire(req(1))


def test_vram_budget_and_light_limit_boundary():
    ok, _ = check_admission([], req(80))
    assert ok
    ok, why = check_admission([req(80)], req(10))
    assert not ok and "budget" in why
    ok, _ = check_admission([req(14, tag="render")], LeaseRequest("o", LIGHT_LIMIT_MB - 1, "shared", False, "x"))
    assert ok
    ok, _ = check_admission([req(14, tag="render")], LeaseRequest("o", LIGHT_LIMIT_MB, "shared", False, "x"))
    assert not ok


def test_lease_expiry_reclaimed_and_heartbeat():
    clock = Clock()
    gpu = FakeGpuLeaseClient(clock=clock)
    a = gpu.acquire(req(14, tag="render"), ttl=10)
    clock.t = 8
    assert gpu.heartbeat(a.lease_id, ttl=10)
    clock.t = 15
    assert len(gpu.active()) == 1  # extended to 18
    clock.t = 19
    assert gpu.active() == [] and not gpu.heartbeat(a.lease_id)
    assert gpu.acquire(req(60, "exclusive"))
