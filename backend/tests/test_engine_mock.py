import json
import threading

import pytest

from app.engine.base import AudioMode, CancelToken, EngineAdapter, RenderSpec, Tri
from app.engine.mock import MockEngine


def spec(tmp_path, **kw):
    return RenderSpec(prompt="a fox", seed=7, output_dir=str(tmp_path), **kw)


def test_spec_defaults_and_validation():
    s = RenderSpec(prompt="x")
    assert (s.frames, s.fps, s.audio) == (294, 24, AudioMode.GENERATE)
    assert s.duration == pytest.approx(12.25)
    with pytest.raises(ValueError):
        RenderSpec(prompt="")
    with pytest.raises(ValueError):
        RenderSpec(prompt="x", audio="path")
    assert RenderSpec.from_dict({"prompt": "x", "weird": 1}).extra == {"weird": 1}
    assert RenderSpec.from_dict(s.to_dict()) == s


def test_mock_is_an_engine_adapter():
    assert isinstance(MockEngine(), EngineAdapter)


def test_success_writes_video_and_sidecar(tmp_path):
    eng = MockEngine()
    res = eng.render(spec(tmp_path, audio=AudioMode.NONE))
    assert res.success and res.frames == 294 and res.audio_present is False
    video, sidecar = tmp_path / res.output_path.split("/")[-1], res.sidecar_path
    assert video.exists() and video.stat().st_size > 0
    doc = json.loads(open(sidecar).read())
    assert doc["complete"] is True and doc["frames"] == 294 and doc["seed"] == 7
    assert not list(tmp_path.glob("*.part"))


def test_deterministic_output(tmp_path):
    a = MockEngine().render(spec(tmp_path / "a"))
    b = MockEngine().render(spec(tmp_path / "b"))
    assert a.metadata["spec_hash"] == b.metadata["spec_hash"]
    assert open(a.output_path, "rb").read() == open(b.output_path, "rb").read()


def test_output_name_respected(tmp_path):
    res = MockEngine().render(spec(tmp_path, output_name="job42"))
    assert (tmp_path / "job42.mp4").exists() and (tmp_path / "job42.json").exists()
    assert res.output_path.endswith("job42.mp4")


def test_fail_first_n_then_succeed(tmp_path):
    eng = MockEngine(fail_first=2)
    r1, r2, r3 = (eng.render(spec(tmp_path)) for _ in range(3))
    assert [r.success for r in (r1, r2, r3)] == [False, False, True]
    assert r1.error_code == "mock_failure" and r1.retryable
    assert eng.render_calls == 3


def test_fail_on_policy_non_retryable(tmp_path):
    eng = MockEngine(fail_on=lambda s, n: "bad prompt" if "fox" in s.prompt else None, fail_retryable=False)
    res = eng.render(spec(tmp_path))
    assert not res.success and res.retryable is False and res.error == "bad prompt"
    assert not list(tmp_path.iterdir())


def test_cancel_before_and_during(tmp_path):
    eng = MockEngine(render_seconds=5)
    token = CancelToken()
    token.cancel()
    assert eng.render(spec(tmp_path), cancel=token).cancelled

    token2 = CancelToken()
    threading.Timer(0.05, token2.cancel).start()
    res = eng.render(spec(tmp_path), cancel=token2)
    assert res.cancelled and res.elapsed < 2 and not list(tmp_path.iterdir())


def test_progress_callback_and_estimate(tmp_path):
    events = []
    eng = MockEngine(estimated_seconds=30)
    eng.render(spec(tmp_path), on_progress=lambda p, m: events.append(p))
    assert events[-1] == 1.0 and len(events) == 10
    assert eng.estimate(RenderSpec(prompt="x", frames=147)) == pytest.approx(15)


def test_probe_health_free():
    eng = MockEngine()
    cap = eng.probe()
    assert cap.verified and cap.cancel is Tri.YES and cap.to_dict()["cancel"] == "yes"
    eng.healthy = False
    assert eng.health().ok is False
    assert eng.free().ok and eng.free_calls == 1
