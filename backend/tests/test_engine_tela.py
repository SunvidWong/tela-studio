import json

import httpx
import pytest

from app.engine.base import AudioMode, CancelToken, EngineAdapter, RenderSpec, Tri
from app.engine.mock import MockEngine
from app.engine.registry import EngineRegistry
from app.engine.tela import TelaAdapter, TelaCliAdapter, build_render_payload


def adapter(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return TelaAdapter("http://tela.test", client=client, **kw)


SPEC = RenderSpec(prompt="fox", refs=("a.png",), seed=3, lora=(("3dsrx", 0.8),), audio=AudioMode.NONE, output_name="j1")


def test_is_adapter():
    assert isinstance(adapter(lambda r: httpx.Response(200)), EngineAdapter)


def test_health_ok_and_down():
    ok = adapter(lambda r: httpx.Response(200, json={"status": "ok", "version": "0.5.20"}))
    h = ok.health()
    assert h.ok and h.detail["version"] == "0.5.20"
    assert not adapter(lambda r: httpx.Response(503, text="busy")).health().ok


def test_health_connect_error_and_timeout():
    def boom(req):
        raise httpx.ConnectError("refused")

    def slow(req):
        raise httpx.ReadTimeout("slow")

    assert adapter(boom).health().status == "unavailable"
    assert adapter(slow).health().status == "timeout"


def test_free():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"freed_mb": 12000})

    r = adapter(h).free()
    assert r.ok and r.freed_mb == 12000 and seen == [("POST", "/free")]
    assert not adapter(lambda r: httpx.Response(500, text="x")).free().ok


def test_render_payload_and_success():
    captured = {}

    def h(req):
        captured.update(json.loads(req.content))
        assert req.url.path == "/render"
        return httpx.Response(200, json={"output_path": "D:/out/j1.mp4", "frames": 294, "has_audio": False})

    res = adapter(h).render(SPEC)
    assert res.success and res.output_path == "D:/out/j1.mp4" and res.audio_present is False
    assert res.duration == pytest.approx(12.25)
    assert captured["ref"] == ["a.png"] and captured["seed"] == 3 and captured["audio"] == "none"
    assert captured["lora"] == [{"name": "3dsrx", "weight": 0.8}]


def test_audio_path_in_payload():
    s = RenderSpec(prompt="x", audio=AudioMode.PATH, audio_path="D:/a.wav")
    assert build_render_payload(s)["audio"] == "D:/a.wav"


@pytest.mark.parametrize(
    "status,code,retryable",
    [(422, "http_422", False), (400, "http_400", False), (503, "http_503", True), (500, "http_500", True), (507, "oom", True)],
)
def test_render_http_error_mapping(status, code, retryable):
    res = adapter(lambda r: httpx.Response(status, text="boom")).render(SPEC)
    assert not res.success and res.error_code == code and res.retryable is retryable


def test_render_timeout_and_connect_mapping():
    def timeout(req):
        raise httpx.ReadTimeout("t")

    def conn(req):
        raise httpx.ConnectError("c")

    t = adapter(timeout).render(SPEC)
    assert t.error_code == "timeout" and t.retryable
    assert adapter(conn).render(SPEC).error_code == "unavailable"


def test_render_bad_response_and_preflight_cancel():
    assert adapter(lambda r: httpx.Response(200, json={})).render(SPEC).error_code == "bad_response"
    assert adapter(lambda r: httpx.Response(200, text="not json")).render(SPEC).error_code == "bad_response"
    token = CancelToken()
    token.cancel()
    res = adapter(lambda r: pytest.fail("must not call")).render(SPEC, cancel=token)
    assert res.cancelled


def test_probe_marks_unknown_without_doctor():
    cap = adapter(lambda r: httpx.Response(200, json={"status": "ok", "version": "0.5.20"})).probe()
    assert cap.version == "0.5.20" and cap.verified is False
    assert cap.async_render is Tri.UNKNOWN and cap.cancel is Tri.UNKNOWN and cap.progress is Tri.UNKNOWN
    assert any("doctor" in n for n in cap.notes)


def test_probe_with_doctor_and_failures():
    doctor = {"version": "0.5.20", "features": {"audio_path": True, "sidecar": False}, "capabilities": {"cancel": True}}
    cap = adapter(lambda r: httpx.Response(200, json={"status": "ok"}), doctor_runner=lambda t: doctor).probe()
    assert cap.version == "0.5.20" and cap.features["audio_path"] is Tri.YES and cap.features["sidecar"] is Tri.NO
    assert cap.cancel is Tri.YES and cap.async_render is Tri.UNKNOWN and cap.doctor == doctor

    def bad_doctor(t):
        raise RuntimeError("no tela")

    cap2 = adapter(lambda r: httpx.Response(200, json={"status": "ok"}), doctor_runner=bad_doctor).probe()
    assert any("doctor --json failed" in n for n in cap2.notes)
    down = adapter(lambda r: httpx.Response(503)).probe()
    assert down.error and not down.verified


def test_cli_adapter_command_and_runner():
    calls = []

    def runner(args, env, timeout):
        calls.append((list(args), dict(env), timeout))
        return 0, "ok", ""

    cli = TelaCliAdapter(executable="tela.exe", env={"TELA_OUTPUT_DIR": "D:/out"}, runner=runner, timeout=99)
    s = RenderSpec(prompt="a b; rm -rf /", refs=("r.png",), seed=1, output_dir="D:/out", output_name="j")
    res = cli.render(s)
    args, env, timeout = calls[0]
    assert res.success and args[:2] == ["tela.exe", "render"] and "a b; rm -rf /" in args  # single list element
    assert args[args.index("--ref") + 1] == "r.png" and env == {"TELA_OUTPUT_DIR": "D:/out"} and timeout == 99
    assert res.output_path.replace("\\", "/").endswith("D:/out/j.mp4")

    fail = TelaCliAdapter(runner=lambda a, e, t: (3, "", "cuda oom")).render(s)
    assert not fail.success and fail.error_code == "exit_nonzero"


def test_cli_probe():
    cli = TelaCliAdapter(runner=lambda a, e, t: (0, json.dumps({"version": "0.5.20"}), ""))
    assert cli.probe().version == "0.5.20"
    assert TelaCliAdapter(runner=lambda a, e, t: (0, "garbage", "")).probe().error


def test_registry_snapshot():
    reg = EngineRegistry(clock=lambda: 100.0)
    good, bad = MockEngine("good"), MockEngine("bad")
    bad.healthy = False
    reg.register("good", good)
    reg.register("bad", bad)
    with pytest.raises(ValueError):
        reg.register("good", good)
    snaps = {d["id"]: d for d in reg.snapshot_dicts(refresh=True)}
    assert snaps["good"]["ok"] and snaps["good"]["capability"]["engine"] == "good"
    assert not snaps["bad"]["ok"] and snaps["bad"]["capability"] is None
    assert reg.ids() == ["bad", "good"] and snaps["good"]["checked_at"] == 100.0
    with pytest.raises(KeyError):
        reg.get("nope")
