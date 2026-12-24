"""Tests for the async tela serve process manager (``app.engine.tela_serve``).

Everything is exercised with injected fakes (spawn, health probe, clock,
sleep, port check) or a harmless local Python child process; no GPU, tela
binary or real network listener is required.
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.engine.tela_serve import (
    MAX_READY_TIMEOUT,
    HealthProbe,
    LogRing,
    TelaServeError,
    TelaServeManager,
    TelaServeProfile,
    bind_windows_job,
    build_serve_command,
    build_serve_env,
    check_health_http,
    default_kill_tree,
    merge_env,
    parse_windows_excluded_port_ranges,
    pick_serve_port,
    profile_secrets,
    redact_command,
    redact_text,
    serve_profile_from_env,
    strip_ansi,
    wait_for_ready,
    windows_process_handle,
    windows_taskkill_argv,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += max(0.0, seconds)


class FakeStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = list(chunks)

    async def read(self, n: int = 4096) -> bytes:
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""


class FakeProc:
    def __init__(
        self,
        pid: int = 1234,
        chunks: list[bytes] | None = None,
        exit_code: int | None = None,
        *,
        stubborn: bool = False,
        exit_delay: float = 0.0,
    ) -> None:
        self.pid = pid
        self.returncode = exit_code
        self.stdout = FakeStream(chunks or [])
        self.terminated = False
        self.killed = False
        self.stubborn = stubborn
        self.exit_delay = max(0.0, float(exit_delay))
        self._done = asyncio.Event()
        if exit_code is not None:
            self._done.set()

    async def wait(self) -> int | None:
        await self._done.wait()
        return self.returncode

    def _finish(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
        self._done.set()

    def terminate(self) -> None:
        self.terminated = True
        if self.stubborn:
            return
        if self.exit_delay > 0 and self.returncode is None:
            asyncio.get_running_loop().call_later(self.exit_delay, self._finish, -15)
            return
        self._finish(-15)

    def kill(self) -> None:
        self.killed = True
        self._finish(-9)


class FakeJob:
    """Minimal Windows Job Object double for lifecycle assertions."""

    def __init__(self, *, fail_assign: bool = False, procs: list[FakeProc] | None = None) -> None:
        self.fail_assign = fail_assign
        self.procs = list(procs or [])
        self.assign_calls: list[int] = []
        self.resume_calls: list[int] = []
        self.terminated = 0
        self.closed = 0
        self.handle = 1

    def assign(self, handle: int) -> None:
        if self.fail_assign:
            raise OSError("assign failed")
        self.assign_calls.append(handle)

    def resume(self, handle: int) -> None:
        self.resume_calls.append(handle)

    def terminate(self, exit_code: int = 1) -> bool:
        self.terminated += 1
        for proc in self.procs:
            if proc.returncode is None:
                proc.returncode = -exit_code
            proc._done.set()
        return True

    def close(self) -> None:
        self.closed += 1


def make_spawner(factory):
    calls: list[tuple[list[str], dict[str, str], object]] = []

    async def spawn(argv, env, cwd):
        calls.append((list(argv), dict(env), cwd))
        return factory(len(calls)), None

    return spawn, calls


def ready_after(polls_needed: int, status: str = "loading"):
    state = {"polls": 0}

    async def probe(base_url: str) -> HealthProbe:
        state["polls"] += 1
        if state["polls"] > polls_needed:
            return HealthProbe(True, "ready")
        return HealthProbe(False, status, "not ready yet")

    return probe


async def noop_kill_tree(pid: int) -> None:
    """Never signal a real PID from tests that use FakeProc pids."""
    return None


# ---------------------------------------------------------------------------
# profile / argv / env
# ---------------------------------------------------------------------------
def test_profile_validation_and_key():
    with pytest.raises(ValueError):
        TelaServeProfile(preset="a.txt", checkpoint="b.safetensors")
    with pytest.raises(ValueError):
        TelaServeProfile(port=0)
    with pytest.raises(ValueError):
        TelaServeProfile(port=70000)
    with pytest.raises(ValueError):
        TelaServeProfile(vram_budget="lots")
    with pytest.raises(ValueError):
        TelaServeProfile(gpu_limit=0)
    with pytest.raises(ValueError):
        TelaServeProfile(crf=52)
    with pytest.raises(ValueError):
        TelaServeProfile(pix_fmt="nv12")
    with pytest.raises(ValueError):
        TelaServeProfile(ready_timeout=MAX_READY_TIMEOUT + 1)
    with pytest.raises(ValueError):
        TelaServeProfile(ready_timeout=0)

    base = TelaServeProfile(preset="p.txt", models_dir="M")
    same = TelaServeProfile(preset="p.txt", models_dir="M", port=9999, ready_timeout=5)
    assert base.key() == same.key()
    for changed in (
        TelaServeProfile(preset="other.txt", models_dir="M"),
        TelaServeProfile(preset="p.txt", models_dir="M2"),
        TelaServeProfile(preset="p.txt", models_dir="M", spark=True),
        TelaServeProfile(preset="p.txt", models_dir="M", vram_budget="auto"),
        TelaServeProfile(preset="p.txt", models_dir="M", allow_local_paths=True),
        TelaServeProfile(preset="p.txt", models_dir="M", quant=(("text", "int8"),)),
        TelaServeProfile(preset="p.txt", models_dir="M", loras=(("l.safetensors", 0.8, "fold"),)),
        TelaServeProfile(preset="p.txt", models_dir="M", env=(("FOO", "1"),)),
        TelaServeProfile(preset="p.txt", models_dir="M", gpu_index=1),
        TelaServeProfile(preset="p.txt", models_dir="M", cache_dir="C:/cache"),
    ):
        assert changed.key() != base.key()

    summary = TelaServeProfile(
        preset="p.txt", env=(("FOO", "1"), ("TELA_API_KEY", "secret-value"))
    ).summary()
    assert summary["env_keys"] == ["FOO", "TELA_API_KEY"]
    assert "secret-value" not in str(summary)
    assert "env" not in summary


def test_profile_from_mapping_normalises_quant_loras_env():
    profile = TelaServeProfile.from_mapping(
        {
            "preset": "D:/presets/demo.txt",
            "host": "127.0.0.1",
            "port": 9000,
            "quant": {"text": "int8", "vae-video-enc": "w4a8"},
            "loras": [{"name": "3dsrx", "weight": 0.8, "mode": "fold"}],
            "env": {"Z": "1", "A": "2"},
            "extra_args": ["--allow-legacy-render"],
            "ready_timeout": 120,
            "unknown_field": "ignored",
        }
    )
    assert profile.preset == "D:/presets/demo.txt"
    assert profile.port == 9000
    assert profile.quant == (("text", "int8"), ("vae-video-enc", "w4a8"))
    assert profile.loras == (("3dsrx", 0.8, "fold"),)
    assert profile.env == (("A", "2"), ("Z", "1"))
    assert profile.extra_args == ("--allow-legacy-render",)
    assert profile.ready_timeout == 120


def test_build_serve_command_preserves_windows_paths_and_flags():
    profile = TelaServeProfile(
        preset=r"D:\TelaStudio\config\tela-presets\m0-fl2va-pruned-int8.txt",
        models_dir=r"D:\TelaStudio\models\h3",
        host="127.0.0.1",
        port=18767,
        vram_budget="auto",
        spark=True,
        spark_reblock_reuse=True,
        preload_codecs=True,
        allow_local_paths=True,
        gpu_limit=90,
        text_encoder=r"D:\TelaStudio\models\h3\text_encoders\te.safetensors",
        quant=(("text", "int8"), ("vae-video-enc", "w4a8")),
        loras=((r"D:\TelaStudio\models\lora\pika.safetensors", 0.8, "fold"), ("3dsrx", 1.0, None)),
        crf=18,
        pix_fmt="yuv420p",
        extra_args=("--preload",),
    )
    argv = build_serve_command(profile, r"D:\TelaStudio\tools\tela\bin\tela.exe")
    assert argv[:3] == [r"D:\TelaStudio\tools\tela\bin\tela.exe", "serve", "--models"]
    assert r"D:\TelaStudio\models\h3" in argv
    assert argv[argv.index("--preset") + 1] == profile.preset
    assert argv[argv.index("--listen") + 1] == "127.0.0.1:18767"
    assert argv[argv.index("--vram-budget") + 1] == "auto"
    assert argv[argv.index("--spark") + 1] == "on"
    pairs = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
    assert ("--spark-reblock-reuse", "--preload-codecs") in pairs
    assert argv.count("--allow-local-paths") == 1
    assert argv[argv.index("--gpu-limit") + 1] == "90"
    assert argv[argv.index("--text-encoder") + 1] == profile.text_encoder
    assert [argv[i + 1] for i, v in enumerate(argv) if v == "--quant"] == ["text=int8", "vae-video-enc=w4a8"]
    assert [argv[i + 1] for i, v in enumerate(argv) if v == "--lora"] == [
        r"D:\TelaStudio\models\lora\pika.safetensors:0.8:fold",
        "3dsrx:1",
    ]
    assert argv[argv.index("--crf") + 1] == "18"
    assert argv[argv.index("--pix-fmt") + 1] == "yuv420p"
    assert argv[-1] == "--preload"

    checkpoint = build_serve_command(TelaServeProfile(checkpoint="C:/w/ckpt.safetensors", spark=False), "tela")
    assert checkpoint[:2] == ["tela", "serve"]
    assert checkpoint[checkpoint.index("--checkpoint") + 1] == "C:/w/ckpt.safetensors"
    assert checkpoint[checkpoint.index("--spark") + 1] == "off"
    assert "--preset" not in checkpoint
    default = build_serve_command(TelaServeProfile(), "tela")
    assert "--preset" not in default and "--checkpoint" not in default

    with pytest.raises(ValueError):
        build_serve_command(TelaServeProfile(), "   ")
    assert redact_command(["tela", "serve", "--api-key", "sk-secret", "--api-key=t2", "x"]) == [
        "tela",
        "serve",
        "--api-key",
        "***",
        "--api-key=***",
        "x",
    ]


def test_build_serve_env_and_merge_env():
    profile = TelaServeProfile(
        gpu_index=1,
        cache_dir=r"D:\cache\tela",
        env=(("FOO", "1"), ("NO_COLOR", "0")),
    )
    env = build_serve_env(profile, base_env={"PATH": "/bin", "TELA_CACHE": "old"}, platform="linux")
    assert env["PATH"] == "/bin"
    assert env["TELA_CACHE"] == r"D:\cache\tela"
    assert env["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert env["CUDA_VISIBLE_DEVICES"] == "1"
    assert env["FOO"] == "1"
    assert env["NO_COLOR"] == "0"  # explicit profile env wins over default

    merged = merge_env({"no_color": "old", "Keep": "x"}, {"NO_COLOR": "1"}, case_insensitive=True)
    assert "no_color" not in merged and merged["NO_COLOR"] == "1" and merged["Keep"] == "x"
    posix = merge_env({"no_color": "old"}, {"NO_COLOR": "1"}, case_insensitive=False)
    assert posix["no_color"] == "old" and posix["NO_COLOR"] == "1"


def test_serve_profile_from_env_and_default_executable(monkeypatch):
    for name in list(os.environ):
        if name.startswith("TELA_SERVE_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELA_SERVE_PRESET", "D:/p.txt")
    monkeypatch.setenv("TELA_SERVE_CHECKPOINT", "ignored.safetensors")
    monkeypatch.setenv("TELA_SERVE_PORT", "18767")
    monkeypatch.setenv("TELA_SERVE_HOST", "127.0.0.1")
    monkeypatch.setenv("TELA_SERVE_SPARK", "on")
    monkeypatch.setenv("TELA_SERVE_ALLOW_LOCAL_PATHS", "true")
    monkeypatch.setenv("TELA_SERVE_READY_TIMEOUT", "120")
    monkeypatch.setenv("TELA_SERVE_EXECUTABLE", "/opt/tela/bin/tela")
    profile = serve_profile_from_env()
    assert profile.preset == "D:/p.txt" and profile.checkpoint is None
    assert profile.port == 18767
    assert profile.spark is True
    assert profile.allow_local_paths is True
    assert profile.ready_timeout == 120
    assert TelaServeManager(health_probe=ready_after(0)).executable == "/opt/tela/bin/tela"

    monkeypatch.setenv("TELA_SERVE_PORT", "nope")
    monkeypatch.setenv("TELA_SERVE_READY_TIMEOUT", "1000")
    monkeypatch.setenv("TELA_SERVE_GPU_LIMIT", "150")
    monkeypatch.delenv("TELA_SERVE_PRESET")
    monkeypatch.delenv("TELA_SERVE_CHECKPOINT")
    # Missing preset/checkpoint is allowed; out-of-range numbers fall back to defaults.
    live = serve_profile_from_env()
    assert live.port == 8765 and live.ready_timeout == 900
    assert live.preset is None and live.checkpoint is None
    assert live.gpu_limit is None


# ---------------------------------------------------------------------------
# port selection / netsh parsing
# ---------------------------------------------------------------------------
def test_parse_windows_excluded_port_ranges():
    text = """
