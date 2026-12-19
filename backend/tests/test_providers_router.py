import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.providers.base import (
    BudgetExceeded,
    DataEgressBlocked,
    ModelNotAllowed,
    ProviderError,
    ReconciliationRequired,
    SnapshotMismatch,
    Usage,
)
from app.providers.fake import FakeProvider
from app.providers.ledger import Budget, InMemoryLedger, Price, SqliteLedger
from app.providers.router import ProviderRouter
from app.providers.routing import SeriesPolicy, Target, TaskRoute

MSG = [{"role": "user", "content": "hi"}]
TASK = "review.vlm"
OK = SeriesPolicy({"remote"}, {"text"})
REMOTE = Target("remote", "m", price=Price(1, 2))
LOCAL = Target("local", "m")


def setup_router(
    *targets, local_only=False, error=None, snapshot=None, budget=Budget()
):
    remote = FakeProvider(
        "remote", ["m"], local=False, error=error, model_snapshot=snapshot
    )
    local = FakeProvider("local", ["m"])
    router = ProviderRouter(
        {"local": local, "remote": remote},
        {TASK: TaskRoute(targets, local_only, budget)},
        InMemoryLedger(),
    )
    return router, remote, local


def call(router, policy=OK, **kwargs):
    return router.call(
        TASK, MSG, {"text"}, policy, episode="e", estimate=Usage(4, 3), **kwargs
    )


@pytest.mark.parametrize(
    "policy",
    [
        SeriesPolicy(),
        SeriesPolicy({"wrong"}, {"text"}),
        SeriesPolicy({"remote"}, {"frames"}),
        SeriesPolicy({"remote"}, {"text"}, True),
    ],
)
def test_denied(policy):
    r, p, _ = setup_router(REMOTE)
    with pytest.raises(DataEgressBlocked):
        call(r, policy)
    assert not p.calls and not r.ledger.records()


def test_local_only():
    r, p, local = setup_router(REMOTE, LOCAL, local_only=True)
    assert call(r).provider_id == "local"
    assert (
        not p.calls and local.calls == 1 and r.events[0]["type"] == "model.downgraded"
    )
    r, p, local = setup_router(LOCAL, REMOTE, local_only=True)
    local.error = ProviderError()
    with pytest.raises(ProviderError):
        call(r)
    assert not p.calls


def test_frames_and_model():
    r, p, _ = setup_router(REMOTE)
    with pytest.raises(DataEgressBlocked):
        call(r, frames=[b"image"])
    assert not p.calls
    r, _, _ = setup_router(Target("local", "other"))
    with pytest.raises(ModelNotAllowed):
        call(r)


def test_success():
    r, _, _ = setup_router(REMOTE)
    result = call(r, SeriesPolicy({"remote"}, {"text", "frames"}), frames=[b"image"])
    (rec,) = r.ledger.records()
    assert result.cost_estimate == r.ledger.usage() == 4 and rec["estimated_cost"] == 10
    assert rec["model_snapshot"] == "m" and result.request_id == rec["request_id"]
    assert json.loads(rec["data_types_sent"]) == ["frames", "text"]
    assert len(rec["content_hash"]) == 64
    assert json.loads(rec["usage"])["input_tokens"] == 2


def test_snapshot():
    r, _, _ = setup_router(REMOTE, LOCAL, snapshot="changed")
    with pytest.raises(SnapshotMismatch):
        call(r)
    assert r.events[0]["actual"] == "changed" and r.ledger.usage() == 4
    assert r.ledger.records()[0]["status"] == "mismatch"


def test_failure():
    r, _, _ = setup_router(REMOTE, LOCAL, error=ProviderError())
    events = []
    r.emit = events.append
    assert call(r).provider_id == "local"
    assert events[0]["type"] == "model.downgraded"
    assert [x["status"] for x in r.ledger.records()] == ["failed", "ok"]


def test_timeout():
    r, _, local = setup_router(REMOTE, LOCAL, error=ReconciliationRequired())
    with pytest.raises(ReconciliationRequired):
        call(r)
    assert not local.calls and r.ledger.usage() == 10
    r.ledger.settle(r.ledger.records()[0]["call_id"], 3)
    assert r.ledger.usage() == 3


def test_call_cap():
    r, p, _ = setup_router(REMOTE, budget=Budget(per_call=9))
    with pytest.raises(BudgetExceeded):
        call(r)
    assert not p.calls


@pytest.mark.parametrize("memory", [True, False])
def test_ledger(tmp_path, memory):
    db = (
        InMemoryLedger()
        if memory
        else SqliteLedger(sqlite3.connect(tmp_path / "calls.db"))
    )

    def reserve(ep, cost):
        return db.preauthorize(
            episode=ep,
            estimated_cost=cost,
            provider="audio",
            model="x",
            budget=Budget(8, 10),
        )

    cid = reserve("a", 8)
    with pytest.raises(BudgetExceeded):
        reserve("a", 1)
    with pytest.raises(BudgetExceeded):
        reserve("b", 3)
    usage = Usage(seconds=2)
    db.settle(cid, Price(second=2, call=1).cost(usage), usage=usage)
    with pytest.raises(ProviderError):
        db.settle(cid, 0)
    reserve("b", 5)
    assert db.usage() == 10 and db.usage(episode="a") == 5
    db.db.close()


def test_atomic(tmp_path):
    path = tmp_path / "calls.db"

    def reserve(_):
        conn = sqlite3.connect(path)
        try:
            SqliteLedger(conn).preauthorize(
                episode="a",
                provider="p",
                model="m",
                estimated_cost=1,
                budget=Budget(per_day=2),
            )
            return 1
        except BudgetExceeded:
            return 0
        finally:
            conn.close()

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(reserve, range(10))) == 2