Protocol tcp Port Exclusion Ranges

Start Port    End Port
----------    --------
    50000       50059
    5357        5357
中文标题
    abc         def
"""
    assert parse_windows_excluded_port_ranges(text) == ((5357, 5357), (50000, 50059))
    assert parse_windows_excluded_port_ranges("") == ()


def test_pick_serve_port_fallback_reserved_and_exhaustion():
    free = {8765, 8767}
    assert pick_serve_port(8765, is_free=lambda p: p in free) == 8765
    assert pick_serve_port(8765, is_free=lambda p: p in {8767}) == 8767
    assert pick_serve_port(
        8765, is_free=lambda p: True, reserved={8765}, reserved_ranges=((8766, 8767),)
    ) == 8768
    with pytest.raises(TelaServeError) as excinfo:
        pick_serve_port(8765, is_free=lambda p: False, attempts=3)
    err = excinfo.value
    assert err.code == "port_unavailable" and err.status == 503
    assert err.detail["tried_ports"] == [8765, 8766, 8767]
    assert err.detail["explanation"]["hints"]
    with pytest.raises(TelaServeError) as invalid:
        pick_serve_port(0, is_free=lambda p: True)
    assert invalid.value.code == "invalid_profile" and invalid.value.status == 422


# ---------------------------------------------------------------------------
# log ring / health polling
# ---------------------------------------------------------------------------
def test_log_ring_splits_cr_ansi_and_bounds_size():
    ring = LogRing(capacity=4, max_line_chars=30)
    ring.feed("\x1b[32mline1\x1b[0m\r\nprogress 10\rprogress 20\n")
    ring.feed("line4\nline5\nline6\npartial")
    assert ring.flush() == ["partial"]
    lines = ring.lines()
    assert len(lines) == 4
    assert ring.dropped == 3
    assert lines == ["line4", "line5", "line6", "partial"]
    roomy = LogRing(capacity=10)
    roomy.feed("\x1b[32mline1\x1b[0m\r\nprogress 10\rprogress 20\n")
    assert roomy.lines() == ["line1", "progress 10", "progress 20"]
    assert strip_ansi("\x1b[1;31mred\x1b[0m") == "red"
    assert "\x1b" not in ring.text()

    long_ring = LogRing(capacity=2, max_line_chars=10)
    long_ring.feed("abcdefghijklmnop\n")
    assert long_ring.lines() == ["abcdefg..."]
    long_ring.clear()
    assert long_ring.lines() == [] and len(long_ring) == 0


async def test_wait_for_ready_backoff_success_and_timeout():
    clock = FakeClock()
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        clock.advance(seconds)
        await asyncio.sleep(0)

    probe, polls = await wait_for_ready(
        "http://tela.test",
        timeout=10,
        probe=ready_after(2),
        clock=clock.now,
        sleep=sleep,
        initial=1.0,
        factor=1.5,
        cap=2.0,
    )
    assert probe.ok is True and polls == 3
    assert delays == [1.0, 1.5]
    assert clock.t == 2.5

    clock2 = FakeClock()

    async def sleep2(seconds: float) -> None:
        clock2.advance(seconds)
        await asyncio.sleep(0)

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "loading", "still loading")

    with pytest.raises(TelaServeError) as excinfo:
        await wait_for_ready(
            "http://tela.test",
            timeout=3,
            probe=never_ready,
            clock=clock2.now,
            sleep=sleep2,
            initial=1.0,
            factor=1.5,
            cap=5.0,
        )
    err = excinfo.value
    assert err.code == "ready_timeout"
    assert err.detail["polls"] == 4
    assert err.detail["last_status"] == "loading"
    assert clock2.t >= 3.0

    clock3 = FakeClock()
    with pytest.raises(TelaServeError):
        await wait_for_ready(
            "http://tela.test",
            timeout=0,
            probe=never_ready,
            clock=clock3.now,
            sleep=lambda s: asyncio.sleep(0),
        )


async def test_wait_for_ready_clamps_timeout_to_900():
    clock = FakeClock()
    calls = {"n": 0}

    async def probe(base_url: str) -> HealthProbe:
        calls["n"] += 1
        return HealthProbe(False, "loading", "still loading")

    async def sleep(seconds: float) -> None:
        clock.advance(seconds)
        await asyncio.sleep(0)

    with pytest.raises(TelaServeError) as excinfo:
        await wait_for_ready(
            "http://tela.test",
            timeout=100000,
            probe=probe,
            clock=clock.now,
            sleep=sleep,
            cap=60.0,
        )
    assert excinfo.value.detail["timeout"] == MAX_READY_TIMEOUT
    assert clock.t <= MAX_READY_TIMEOUT + 60.0
    assert calls["n"] >= 2


async def test_check_health_http_ready_rule_and_errors():
    responses = [
        httpx.Response(200, json={"status": "ready", "ready": True, "ok": True}),
        httpx.Response(200, json={"status": "loading", "ready": False}),
        httpx.Response(200, json={"status": "ready", "ready": True, "ok": False}),
        httpx.Response(503, json={"error": "loading"}),
        httpx.Response(200, text="not json"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    transport = httpx.MockTransport(handler)
    ok = await check_health_http("http://tela.test", transport=transport)
    assert ok.ok is True and ok.status == "ready"
    assert (await check_health_http("http://tela.test", transport=transport)).ok is False
    assert (await check_health_http("http://tela.test", transport=transport)).ok is False
    err = await check_health_http("http://tela.test", transport=transport)
    assert err.ok is False and err.status == "503"
    bad = await check_health_http("http://tela.test", transport=transport)
    assert bad.ok is False and bad.status == "bad_response"


# ---------------------------------------------------------------------------
# manager lifecycle with fake process / probe
# ---------------------------------------------------------------------------
def make_manager(
    proc_factory,
    *,
    probe=None,
    clock=None,
    port_free=None,
    profile_default=None,
    **kwargs,
):
    fake_clock = clock or FakeClock()

    async def sleep(seconds: float) -> None:
        fake_clock.advance(seconds)
        await asyncio.sleep(0)

    spawn, calls = make_spawner(proc_factory)
    manager = TelaServeManager(
        executable="tela",
        default_profile=profile_default,
        spawn=spawn,
        health_probe=probe or ready_after(0),
        clock=fake_clock.now,
        wait_clock=fake_clock.now,
        wait_sleep=sleep,
        is_port_free=port_free or (lambda host, port: True),
        base_env={"BASE": "1"},
        kill_tree=kwargs.pop("kill_tree", noop_kill_tree),
        **kwargs,
    )
    return manager, calls, fake_clock


async def test_manager_start_reuses_same_profile_and_restarts_on_change():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=1000 + i, chunks=[b"loading weights\n"])
        procs.append(proc)
        return proc

    manager, calls, fake_clock = make_manager(factory, probe=ready_after(1))
    profile = TelaServeProfile(preset="p.txt", models_dir="M", port=8765)
    status = await manager.start(profile)
    assert status["state"] == "ready" and status["ready"] is True
    assert status["pid"] == 1001 and status["port"] == 8765
    assert status["base_url"] == "http://127.0.0.1:8765"
    assert status["action"] == "started"
    assert status["profile"]["preset"] == "p.txt"
    assert calls[0][0][:2] == ["tela", "serve"]
    assert calls[0][1]["BASE"] == "1" and calls[0][1]["NO_COLOR"] == "1"
    kind_lines = await await_wait_logs(manager, "loading weights")
    assert "[serve] launch: tela serve --models M --preset p.txt --listen 127.0.0.1:8765" in kind_lines

    reused = await manager.ensure_running(profile)
    assert reused["action"] == "reused" and reused["pid"] == 1001 and len(calls) == 1

    # Changing only the preferred port is not a profile change (fallback-safe).
    reused_port = await manager.ensure_running(profile.with_port(9000))
    assert reused_port["action"] == "reused" and reused_port["port"] == 8765 and len(calls) == 1

    changed = TelaServeProfile(preset="p.txt", models_dir="M", spark=True, port=8765)
    restarted = await manager.ensure_running(changed)
    assert restarted["action"] == "restarted"
    assert restarted["pid"] == 1002 and len(calls) == 2
    assert restarted["restarts"] == 1
    assert procs[0].terminated is True
    assert procs[1].terminated is False
    assert fake_clock.t >= 0

    stopped = await manager.stop("test")
    assert stopped["state"] == "stopped" and stopped["ready"] is False
    assert stopped["pid"] is None
    assert manager.status()["last_stop"]["reason"] == "test"
    assert procs[1].terminated is True
    logs = manager.logs(10)
    assert logs["count"] >= 2 and logs["state"] == "stopped"
    noop = await manager.stop("again")
    assert noop["action"] == "noop"


def _write_fake_checkpoint(path: Path, block_count: int) -> Path:
    header: dict[str, dict[str, object]] = {
        "adaln_t_table": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}
    }
    for index in range(block_count):
        header[f"blocks.{index}.attn.qkv_proj.weight_scale"] = {
            "dtype": "F16",
            "shape": [1],
            "data_offsets": [0, 2],
        }
    raw = json.dumps(header).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<Q", len(raw)))
        handle.write(raw)
        handle.write(b"\x00\x00")
    return path


async def test_manager_preflight_fails_fast_for_trim_checkpoint(tmp_path):
    models = tmp_path / "models" / "h3"
    checkpoint = _write_fake_checkpoint(
        models
        / "diffusion_models"
        / "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
        42,
    )
    preset = tmp_path / "fasth3-trim.txt"
    preset.write_text(
        f"checkpoint={checkpoint.name}\nlora=3dsrx_3d_animation_style_h3.safetensors:1\nspark=on\n",
        encoding="utf-8",
    )
    manager, calls, _clock = make_manager(lambda i: FakeProc(pid=2500 + i))
    profile = TelaServeProfile(
        preset=str(preset),
        models_dir=str(models),
        ready_timeout=5,
    )
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(profile)
    err = excinfo.value
    assert err.code == "trim_checkpoint_unsupported"
    assert err.status == 422 and err.retryable is False
    assert "trim checkpoint" in err.message and "blocks.42" in err.message
    assert "50-block" in err.message
    assert err.detail["explanation"]["code"] == "trim_checkpoint_unsupported"
    assert err.detail["explanation"]["category"] == "model"
    assert "blocks.42" in err.detail["explanation"]["detail"]
    assert any(
        "minimax_h3_fl2va_pruned_int8_convrot.safetensors" in hint
        for hint in err.detail["hints"]
    )
    assert err.detail["preflight"]["block_count"] == 42
    assert err.detail["preflight"]["missing_block"] == 42
    assert err.detail["logs_tail"] == []
    assert calls == []  # serve is never spawned
    status = manager.status()
    assert status["state"] == "failed" and status["ready"] is False
    assert status["last_error"]["code"] == "trim_checkpoint_unsupported"
    assert "blocks.42" in status["last_error"]["message"]
    assert any("preflight failed" in line for line in manager.logs(10)["lines"])


async def test_manager_preflight_accepts_50_block_checkpoint(tmp_path):
    models = tmp_path / "models" / "h3"
    checkpoint = _write_fake_checkpoint(
        models
        / "diffusion_models"
        / "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        50,
    )
    preset = tmp_path / "fl2va.txt"
    preset.write_text(f"checkpoint={checkpoint.name}\nspark=on\n", encoding="utf-8")
    manager, calls, _clock = make_manager(lambda i: FakeProc(pid=2600 + i))
    status = await manager.start(
        TelaServeProfile(preset=str(preset), models_dir=str(models))
    )
    assert status["state"] == "ready"
    assert len(calls) == 1


async def test_manager_preflight_escape_switch_and_exception_fail_open(
    tmp_path, monkeypatch
):
    models = tmp_path / "models" / "h3"
    checkpoint = _write_fake_checkpoint(
        models
        / "diffusion_models"
        / "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
        42,
    )
    preset = tmp_path / "fasth3-trim.txt"
    preset.write_text(f"checkpoint={checkpoint.name}\n", encoding="utf-8")
    profile = TelaServeProfile(preset=str(preset), models_dir=str(models))

    monkeypatch.setenv("TELA_SERVE_PREFLIGHT", "0")
    manager, calls, _clock = make_manager(lambda i: FakeProc(pid=2700 + i))
    status = await manager.start(profile)
    assert status["state"] == "ready" and len(calls) == 1
    assert any(
        "preflight disabled via TELA_SERVE_PREFLIGHT" in line
        for line in manager.logs(10)["lines"]
    )
    await manager.stop("test")

    # Profile env also honours the escape switch.
    monkeypatch.delenv("TELA_SERVE_PREFLIGHT", raising=False)
    env_profile = TelaServeProfile(
        preset=str(preset),
        models_dir=str(models),
        env=(("TELA_SERVE_PREFLIGHT", "off"),),
    )
    manager2, calls2, _clock2 = make_manager(lambda i: FakeProc(pid=2720 + i))
    status2 = await manager2.start(env_profile)
    assert status2["state"] == "ready" and len(calls2) == 1

    # A preflight implementation that raises must not block the spawn.
    def exploding_preflight(_profile):
        raise RuntimeError("preflight probe failed")

    manager3, calls3, _clock3 = make_manager(
        lambda i: FakeProc(pid=2740 + i), preflight=exploding_preflight
    )
    status3 = await manager3.start(
        TelaServeProfile(preset="p-does-not-exist.txt")
    )
    assert status3["state"] == "ready" and len(calls3) == 1


async def test_manager_serve_preflight_fails_open_for_uninspectable_inputs(tmp_path):
    models = tmp_path / "models" / "h3"
    corrupt = models / "diffusion_models" / "fastvideo_fasth3_trim.gguf"
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"GGUF\x03\x00\x00\x00not-json")
    corrupt_preset = tmp_path / "corrupt-preset.txt"
    corrupt_preset.write_text(f"checkpoint={corrupt.name}\n", encoding="utf-8")

    unknown = _write_fake_checkpoint(
        models / "diffusion_models" / "unknown.safetensors", 0
    )
    # Replace with a non-H3 family header (no adaln_t_table, no main blocks).
    header = {"foo.weight": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}
    raw = json.dumps(header).encode("utf-8")
    with open(unknown, "wb") as handle:
        handle.write(struct.pack("<Q", len(raw)))
        handle.write(raw)
        handle.write(b"\x00\x00")
    unknown_preset = tmp_path / "unknown-preset.txt"
    unknown_preset.write_text(f"checkpoint={unknown.name}\n", encoding="utf-8")

    invalid_preset = tmp_path / "invalid-preset.txt"
    invalid_preset.write_text(
        "checkpoint=unknown.safetensors\nnot-a-key-value-pair\n", encoding="utf-8"
    )

    for index, preset_path in enumerate(
        (corrupt_preset, unknown_preset, invalid_preset)
    ):
        manager, calls, _clock = make_manager(
            lambda i, base=2800 + index * 10: FakeProc(pid=base + i)
        )
        status = await manager.start(
            TelaServeProfile(preset=str(preset_path), models_dir=str(models))
        )
        assert status["state"] == "ready"
        assert len(calls) == 1
        await manager.stop("test")


def await_wait_logs(manager: TelaServeManager, needle: str) -> list[str]:
    # The log reader runs as a task; the fake stream returns immediately, so
    # one event-loop tick is usually enough, but yield a few times defensively.
    async def _drain() -> list[str]:
        for _ in range(20):
            lines = manager.logs(50)["lines"]
            if any(needle in line for line in lines):
                return lines
            await asyncio.sleep(0.01)
        return manager.logs(50)["lines"]

    return _drain()


async def test_manager_start_timeout_attaches_log_explanation():
    def factory(i: int) -> FakeProc:
        return FakeProc(pid=2000 + i, chunks=[b"\x1b[31mCUDA out of memory. 1.00 / 24.00 GiB free\x1b[0m\n"])

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "loading", "still loading")

    manager, calls, _clock = make_manager(factory, probe=never_ready)
    profile = TelaServeProfile(preset="p.txt", ready_timeout=2)
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(profile)
    err = excinfo.value
    assert err.code == "ready_timeout" and err.status == 503
    assert err.detail["polls"] >= 2
    assert err.detail["logs_tail"]
    assert err.detail["explanation"]["code"] == "vram_oom"
    status = manager.status()
    assert status["state"] == "failed" and status["ready"] is False
    assert status["last_error"]["code"] == "ready_timeout"
    assert status["pid"] is None
    assert len(calls) == 1


async def test_manager_process_exit_before_ready_reports_log_diagnosis():
    def factory(i: int) -> FakeProc:
        return FakeProc(
            pid=3000 + i,
            chunks=[b"RuntimeError: checkpoint minimax-h3.pt not found\n"],
            exit_code=1,
        )

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "starting", "never polled")

    manager, _calls, _ = make_manager(factory, probe=never_ready)
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(TelaServeProfile(preset="p.txt"))
    err = excinfo.value
    assert err.code == "process_exited"
    assert err.detail["returncode"] == 1
    assert err.detail["explanation"]["code"] == "checkpoint_not_found"
    status = manager.status()
    assert status["state"] == "failed"
    assert status["last_error"]["code"] == "process_exited"


async def test_manager_spawn_errors_are_structured():
    async def missing_spawn(argv, env, cwd):
        raise FileNotFoundError("tela.exe")

    manager = TelaServeManager(
        executable=r"D:\missing\tela.exe",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=missing_spawn,
        health_probe=ready_after(0),
        is_port_free=lambda host, port: True,
    )
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start()
    err = excinfo.value
    assert err.code == "executable_not_found" and err.status == 503
    assert err.detail["executable"] == r"D:\missing\tela.exe"
    assert err.detail["hints"]
    assert manager.status()["state"] == "failed"

    async def denied_spawn(argv, env, cwd):
        raise PermissionError("denied")

    manager2 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=denied_spawn,
        health_probe=ready_after(0),
        is_port_free=lambda host, port: True,
    )
    with pytest.raises(TelaServeError) as denied:
        await manager2.start()
    assert denied.value.code == "spawn_failed"


async def test_manager_port_fallback_and_profile_mismatch():
    def factory(i: int) -> FakeProc:
        return FakeProc(pid=4000 + i)

    manager, calls, _ = make_manager(
        factory, probe=ready_after(0), port_free=lambda host, port: port == 8766
    )
    status = await manager.start(TelaServeProfile(preset="p.txt", port=8765))
    assert status["port"] == 8766
    assert status["base_url"] == "http://127.0.0.1:8766"
    assert calls[0][0][calls[0][0].index("--listen") + 1] == "127.0.0.1:8766"
    assert status["profile"]["port"] == 8766
    await manager.stop("test")


async def test_manager_ensure_running_after_crash_restarts():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=5000 + i)
        procs.append(proc)
        return proc

    manager, calls, _ = make_manager(factory, probe=ready_after(0))
    profile = TelaServeProfile(preset="p.txt")
    await manager.start(profile)
    procs[0].returncode = 9  # simulate a crash
    assert manager.ready is False
    assert manager.status()["state"] == "failed"
    restarted = await manager.ensure_running(profile)
    assert restarted["action"] == "restarted"
    assert restarted["restarts"] == 1
    assert len(calls) == 2
    await manager.stop("test")


# ---------------------------------------------------------------------------
# cancel via engine API + forced restart fallback
# ---------------------------------------------------------------------------
class FakeCancelAdapter:
    def __init__(self, result):
        self.result = result
        self.calls: list[str] = []

    def cancel_video(self, job_id: str):
        self.calls.append(job_id)
        return self.result


class FakeCancelResult:
    def __init__(self, *, ok: bool, deleted: bool = False, status: str | None = None, error: str | None = None):
        self.ok = ok
        self.deleted = deleted
        self.status = status
        self.error = error


async def test_cancel_render_uses_delete_and_only_restarts_on_force():
    def factory(i: int) -> FakeProc:
        return FakeProc(pid=6000 + i)

    manager, calls, _ = make_manager(factory, probe=ready_after(0))
    profile = TelaServeProfile(preset="p.txt")
    await manager.start(profile)

    ok_adapter = FakeCancelAdapter(FakeCancelResult(ok=True, deleted=True, status="in_progress"))
    result = await manager.cancel_render("v1", ok_adapter)
    assert result["cancelled"] is True and result["method"] == "delete"
    assert result["deleted"] is True and result["restarted"] is False
    assert ok_adapter.calls == ["v1"]
    assert len(calls) == 1  # no restart / no kill

    conflict = FakeCancelAdapter(
        FakeCancelResult(
            ok=False,
            status="in_progress",
            error="tela error (409): cannot delete a video job while in_progress",
        )
    )
    soft = await manager.cancel_render("v2", conflict)
    assert soft["cancelled"] is False and soft["method"] == "none"
    assert soft["explanation"]["code"] == "cancel_conflict_409"
    assert conflict.calls == ["v2"] and len(calls) == 1
    assert manager.status()["pid"] == 6001

    hard = await manager.cancel_render("v2", conflict, force_restart=True)
    assert hard["cancelled"] is True and hard["method"] == "process_restart"
    assert hard["restarted"] is True and hard["restart_error"] is None
    assert len(calls) == 2
    assert manager.status()["pid"] == 6002
    assert manager.status()["restarts"] == 1

    gone = FakeCancelAdapter(FakeCancelResult(ok=False, status="not_found", error="404"))
    result_gone = await manager.cancel_render("v3", gone)
    assert result_gone["cancelled"] is True and result_gone["method"] == "not_found"

    with pytest.raises(TelaServeError) as blank:
        await manager.cancel_render("   ", ok_adapter)
    assert blank.value.code == "invalid_request"
    with pytest.raises(TelaServeError) as no_fn:
        await manager.cancel_render("v4", object())
    assert no_fn.value.code == "invalid_request"

    await manager.stop("test")
    offline = await manager.cancel_render("v5", conflict, force_restart=True)
    assert offline["cancelled"] is False and offline["restarted"] is False
    assert offline["note"]


async def test_cancel_render_force_restart_handles_restart_failure():
    def factory(i: int) -> FakeProc:
        return FakeProc(pid=7000 + i)

    manager, calls, _ = make_manager(factory, probe=ready_after(0))
    await manager.start(TelaServeProfile(preset="p.txt"))
    # Make the health probe fail for the restart while it succeeded the first time.
    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "loading", "not ready")

    manager._health_probe = never_ready
    conflict = FakeCancelAdapter(FakeCancelResult(ok=False, status="in_progress", error="409 conflict"))
    result = await manager.cancel_render("v1", conflict, force_restart=True)
    assert result["cancelled"] is True and result["restarted"] is False
    assert result["restart_error"]["code"] == "ready_timeout"
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Windows helpers / real subprocess smoke
# ---------------------------------------------------------------------------
def test_windows_helpers_and_taskkill_argv():
    class FakeInner:
        _handle = 4242

    class FakeTransport:
        _proc = FakeInner()

    class FakeProc:
        _transport = FakeTransport()

    class FakeJob:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.assigned: list[int] = []
            self.resumed: list[int] = []
            self.closed = False

        def assign(self, handle: int) -> None:
            if self.fail:
                raise OSError("assign failed")
            self.assigned.append(handle)

        def resume(self, handle: int) -> None:
            self.resumed.append(handle)

        def close(self) -> None:
            self.closed = True

    proc = FakeProc()
    assert windows_process_handle(proc) == 4242
    assert windows_process_handle(object()) is None
    job = FakeJob()
    assert bind_windows_job(proc, job) is True
    assert job.assigned == [4242] and job.resumed == [4242]
    assert bind_windows_job(proc, FakeJob(fail=True)) is False
    assert bind_windows_job(object(), FakeJob()) is False
    assert windows_taskkill_argv(123) == ["taskkill", "/F", "/T", "/PID", "123"]


async def test_default_kill_tree_windows_invokes_taskkill(monkeypatch):
    recorded: list[tuple] = []

    class DoneProc:
        async def wait(self):
            return 0

    async def fake_create(*args, **kwargs):
        recorded.append((args, kwargs))
        return DoneProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)
    await default_kill_tree(77, platform="win32")
    assert recorded[0][0] == ("taskkill", "/F", "/T", "/PID", "77")


async def test_manager_real_subprocess_log_capture_and_stop():
    script = (
        "import os, sys, time\n"
        "print('first line', flush=True)\n"
        "print('\\x1b[31mCUDA out of memory\\x1b[0m', flush=True)\n"
        "print('env:' + os.environ.get('NO_COLOR', ''), flush=True)\n"
        "print('progress 50\\rprogress 100', flush=True)\n"
        "time.sleep(30)\n"
    )

    async def real_spawn(argv, env, cwd):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            env=dict(env),
        )
        return proc, None

    async def probe(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=real_spawn,
        health_probe=probe,
        is_port_free=lambda host, port: True,
        wait_clock=lambda: 0.0,
        wait_sleep=lambda seconds: asyncio.sleep(0),
    )
    status = await manager.start()
    assert status["ready"] is True and status["pid"]
    lines: list[str] = []
    for _ in range(100):
        lines = manager.logs(50)["lines"]
        if any("progress 100" in line for line in lines):
            break
        await asyncio.sleep(0.02)
    assert "first line" in lines
    assert "CUDA out of memory" in lines
    assert "env:1" in lines
    assert "progress 50" in lines and "progress 100" in lines
    assert all("\x1b" not in line for line in lines)
    stopped = await manager.stop("test")
    assert stopped["state"] == "stopped" and stopped["pid"] is None
    assert manager.status()["last_stop"]["reason"] == "test"


# ---------------------------------------------------------------------------
# P1 regressions: lifecycle / process tree / redaction / misdiagnosis
# ---------------------------------------------------------------------------
def pending_serve_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and not task.done()
        and task.get_name().startswith("tela-serve-")
    ]


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def test_stop_during_start_returns_promptly_and_kills_process():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9000 + i)
        procs.append(proc)
        return proc

    gate = asyncio.Event()

    async def blocked_probe(base_url: str) -> HealthProbe:
        await gate.wait()
        return HealthProbe(True, "ready")

    manager, _calls, _clock = make_manager(factory, probe=blocked_probe)
    manager._terminate_grace = 0.05
    manager._poll_initial = 0.02
    manager._poll_cap = 0.05
    start_task = asyncio.create_task(
        manager.start(TelaServeProfile(preset="p.txt", ready_timeout=30))
    )
    await _wait_until(lambda: bool(procs))
    started_at = time.monotonic()
    stopped = await asyncio.wait_for(manager.stop("stop"), timeout=2.0)
    elapsed = time.monotonic() - started_at
    assert elapsed < 1.0, f"stop waited for the in-flight start ({elapsed:.2f}s)"
    assert stopped["state"] == "stopped" and stopped["ready"] is False
    assert procs[0].terminated is True and procs[0].returncode is not None
    with pytest.raises(TelaServeError) as excinfo:
        await asyncio.wait_for(start_task, timeout=1.0)
    assert excinfo.value.code == "start_cancelled"
    assert manager.status()["state"] == "stopped"
    assert pending_serve_tasks() == []


async def test_cancelled_start_task_cleans_process_state_and_tasks():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9100 + i)
        procs.append(proc)
        return proc

    gate = asyncio.Event()

    async def blocked_probe(base_url: str) -> HealthProbe:
        await gate.wait()
        return HealthProbe(True, "ready")

    manager, _calls, _clock = make_manager(factory, probe=blocked_probe)
    manager._terminate_grace = 0.05
    manager._poll_initial = 0.02
    manager._poll_cap = 0.05
    start_task = asyncio.create_task(
        manager.start(TelaServeProfile(preset="p.txt", ready_timeout=30))
    )
    await _wait_until(lambda: bool(procs))
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start_task, timeout=2.0)
    assert procs[0].terminated is True
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["last_stop"]["reason"] == "task_cancelled"
    assert manager._proc is None and manager._log_task is None
    assert manager._start_abort is None
    assert pending_serve_tasks() == []


async def test_concurrent_ensure_running_is_serialized_by_lock():
    gate = asyncio.Event()
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9200 + i)
        procs.append(proc)
        return proc

    async def gated_probe(base_url: str) -> HealthProbe:
        if not gate.is_set():
            await gate.wait()
        return HealthProbe(True, "ready")

    manager, calls, _clock = make_manager(factory, probe=gated_probe)
    profile = TelaServeProfile(preset="p.txt")
    first = asyncio.create_task(manager.ensure_running(profile))
    await _wait_until(lambda: len(calls) == 1)
    second = asyncio.create_task(manager.ensure_running(profile))
    await asyncio.sleep(0.05)
    # Without the manager lock the second call would spawn another process
    # while the first one is still waiting for /health.
    assert len(calls) == 1
    gate.set()
    first_status, second_status = await asyncio.gather(first, second)
    assert len(calls) == 1 and len(procs) == 1
    assert first_status["pid"] == second_status["pid"] == 9201
    assert sorted([first_status["action"], second_status["action"]]) == ["reused", "started"]
    await manager.stop("test")


async def test_job_object_is_terminated_and_closed_on_stop_and_exit():
    proc_stop = FakeProc(pid=9301)
    job_stop = FakeJob(procs=[proc_stop])
    procs = [proc_stop]

    async def spawn_stop(argv, env, cwd):
        return procs.pop(0), job_stop

    async def probe_ready(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=spawn_stop,
        health_probe=probe_ready,
        is_port_free=lambda host, port: True,
        platform="win32",
        job_factory=lambda: FakeJob(),
    )
    await manager.start()
    await manager.stop("test")
    assert proc_stop.returncode is not None
    assert job_stop.terminated >= 1 and job_stop.closed == 1

    job_exit = FakeJob()
    proc_exit = FakeProc(pid=9302, chunks=[b"fatal: boom\n"], exit_code=1)

    async def spawn_exit(argv, env, cwd):
        return proc_exit, job_exit

    manager2 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=spawn_exit,
        health_probe=never_ready_probe,
        is_port_free=lambda host, port: True,
        platform="win32",
    )
    with pytest.raises(TelaServeError) as excinfo:
        await manager2.start()
    assert excinfo.value.code == "process_exited"
    assert job_exit.terminated >= 1 and job_exit.closed == 1


async def never_ready_probe(base_url: str) -> HealthProbe:
    return HealthProbe(False, "starting", "never polled")


async def test_windows_fallback_kills_tree_and_crashed_stop_skips_old_pid():
    kill_calls: list[int] = []

    async def record_kill(pid: int) -> None:
        kill_calls.append(pid)

    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9400 + i)
        procs.append(proc)
        return proc

    manager, _calls, _clock = make_manager(
        factory, probe=ready_after(0), platform="win32", kill_tree=record_kill
    )
    await manager.start(TelaServeProfile(preset="p.txt"))
    await manager.stop("test")
    # Windows without a Job Object must run taskkill /F /T while the parent
    # PID is still alive, even though terminate() makes the parent exit.
    assert kill_calls == [9401]
    assert procs[0].terminated is True

    # Crashed process + stop: never signal the old PID, but clean job handles.
    job = FakeJob()
    proc_crashed = FakeProc(pid=9410)

    async def spawn_with_job(argv, env, cwd):
        return proc_crashed, job

    kill_calls.clear()
    manager2 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=spawn_with_job,
        health_probe=ready_after(0),
        is_port_free=lambda host, port: True,
        platform="win32",
        kill_tree=record_kill,
    )
    await manager2.start()
    proc_crashed.returncode = 27  # simulate crash
    proc_crashed._done.set()
    await manager2.stop("crashed")
    assert kill_calls == []
    assert job.terminated >= 1 and job.closed == 1
    assert manager2.status()["state"] == "stopped"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process group test")
async def test_posix_stop_kills_grandchild_process_group(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "print('child:' + str(child.pid), flush=True)\n"
        "time.sleep(30)\n"
    )

    async def real_spawn(argv, env, cwd):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            env=dict(env),
        )
        return proc, None

    async def probe_ready(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=real_spawn,
        health_probe=probe_ready,
        is_port_free=lambda host, port: True,
        terminate_grace=1.0,
    )
    status = await manager.start()
    assert status["ready"] is True
    await _wait_until(pid_file.exists, timeout=3.0)
    grandchild_pid = int(pid_file.read_text().strip())
    try:
        await manager.stop("test")
        deadline = time.monotonic() + 3.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            await asyncio.sleep(0.05)
        assert alive is False, "grandchild survived stop (process group was not killed)"
    finally:
        try:
            os.kill(grandchild_pid, 9)
        except OSError:
            pass


async def test_restart_after_crash_cleans_old_job_handle_and_log_task():
    old_job = FakeJob()
    old_proc = FakeProc(pid=9440, chunks=[b"old output\\n"])
    new_proc = FakeProc(pid=9441)
    queue = [(old_proc, old_job), (new_proc, None)]

    async def spawn(argv, env, cwd):
        return queue.pop(0)

    async def probe_ready(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=spawn,
        health_probe=probe_ready,
        is_port_free=lambda host, port: True,
        platform="win32",
        kill_tree=noop_kill_tree,
    )
    profile = TelaServeProfile(preset="p.txt")
    await manager.start(profile)
    old_log_task = manager._log_task
    assert old_log_task is not None
    old_proc.returncode = 13  # crash after ready
    old_proc._done.set()
    assert manager.ready is False
    restarted = await manager.ensure_running(profile)
    assert restarted["action"] == "restarted" and restarted["pid"] == 9441
    assert old_job.terminated >= 1 and old_job.closed == 1
    assert manager._log_task is not None and manager._log_task is not old_log_task
    await manager.stop("test")
    assert pending_serve_tasks() == []


async def test_start_timeout_kills_stubborn_process_and_cleans_tasks():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9500 + i, stubborn=True, chunks=[b"loading weights\n"])
        procs.append(proc)
        return proc

    kill_calls: list[int] = []

    async def record_kill(pid: int) -> None:
        kill_calls.append(pid)

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "loading", "still loading")

    manager, _calls, _clock = make_manager(
        factory,
        probe=never_ready,
        platform="linux",
        kill_tree=record_kill,
        terminate_grace=0.05,
    )
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(TelaServeProfile(preset="p.txt", ready_timeout=2))
    err = excinfo.value
    assert err.code == "ready_timeout"
    proc = procs[0]
    assert proc.terminated is True
    assert proc.killed is True and proc.returncode is not None
    assert kill_calls == [9501]
    assert manager.status()["state"] == "failed"
    assert manager._proc is None and manager._log_task is None
    assert pending_serve_tasks() == []


async def test_generic_exception_during_start_cleans_up_and_reports():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9600 + i)
        procs.append(proc)
        return proc

    async def exploding_probe(base_url: str) -> HealthProbe:
        raise RuntimeError("probe exploded")

    manager, _calls, _clock = make_manager(factory, probe=exploding_probe)
    manager._terminate_grace = 0.05
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(TelaServeProfile(preset="p.txt"))
    assert excinfo.value.code == "start_failed"
    assert procs[0].terminated is True
    assert manager.status()["state"] == "failed"
    assert manager._proc is None and manager._start_abort is None
    assert pending_serve_tasks() == []

    async def bad_spawn(argv, env, cwd):
        raise ValueError("embedded null byte")

    manager2 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=bad_spawn,
        health_probe=ready_after(0),
        is_port_free=lambda host, port: True,
    )
    with pytest.raises(TelaServeError) as bad:
        await manager2.start()
    assert bad.value.code == "start_failed"
    assert manager2.status()["state"] == "failed"
    assert manager2._start_abort is None
    assert pending_serve_tasks() == []


async def test_base_url_callback_publishes_fallback_and_clears_on_stop():
    published: list[str | None] = []

    def factory(i: int) -> FakeProc:
        return FakeProc(pid=9700 + i)

    manager, _calls, _clock = make_manager(
        factory,
        probe=ready_after(0),
        port_free=lambda host, port: port == 8766,
        on_base_url_change=published.append,
    )
    status = await manager.start(TelaServeProfile(preset="p.txt", port=8765))
    assert status["base_url"] == "http://127.0.0.1:8766"
    assert published == ["http://127.0.0.1:8766"]
    await manager.stop("test")
    assert published == ["http://127.0.0.1:8766", None]


async def test_start_failure_does_not_misdiagnose_launch_or_loading_noise():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(
            pid=9800 + i,
            chunks=[b"loading weights\n", b"Fatal: wobbleflux exploded\n"],
            exit_code=1,
        )
        procs.append(proc)
        return proc

    manager, _calls, _clock = make_manager(factory, probe=never_ready_probe)
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(
            TelaServeProfile(preset="D:/models/int4-rtx50/preset.txt")
        )
    err = excinfo.value
    explanation = err.detail["explanation"]
    assert explanation["code"] == "unknown"
    assert "[serve]" not in explanation["original"]
    assert "int4-rtx50" not in explanation["original"]
    assert err.detail["hints"] and any("日志" in hint for hint in err.detail["hints"])

    def factory2(i: int) -> FakeProc:
        return FakeProc(pid=9810 + i, chunks=[b"failed to load config\n"], exit_code=1)

    manager2, _calls2, _clock2 = make_manager(factory2, probe=never_ready_probe)
    with pytest.raises(TelaServeError) as excinfo2:
        await manager2.start(TelaServeProfile(preset="D:/models/int4-rtx50.txt"))
    code = excinfo2.value.detail["explanation"]["code"]
    assert code not in ("engine_loading", "preset_not_found", "quant_requires_blackwell")


async def test_manager_redacts_logs_tails_and_summary():
    secret = "sk-verysecret-123456"
    env_secret = "hf_auth_secret_value"
    profile = TelaServeProfile(
        preset="p.txt",
        extra_args=("--api-key", secret, "--api-key-file", "/secret/path/key.txt"),
        env=(("HF_AUTH", env_secret), ("HF_HOME", "/models")),
    )
    summary = profile.summary()
    assert summary["extra_args"] == ["--api-key", "***", "--api-key-file", "***"]
    assert summary["env_keys"] == ["HF_AUTH", "HF_HOME"]
    assert "env" not in summary
    assert secret not in str(summary) and env_secret not in str(summary)
    secrets = profile_secrets(profile)
    assert secret in secrets and env_secret in secrets and "/secret/path/key.txt" in secrets
    redacted = redact_text(
        f"key {secret} token {env_secret} Authorization: Bearer abcdef123456 sk-othersecret",
        secrets,
    )
    assert secret not in redacted and env_secret not in redacted
    assert "abcdef123456" not in redacted and "sk-othersecret" not in redacted

    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(
            pid=9900 + i,
            chunks=[
                f"using key {secret}\n".encode(),
                f"auth {env_secret}\n".encode(),
                b"Authorization: Bearer abcdef123456\n",
            ],
        )
        procs.append(proc)
        return proc

    manager, _calls, _clock = make_manager(factory, probe=ready_after(0))
    status = await manager.start(profile)
    assert secret not in str(status) and env_secret not in str(status)
    await _wait_until(lambda: any("using key" in line for line in manager.logs(50)["lines"]))
    lines = manager.logs(50)["lines"]
    text = "\n".join(lines)
    assert secret not in text and env_secret not in text
    assert "Bearer abcdef123456" not in text and "sk-othersecret" not in text
    assert any("using key ***" in line for line in lines)
    await manager.stop("test")

    # Failure tails / explanations must be redacted too.
    def failing_factory(i: int) -> FakeProc:
        return FakeProc(
            pid=9910 + i,
            chunks=[f"fatal with {env_secret} and {secret}\n".encode()],
            exit_code=1,
        )

    manager2, _calls2, _clock2 = make_manager(failing_factory, probe=never_ready_probe)
    with pytest.raises(TelaServeError) as excinfo:
        await manager2.start(profile)
    err = excinfo.value
    dump = str(err.to_dict()) + str(manager2.status())
    assert secret not in dump and env_secret not in dump
    assert any("***" in line for line in err.detail["logs_tail"])


async def test_default_spawn_uses_windows_job_object_and_fallback(monkeypatch):
    from app.core.jobobject import CREATE_NEW_PROCESS_GROUP, CREATE_SUSPENDED

    created: list[tuple] = []

    def make_proc(pid: int, handle: int) -> FakeProc:
        proc = FakeProc(pid=pid)
        proc._transport = SimpleNamespace(_proc=SimpleNamespace(_handle=handle))
        return proc

    proc1 = make_proc(101, 77)
    async def exec_job(*args, **kwargs):
        created.append((args, kwargs))
        return proc1

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_job)
    job = FakeJob()
    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(),
        platform="win32",
        job_factory=lambda: job,
    )
    proc, out_job = await manager._default_spawn(["tela", "serve"], {"NO_COLOR": "1"}, None)
    assert proc is proc1 and out_job is job
    assert created[0][1]["creationflags"] & CREATE_SUSPENDED
    assert not (created[0][1]["creationflags"] & CREATE_NEW_PROCESS_GROUP)
    assert job.assign_calls == [77] and job.resume_calls == [77]
    assert created[0][1]["env"] == {"NO_COLOR": "1"}

    # Attach failure: kill the suspended child, close the job, spawn without it.
    created.clear()
    good_job = FakeJob(fail_assign=True)
    first = make_proc(102, 88)
    second = make_proc(103, 89)
    queue = [first, second]

    async def exec_attach_fail(*args, **kwargs):
        created.append((args, kwargs))
        return queue.pop(0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_attach_fail)
    manager2 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(),
        platform="win32",
        job_factory=lambda: good_job,
    )
    proc_fallback, job_fallback = await manager2._default_spawn(["tela", "serve"], {}, None)
    assert proc_fallback is second and job_fallback is None
    assert first.killed is True
    assert good_job.closed >= 1
    assert len(created) == 2
    assert created[0][1]["creationflags"] & CREATE_SUSPENDED
    assert created[1][1]["creationflags"] & CREATE_NEW_PROCESS_GROUP
    assert not (created[1][1]["creationflags"] & CREATE_SUSPENDED)

    # No Job Object available: plain CREATE_NEW_PROCESS_GROUP spawn.
    created.clear()
    third = make_proc(104, 90)

    async def exec_plain(*args, **kwargs):
        created.append((args, kwargs))
        return third

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_plain)
    manager3 = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(),
        platform="win32",
        job_factory=lambda: (_ for _ in ()).throw(OSError("no job objects")),
    )
    proc_plain, job_plain = await manager3._default_spawn(["tela", "serve"], {}, None)
    assert proc_plain is third and job_plain is None
    assert created[0][1]["creationflags"] & CREATE_NEW_PROCESS_GROUP
    assert not (created[0][1]["creationflags"] & CREATE_SUSPENDED)


def test_log_ring_caps_unterminated_partial_line():
    ring = LogRing(capacity=3, max_line_chars=10)
    ring.feed("x" * 5000)
    assert len(ring._partial) <= 10
    ring.feed("y" * 5000)
    assert len(ring._partial) <= 10
    ring.feed("\n")
    line = ring.lines()[0]
    assert len(line) <= 10 and line.endswith("...")


async def test_queued_start_is_cancelled_when_stop_arrives():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9520 + i)
        procs.append(proc)
        return proc

    gate = asyncio.Event()

    async def blocked_probe(base_url: str) -> HealthProbe:
        await gate.wait()
        return HealthProbe(True, "ready")

    manager, calls, _clock = make_manager(factory, probe=blocked_probe)
    manager._terminate_grace = 0.05
    profile = TelaServeProfile(preset="p.txt", ready_timeout=5)
    first = asyncio.create_task(manager.start(profile))
    await _wait_until(lambda: bool(procs))
    second = asyncio.create_task(manager.start(profile))
    await asyncio.sleep(0.05)
    started_at = time.monotonic()
    stopped = await asyncio.wait_for(manager.stop("stop"), timeout=2.0)
    assert time.monotonic() - started_at < 1.0
    assert stopped["state"] == "stopped"
    for task in (first, second):
        with pytest.raises(TelaServeError) as excinfo:
            await asyncio.wait_for(task, timeout=1.0)
        assert excinfo.value.code == "start_cancelled"
    assert len(procs) == 1 and len(calls) == 1
    assert procs[0].terminated is True
    assert pending_serve_tasks() == []


async def test_stop_during_profile_switch_aborts_new_start():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9530 + i, exit_delay=0.25 if i == 1 else 0.0)
        procs.append(proc)
        return proc

    manager, calls, _clock = make_manager(factory, probe=ready_after(0))
    manager._terminate_grace = 2.0
    await manager.start(TelaServeProfile(preset="a.txt", ready_timeout=5))
    switch_task = asyncio.create_task(
        manager.ensure_running(TelaServeProfile(preset="b.txt", ready_timeout=5))
    )
    await _wait_until(lambda: procs[0].terminated, timeout=1.0)
    started_at = time.monotonic()
    stopped = await asyncio.wait_for(manager.stop("stop"), timeout=2.0)
    elapsed = time.monotonic() - started_at
    assert elapsed < 1.5, f"stop waited for the new start ({elapsed:.2f}s)"
    assert stopped["state"] == "stopped"
    with pytest.raises(TelaServeError) as excinfo:
        await asyncio.wait_for(switch_task, timeout=1.0)
    assert excinfo.value.code == "start_cancelled"
    assert len(procs) == 1 and len(calls) == 1
    assert procs[0].returncode is not None
    assert manager.status()["pid"] is None
    assert pending_serve_tasks() == []


async def test_crashed_process_without_job_does_not_signal_old_pid():
    kill_calls: list[int] = []

    async def record_kill(pid: int) -> None:
        kill_calls.append(pid)

    proc = FakeProc(pid=9545)

    async def spawn(argv, env, cwd):
        return proc, None

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="p.txt"),
        spawn=spawn,
        health_probe=ready_after(0),
        is_port_free=lambda host, port: True,
        platform="win32",
        kill_tree=record_kill,
    )
    await manager.start()
    proc.returncode = 7
    proc._done.set()
    await manager.stop("crashed")
    assert kill_calls == []
    assert proc.terminated is False
    assert manager.status()["state"] == "stopped"


def test_keyboard_interrupt_is_reraised_after_cleanup():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9550 + i)
        procs.append(proc)
        return proc

    manager, _calls, _clock = make_manager(factory, probe=ready_after(0))
    manager._terminate_grace = 0.05

    def interrupt_after_spawn(proc):
        raise KeyboardInterrupt()

    manager._detect_pgid = interrupt_after_spawn  # type: ignore[method-assign]
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(KeyboardInterrupt):
            loop.run_until_complete(manager.start(TelaServeProfile(preset="p.txt")))
        assert procs[0].terminated is True
        assert manager.status()["state"] == "stopped"
        assert manager._start_abort is None
        assert manager._proc is None
    finally:
        loop.close()


async def test_start_failed_detail_error_is_redacted():
    secret = "sk-detail-secret-999"
    profile = TelaServeProfile(preset="p.txt", env=(("HF_AUTH", secret),))

    def factory(i: int) -> FakeProc:
        return FakeProc(pid=9560 + i)

    async def exploding_probe(base_url: str) -> HealthProbe:
        raise RuntimeError(f"boom with {secret}")

    manager, _calls, _clock = make_manager(factory, probe=exploding_probe)
    manager._terminate_grace = 0.05
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(profile)
    err = excinfo.value
    assert err.code == "start_failed"
    assert secret not in json.dumps(err.to_dict(), ensure_ascii=False)
    assert secret not in str(manager.status())


async def test_start_requested_during_stop_reaches_ready():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9570 + i, exit_delay=0.6 if i == 1 else 0.0)
        procs.append(proc)
        return proc

    gate = asyncio.Event()
    polls = {"n": 0}

    async def gated_probe(base_url: str) -> HealthProbe:
        polls["n"] += 1
        if polls["n"] > 1:
            # The new start requested during stop takes longer than the
            # 2s drain timeout (like a real ~52s model load).
            await gate.wait()
        return HealthProbe(True, "ready")

    manager, _calls, _clock = make_manager(factory, probe=gated_probe)
    manager._terminate_grace = 2.0
    profile = TelaServeProfile(preset="p.txt", ready_timeout=5)
    await manager.start(profile)
    stop_task = asyncio.create_task(manager.stop("stop"))
    await _wait_until(lambda: procs[0].terminated, timeout=1.0)
    snapshot = manager.request_start(profile)
    assert snapshot["state"] == "starting" and snapshot["pending_starts"] >= 1
    started_at = time.monotonic()
    stopped = await asyncio.wait_for(stop_task, timeout=2.0)
    elapsed = time.monotonic() - started_at
    assert elapsed < 1.5, f"stop waited for the new start ({elapsed:.2f}s)"
    assert stopped["action"] == "stopped"
    gate.set()
    deadline = time.monotonic() + 2.0
    final = manager.status()
    while time.monotonic() < deadline:
        final = manager.status()
        if final["pending_starts"] == 0 and final["state"] == "ready":
            break
        await asyncio.sleep(0.01)
    assert final["state"] == "ready" and final["ready"] is True
    assert final["last_action"] == "started" and final["pending_starts"] == 0
    assert len(procs) == 2
    assert procs[1].returncode is None and procs[1].terminated is False
    await manager.stop("cleanup")


async def test_stop_drains_inflight_background_start():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9580 + i)
        procs.append(proc)
        return proc

    gate = asyncio.Event()

    async def blocked_probe(base_url: str) -> HealthProbe:
        await gate.wait()
        return HealthProbe(True, "ready")

    manager, _calls, _clock = make_manager(factory, probe=blocked_probe)
    manager._terminate_grace = 0.05
    snapshot = manager.request_start(TelaServeProfile(preset="p.txt", ready_timeout=30))
    assert snapshot["state"] == "starting" and snapshot["pending_starts"] == 1
    await _wait_until(lambda: bool(procs))
    await _wait_until(lambda: manager.status()["state"] == "starting")
    started_at = time.monotonic()
    stopped = await asyncio.wait_for(manager.stop("stop"), timeout=2.0)
    assert time.monotonic() - started_at < 1.0
    assert stopped["state"] == "stopped" and stopped["pending_starts"] == 0
    assert procs[0].terminated is True
    bg = [t for t in asyncio.all_tasks() if t.get_name() == "tela-serve-bg-start" and not t.done()]
    assert bg == []
    assert pending_serve_tasks() == []


async def test_stop_drains_background_start_requested_just_before_stop():
    procs: list[FakeProc] = []

    def factory(i: int) -> FakeProc:
        proc = FakeProc(pid=9590 + i)
        procs.append(proc)
        return proc

    manager, _calls, _clock = make_manager(factory, probe=ready_after(0))
    snapshot = manager.request_start(TelaServeProfile(preset="p.txt"))
    assert snapshot["state"] == "starting" and snapshot["pending_starts"] == 1
    stopped = await manager.stop("stop")
    assert stopped["state"] == "stopped"
    assert stopped["pending_starts"] == 0
    bg = [t for t in asyncio.all_tasks() if t.get_name() == "tela-serve-bg-start" and not t.done()]
    assert bg == []
    assert pending_serve_tasks() == []
    for proc in procs:
        assert proc.returncode is not None
