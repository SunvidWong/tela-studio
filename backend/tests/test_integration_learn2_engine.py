"""第二階段學習落地整合測試：P0-3 路徑 alias、P1-1 幀數/分窗、P1-3 規則/降級、
P1-4 binary 能力探測與 serve/CLI 1113 診斷。

所有 Windows 行為以注入 ``PathOps(platform="win32")`` 模擬（在 macOS 上不呼叫
真正的 Win32 API）；真機 junction/ACP 驗證列入文件待辦。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.core.paths import PathOps
from app.engine.base import AudioMode, RenderResult, RenderSpec, Tri
from app.engine.tela import (
    TelaAdapter,
    TelaCliAdapter,
    TelaError,
    build_video_frame_plan,
    build_video_payload,
    prepare_video_submission,
    spec_from_video_payload,
)
from app.engine.tela_preflight import probe_binary_capabilities
from app.engine.tela_serve import (
    HealthProbe,
    TelaServeError,
    TelaServeManager,
    TelaServeProfile,
    build_serve_command,
    build_serve_env,
    prepare_serve_paths,
    redact_command,
)
from app.jobs.memory_store import InMemoryJobStore
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.scheduler import Scheduler, SchedulerConfig

HEALTH_READY = {"status": "ready", "ready": True, "ok": True, "version": "0.5.20", "abi_version": 5}
DOCTOR_OK = {
    "ok": True,
    "version": "0.5.20",
    "abi_version": 5,
    "models": {
        "dir": "D:/TelaStudio/models/h3",
        "checkpoints": ["Minimax-h3_ref2va_pruned_int8_convrot.safetensors"],
        "text_encoders": ["text_encoder.safetensors"],
        "vaes": ["video_vae.safetensors"],
        "loras": [],
        "missing_components": [],
    },
}


class FakeWinOps(PathOps):
    """Simulated Windows alias decisions on a POSIX host (symlink as junction)."""

    def __init__(self) -> None:
        super().__init__(platform="win32", os_name="nt")

    def create_junction(self, source, dest):
        os.symlink(os.fspath(source), os.fspath(dest), target_is_directory=True)

    def get_acp(self) -> int | None:
        return 936

    def get_oemcp(self) -> int | None:
        return 936

    def windows_build_number(self) -> int | None:
        return 19045


class BrokenJunctionOps(FakeWinOps):
    def create_junction(self, source, dest):
        raise OSError("mklink /J failed (simulated)")


def _win_workspace(tmp_path: Path) -> dict[str, Path]:
    work = tmp_path / "工作台"
    models = work / "models"
    cache = work / "cache"
    temp = work / "暫存"
    presets = work / "presets"
    loras = models / "loras"
    for directory in (models, cache, temp, presets, loras):
        directory.mkdir(parents=True, exist_ok=True)
    preset_file = presets / "m0-模型.txt"
    preset_file.write_text("checkpoint=模型.safetensors\n", encoding="utf-8")
    lora_file = loras / "模型_v2.safetensors"
    lora_file.write_bytes(b"LORA")
    text_encoder = models / "文字編碼器.safetensors"
    text_encoder.write_bytes(b"TE")
    exe = work / "tela.exe"
    exe.write_bytes(b"TELA")
    return {
        "work": work,
        "models": models,
        "cache": cache,
        "temp": temp,
        "preset": preset_file,
        "lora": lora_file,
        "text_encoder": text_encoder,
        "exe": exe,
    }


# --------------------------------------------------------------------------- P0-3 serve paths


def test_prepare_serve_paths_aliases_windows_paths_and_env(ascii_tmp):
    ws = _win_workspace(ascii_tmp)
    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    exe = ws["work"] / "tools" / "tela.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"TELA")
    secret = "sk-secret-do-not-log-123"
    profile = TelaServeProfile(
        preset=str(ws["preset"]),
        models_dir=str(ws["models"]),
        cache_dir=str(ws["cache"]),
        text_encoder=str(ws["text_encoder"]),
        loras=((str(ws["lora"]), 0.8, "fold"), ("3dsrx", 1.0, None)),
        env=(("TEMP", str(ws["temp"])), ("TMP", str(ws["temp"]))),
        extra_args=("--api-key", secret, "--models", str(ws["models"])),
    )
    base_env = {
        "PATH": "/usr/bin",
        "UNRELATED": "keep-me",
        "TELA_CACHE": str(ws["cache"]),
        "TMP": str(ws["temp"]),
        "TEMP": str(ws["temp"]),
    }
    plan = prepare_serve_paths(
        profile,
        str(exe),
        base_env=base_env,
        platform="win32",
        path_ops=ops,
        alias_root=alias_root,
    )
    assert plan.aliased is True and plan.warnings == ()
    # Windows never aliases the executable itself: tela 0.5.20 finds its
    # bundled assets/tokenizer relative to the real exe path.
    assert plan.executable == str(exe) and not plan.executable.isascii()
    assert Path(plan.executable).is_file()
    aliased = plan.profile
    assert aliased.models_dir and aliased.models_dir.isascii()
    assert Path(aliased.models_dir).is_dir()
    assert aliased.preset and aliased.preset.isascii()
    assert Path(aliased.preset).read_text(encoding="utf-8").startswith("checkpoint=")
    assert aliased.cache_dir and aliased.cache_dir.isascii()
    assert aliased.text_encoder and aliased.text_encoder.isascii()
    assert Path(aliased.text_encoder).read_bytes() == b"TE"
    lora_path, lora_weight, lora_mode = aliased.loras[0]
    assert lora_path.isascii() and lora_weight == 0.8 and lora_mode == "fold"
    assert Path(lora_path).read_bytes() == b"LORA"
    assert aliased.loras[1][0] == "3dsrx"
    # env path vars are aliased, unrelated values stay byte-for-byte, secrets untouched
    assert plan.env["PATH"] == "/usr/bin" and plan.env["UNRELATED"] == "keep-me"
    assert plan.env["TELA_CACHE"].isascii()
    assert plan.env["TMP"].isascii() and plan.env["TEMP"] == plan.env["TMP"]
    assert Path(plan.env["TMP"]).is_dir()
    # extra_args paths are aliased but the secret value is left intact (redacted on log)
    args = list(aliased.extra_args)
    assert secret in args
    assert args[args.index("--models") + 1].isascii()
    assert secret not in json.dumps(plan.to_dict())
    assert secret not in " ".join(redact_command(args))


def test_build_serve_command_and_env_posix_noop_and_windows_alias(ascii_tmp):
    ws = _win_workspace(ascii_tmp)
    exe = ws["work"] / "tela.exe"
    exe.write_bytes(b"TELA")
    profile = TelaServeProfile(
        preset=str(ws["preset"]),
        models_dir=str(ws["models"]),
        cache_dir=str(ws["cache"]),
        loras=((str(ws["lora"]), 1.0, None),),
    )
    # POSIX (default platform on this host) is a pure no-op.
    posix_argv = build_serve_command(profile, str(exe), platform="linux")
    assert posix_argv[0] == str(exe)
    assert posix_argv[posix_argv.index("--models") + 1] == str(ws["models"])
    assert posix_argv[posix_argv.index("--preset") + 1] == str(ws["preset"])
    posix_env = build_serve_env(
        profile,
        base_env={"TELA_CACHE": str(ws["cache"]), "TMP": str(ws["temp"])},
        platform="linux",
    )
    assert posix_env["TELA_CACHE"] == str(ws["cache"])
    assert posix_env["TMP"] == str(ws["temp"])

    ops = FakeWinOps()
    alias_root = ascii_tmp / "aliases"
    win_argv = build_serve_command(
        profile,
        str(exe),
        platform="win32",
        path_ops=ops,
        alias_root=alias_root,
    )
    assert win_argv[0] == str(exe)
    assert win_argv[win_argv.index("--models") + 1].isascii()
    assert win_argv[win_argv.index("--preset") + 1].isascii()
    lora_arg = win_argv[win_argv.index("--lora") + 1]
    assert lora_arg.split(":")[0].isascii()
    win_env = build_serve_env(
        profile,
        base_env={"TELA_CACHE": str(ws["cache"]), "TMP": str(ws["temp"]), "KEEP": "1"},
        platform="win32",
        path_ops=ops,
        alias_root=alias_root,
    )
    assert win_env["TELA_CACHE"].isascii() and win_env["TMP"].isascii()
    assert win_env["KEEP"] == "1"


def test_serve_and_cli_alias_spill_dir_and_tokenizer_flags(ascii_tmp):
    ws = _win_workspace(ascii_tmp)
    ops = FakeWinOps()
    tokenizer = ws["work"] / "assets" / "qwen2-tokenizer"
    spill = ws["work"] / "spill 目錄"
    tokenizer.mkdir(parents=True)
    spill.mkdir()
    (tokenizer / "vocab.json").write_text("{}", encoding="utf-8")
    profile = TelaServeProfile(
        models_dir=str(ws["models"]),
        extra_args=(
            "--spill-dir",
            str(spill),
            "--tokenizer",
            str(tokenizer),
        ),
    )
    plan = prepare_serve_paths(
        profile,
        str(ws["work"] / "tela.exe"),
        base_env={"PATH": ""},
        platform="win32",
        path_ops=ops,
        alias_root=ascii_tmp / "aliases",
    )
    assert plan.warnings == ()
    args = list(plan.profile.extra_args)
    spill_alias = args[args.index("--spill-dir") + 1]
    tokenizer_alias = args[args.index("--tokenizer") + 1]
    assert spill_alias.isascii() and Path(spill_alias).is_dir()
    assert tokenizer_alias.isascii() and Path(tokenizer_alias).is_dir()
    assert (Path(tokenizer_alias) / "vocab.json").exists()

    argv = build_serve_command(
        profile,
        str(ws["work"] / "tela.exe"),
        platform="win32",
        path_ops=ops,
        alias_root=ascii_tmp / "aliases",
    )
    assert argv[argv.index("--spill-dir") + 1].isascii()
    assert argv[argv.index("--tokenizer") + 1].isascii()

    cli = TelaCliAdapter(
        executable=str(ws["work"] / "tela.exe"),
        path_ops=ops,
        platform="win32",
        alias_root=ascii_tmp / "aliases",
    )
    spec = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        output_dir=str(ws["work"] / "輸出"),
        output_name="clip",
        extra={
            "cli_args": [
                "--spill-dir",
                str(spill),
                "--tokenizer",
                str(tokenizer),
            ]
        },
    )
    (ws["work"] / "輸出").mkdir()
    cmd = cli.build_command(spec)
    assert cmd[0] == str(ws["work"] / "tela.exe")
    assert cmd[cmd.index("--spill-dir") + 1].isascii()
    assert cmd[cmd.index("--tokenizer") + 1].isascii()

    inline_spec = replace(
        spec,
        extra={
            "cli_args": [
                f"--spill-dir={spill}",
                f"--tokenizer={tokenizer}",
            ]
        },
    )
    inline_cmd = cli.build_command(inline_spec)
    spill_inline = next(a for a in inline_cmd if a.startswith("--spill-dir="))
    tokenizer_inline = next(a for a in inline_cmd if a.startswith("--tokenizer="))
    assert spill_inline.isascii() and Path(spill_inline.split("=", 1)[1]).is_dir()
    assert tokenizer_inline.isascii() and Path(tokenizer_inline.split("=", 1)[1]).is_dir()


def test_serve_path_alias_failure_is_structured_warning_not_silent(ascii_tmp):
    ops = FakeWinOps()
    missing_models = ascii_tmp / "工作台" / "不存在的模型"
    profile = TelaServeProfile(
        preset=str(ascii_tmp / "no-such-預設.txt"),
        models_dir=str(missing_models),
    )
    plan = prepare_serve_paths(
        profile,
        "tela",
        base_env={"PATH": ""},
        platform="win32",
        path_ops=ops,
        alias_root=ascii_tmp / "aliases",
    )
    assert plan.aliased is False
    reasons = set(plan.warnings)
    assert any(
        warning.startswith("path_alias_fallback:models_dir:")
        for warning in reasons
    )
    assert any(
        warning.startswith("path_alias_fallback:preset:") for warning in reasons
    )
    # Fallback keeps the original path (never pretends it was aliased) and
    # exposes the warning in the structured plan.
    assert plan.profile.models_dir == str(missing_models)
    assert plan.to_dict()["warnings"]

    # Junction creation failure also becomes a structured fallback warning.
    ws = _win_workspace(ascii_tmp)
    broken = BrokenJunctionOps()
    broken_plan = prepare_serve_paths(
        TelaServeProfile(models_dir=str(ws["models"])),
        "tela",
        base_env={"PATH": ""},
        platform="win32",
        path_ops=broken,
        alias_root=ascii_tmp / "aliases2",
    )
    assert any(
        warning.startswith("path_alias_fallback:models_dir:junction_failed")
        for warning in broken_plan.warnings
    )


def test_cli_alias_does_not_rewrite_prompt_looking_like_path_flag(ascii_tmp):
    ws = _win_workspace(ascii_tmp)
    tokenizer = ws["work"] / "assets" / "qwen2-tokenizer"
    tokenizer.mkdir(parents=True)
    (ws["work"] / "輸出").mkdir()
    prompt = f"--tokenizer={tokenizer}"
    cli = TelaCliAdapter(
        executable=str(ws["work"] / "tela.exe"),
        runner=lambda args, env, timeout: (0, "ok", ""),
        path_ops=FakeWinOps(),
        platform="win32",
        alias_root=ascii_tmp / "aliases",
    )
    cmd = cli.build_command(
        RenderSpec(
            prompt=prompt,
            frames=294,
            audio=AudioMode.NONE,
            output_dir=str(ws["work"] / "輸出"),
            output_name="clip",
        )
    )
    assert cmd[cmd.index("--prompt") + 1] == prompt


class _FakeStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = list(chunks)

    async def read(self, n: int = 4096) -> bytes:
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""


class _FakeProc:
    def __init__(self, pid: int, chunks: list[bytes], exit_code: int = 1) -> None:
        self.pid = pid
        self.returncode = exit_code
        self.stdout = _FakeStream(chunks)
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode or 0


async def test_serve_manager_attaches_codepage_diagnostics_for_1113(ascii_tmp):
    proc = _FakeProc(
        4001,
        [b"error 1113: No mapping for the Unicode character exists in the target multi-byte code page\n"],
    )

    async def spawn(argv, env, cwd):
        return proc, None

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "starting", "never polled")

    async def noop_kill(pid: int) -> None:
        return None

    ws = _win_workspace(ascii_tmp)
    manager = TelaServeManager(
        executable=str(ws["work"] / "tela.exe"),
        spawn=spawn,
        health_probe=never_ready,
        platform="win32",
        path_ops=FakeWinOps(),
        alias_root=ascii_tmp / "aliases",
        kill_tree=noop_kill,
        is_port_free=lambda host, port: True,
        base_env={"PATH": "/usr/bin"},
        default_profile=TelaServeProfile(models_dir=str(ws["models"])),
    )
    with pytest.raises(TelaServeError) as excinfo:
        await manager.start(TelaServeProfile(models_dir=str(ws["models"])))
    err = excinfo.value
    assert err.code == "process_exited"
    diag = err.detail["codepage_diagnostics"]
    assert diag["platform"] == "windows"
    assert diag["error_1113_detected"] is True
    assert diag["acp"] == 936
    assert any("1113" in message for message in diag["messages"])
    assert any("1113" in hint for hint in err.detail["hints"])
    status = manager.status()
    assert status["state"] == "failed"
    assert status["last_error"]["codepage_diagnostics"]["error_1113_detected"] is True
    # ASCII aliasing is also reported in the launch status/logs.
    assert status["path_aliasing"]["aliased"] is True
    logs = manager.logs(50)["lines"]
    assert any("[serve] path aliasing:" in line for line in logs)
    launch_lines = [line for line in logs if "[serve] launch:" in line]
    assert launch_lines and all("--models" in line for line in launch_lines)
    assert all(str(ws["models"]) not in line for line in launch_lines)


def test_cli_render_aliases_env_and_attaches_1113_diagnostics(ascii_tmp):
    ws = _win_workspace(ascii_tmp)
    ops = FakeWinOps()
    calls: list[tuple[list[str], dict[str, str]]] = []

    def runner(args, env, timeout):
        calls.append((list(args), dict(env)))
        if len(calls) == 1:
            return 1, "", "error 1113: No mapping for the Unicode character exists"
        return 0, "ok", ""

    cli = TelaCliAdapter(
        executable=str(ws["work"] / "tela.exe"),
        env={
            "TELA_CACHE": str(ws["cache"]),
            "TMP": str(ws["temp"]),
            "TELA_MODELS": str(ws["models"]),
        },
        runner=runner,
        path_ops=ops,
        platform="win32",
        alias_root=ascii_tmp / "aliases",
    )
    spec = RenderSpec(
        prompt="x",
        frames=294,
        output_dir=str(ws["work"] / "輸出"),
        output_name="clip",
        refs=(str(ws["work"] / "參考.png"),),
        lora=((str(ws["lora"]), 0.8),),
    )
    (ws["work"] / "輸出").mkdir()
    (ws["work"] / "參考.png").write_bytes(b"PNG")
    failed = cli.render(spec)
    args, env = calls[0]
    assert failed.success is False and failed.error_code == "exit_nonzero"
    assert env["TELA_CACHE"].isascii() and env["TMP"].isascii()
    assert env["TELA_MODELS"].isascii()
    assert args[0] == str(ws["work"] / "tela.exe")
    assert args[args.index("--ref") + 1].isascii()
    assert args[args.index("--lora") + 1].split(":")[0].isascii()
    assert args[args.index("-o") + 1].isascii()
    diag = failed.metadata["codepage_diagnostics"]
    assert diag["error_1113_detected"] is True
    assert "1113" in failed.error
    # Next run succeeds and reports the effective frames/window diagnostics.
    ok = cli.render(spec)
    assert ok.success is True
    assert ok.frames == 294 and ok.metadata["frame_plan"]["effective_frames"] == 294


# --------------------------------------------------------------------------- P1-1 frames / dimensions


def test_build_video_frame_plan_snaps_and_windows():
    valid = build_video_frame_plan(frames=192, fps=24)
    assert valid["effective_frames"] == 192 and valid["snapped"] is False
    assert valid["errors"] == [] and valid["warnings"] == []
    assert valid["window_plan"]["mode"] == "single"

    big = build_video_frame_plan(frames=600, fps=24, vram_gb=10)
    assert big["effective_frames"] == 600
    assert big["window_plan"]["needs_windowed"] is True
    assert big["window_plan"]["single_max_frames"] == 243
    assert big["window_plan"]["window_count"] == 3
    assert any(item["code"] == "needs_windowed" for item in big["warnings"])
    assert [w["start_frame"] for w in big["window_plan"]["windows"]] == [0, 204, 357]

    fits = build_video_frame_plan(frames=651, fps=24, vram_gb=30)
    assert fits["effective_frames"] == 651
    assert fits["window_plan"]["needs_windowed"] is False

    snapped = build_video_frame_plan(frames=288, fps=24)
    assert snapped["effective_frames"] == 294
    assert snapped["trim_extra_frames"] == 6
    assert any(item["code"] == "frames_snapped" for item in snapped["warnings"])

    low = build_video_frame_plan(frames=24, fps=24)
    assert low["effective_frames"] == 39

    too_big = build_video_frame_plan(frames=14405, fps=24)
    assert too_big["errors"] and too_big["errors"][0]["code"] == "frames_exceed_max"

    no_snap = build_video_frame_plan(frames=288, fps=24, snap_frames=False)
    assert no_snap["effective_frames"] == 288
    assert any(item["code"] == "frames_not_17k_plus_5" for item in no_snap["warnings"])

    static = build_video_frame_plan(frames=1, fps=24, static=True)
    assert static["effective_frames"] == 1 and static["static_image"] is True
    assert static["warnings"] == [] and static["errors"] == []


def test_prepare_video_submission_frames_dimensions_and_static():
    snapped = prepare_video_submission(RenderSpec(prompt="x", frames=288))
    assert snapped.ok
    assert snapped.payload["frames"] == 294
    assert snapped.frame_plan["requested_frames"] == 288
    assert snapped.frame_plan["effective_frames"] == 294
    assert snapped.frame_plan["trim_extra_frames"] == 6

    dims = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"width": 1280, "height": 720})
    )
    assert dims.ok
    assert dims.payload["width"] == 1280 and dims.payload["height"] == 704
    assert dims.dimension_plan["snapped"] is True
    assert any(item["code"] == "dimension_snapped" for item in dims.option_validation["warnings"])
    size = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"size": "1280x720"})
    )
    assert size.payload["size"] == "1280x704"
    unchanged = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"size": "1248x704"})
    )
    assert unchanged.payload["size"] == "1248x704"

    static = prepare_video_submission(RenderSpec(prompt="x", frames=1))
    assert static.ok
    assert static.payload["frames"] == 1
    assert static.frame_plan["static_image"] is True

    invalid = prepare_video_submission(RenderSpec(prompt="x", frames=14405))
    assert invalid.ok is False
    assert invalid.errors[0]["code"] == "frames_exceed_max"

    windowed = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"window_frames": 141})
    )
    assert windowed.ok
    assert windowed.window_plan["windowed"] is True
    assert windowed.window_plan["window_count"] == 3
    assert [w["start_frame"] for w in windowed.window_plan["windows"]] == [0, 102, 153]

    bad_window = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"window_frames": 60})
    )
    assert bad_window.ok is False
    assert any(item["code"] == "invalid_window_plan" for item in bad_window.errors)

    auto = prepare_video_submission(
        RenderSpec(prompt="x", frames=294, extra={"vram_gb": 10}),
        env={"TELA_AUTO_WINDOW": "1"},
    )
    assert auto.ok
    assert auto.payload["window_frames"] == 243
    assert auto.window_plan["windowed"] is True and auto.window_plan["auto_windowed"] is True


def test_prepare_video_submission_option_rules_and_follow_up():
    windowed = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            sampling={"cfg": 2.0, "sampler": "euler", "steps": 20},
            extra={
                "window_frames": 141,
                "prompt_neg": "bad anatomy",
                "guidance": 2.5,
                "slg": 1.0,
            },
        )
    )
    assert windowed.ok
    payload = windowed.payload
    assert payload["cfg"] == 1
    assert "prompt_neg" not in payload
    assert "guidance" not in payload and "slg" not in payload
    rules = {entry["rule"] for entry in windowed.corrections}
    assert "windowed.cfg_forced" in rules
    assert "windowed.prompt_neg_dropped" in rules
    assert "cfg_le_one.guidance_dropped" in rules

    spectral = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            sampling={"cfg": 2.0, "sampler": "euler_ancestral", "steps": 20},
            extra={"spectral": "on"},
        )
    )
    assert spectral.ok
    assert "spectral" not in spectral.payload
    assert any(entry["option"] == "spectral" for entry in spectral.corrections)

    nvenc = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            extra={"video_codec": "nvenc", "video_preset": "p1"},
        )
    )
    assert nvenc.ok
    assert nvenc.payload["video_codec"] == "auto"
    assert nvenc.payload["video_preset"] == "p4"
    assert any(
        entry["rule"].startswith("nvenc_fallback") for entry in nvenc.corrections
    )

    conflict = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            extra={"controlnet": "/abs/cn.png", "window_frames": 141},
        )
    )
    assert conflict.ok is False
    assert any(
        item["code"] == "controlnet_windowed_conflict" for item in conflict.errors
    )

    chained = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            extra={"latent_upscaler": "x4", "upscaler": "realesrgan"},
        )
    )
    assert chained.ok
    assert "upscaler" not in chained.payload
    assert chained.follow_up is not None
    assert chained.follow_up["kind"] == "pixel_upscale"
    assert chained.follow_up["payload"] == {"upscaler": "realesrgan"}


def test_prepare_video_submission_aliases_windows_payload_paths(ascii_tmp):
    work = ascii_tmp / "素材"
    work.mkdir()
    ref = work / "參考.png"
    ref.write_bytes(b"PNG")
    lora = ascii_tmp / "模型" / "風格.safetensors"
    lora.parent.mkdir()
    lora.write_bytes(b"LORA")
    alias_root = ascii_tmp / "aliases"
    prepared = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            refs=(str(ref),),
            lora=((str(lora), 0.8),),
        ),
        ops=FakeWinOps(),
        alias_root=alias_root,
    )
    assert prepared.ok is False
    assert any(
        item["code"] == "lora_not_allowed_over_http"
        for item in prepared.errors
    )
    assert prepared.payload["refs"][0].isascii()
    assert Path(prepared.payload["refs"][0]).read_bytes() == b"PNG"
    assert "lora" not in prepared.payload
    assert prepared.path_aliasing is not None
    assert prepared.path_aliasing["aliased"] is True


def test_http_lora_is_rejected_structurally_and_never_sent():
    spec = RenderSpec(
        prompt="x",
        frames=294,
        lora=(("3dsrx", 0.8),),
        extra={"lora_mode": "fold"},
    )
    prepared = prepare_video_submission(spec)
    assert prepared.ok is False
    assert "lora" not in prepared.payload
    errors = [
        item
        for item in prepared.errors
        if item["code"] == "lora_not_allowed_over_http"
    ]
    assert errors and errors[0]["option"] == "lora"
    assert "serve" in errors[0]["message"] and "preset" in errors[0]["message"]
    assert errors[0].get("hint")
    assert any(
        item["code"] == "lora_not_allowed_over_http"
        for item in prepared.option_validation["errors"]
    )
    sampling_lora = prepare_video_submission(
        RenderSpec(
            prompt="x",
            frames=294,
            sampling={"lora": ["3dsrx:0.8"]},
        )
    )
    assert sampling_lora.ok is False
    assert "lora" not in sampling_lora.payload
    assert any(
        item["code"] == "lora_not_allowed_over_http"
        for item in sampling_lora.errors
    )

    adapter, seen = _tela_adapter_with_video_capture()
    with pytest.raises(TelaError) as excinfo:
        adapter.submit_video(spec)
    assert excinfo.value.code == "lora_not_allowed_over_http"
    assert seen == []
    result = adapter.render(spec)
    assert result.success is False
    assert result.error_code == "lora_not_allowed_over_http"
    assert seen == []

    # The CLI transport still supports --lora.
    cli = TelaCliAdapter()
    cmd = cli.build_command(
        RenderSpec(prompt="x", frames=294, lora=(("3dsrx", 0.8),))
    )
    assert cmd[cmd.index("--lora") + 1] == "3dsrx:0.8"


def test_spec_from_video_payload_keeps_sampling_and_reference_keys():
    token = "refstore://" + "a" * 64 + "?ct=image%2Fpng"
    spec = RenderSpec(prompt="x", frames=294, audio=AudioMode.NONE)
    payload = {
        "prompt": "x",
        "model": "tela",
        "frames": 294,
        "audio": "none",
        "first_frame": token,
        "last_frame": "/abs/last.png",
        "mask": "/abs/mask.png",
        "steps": 8,
        "cfg": 1.0,
        "sampler": "euler",
        "spectral": "on",
    }
    rebuilt = spec_from_video_payload(spec, payload)
    assert rebuilt.sampling["first_frame"] == token
    assert rebuilt.sampling["last_frame"] == "/abs/last.png"
    assert rebuilt.sampling["mask"] == "/abs/mask.png"
    assert rebuilt.sampling["steps"] == 8
    assert rebuilt.sampling["sampler"] == "euler"
    assert "first_frame" not in rebuilt.extra
    assert "last_frame" not in rebuilt.extra
    assert rebuilt.extra["spectral"] == "on"

    # Keys the submitted spec itself kept in sampling stay there too.
    original = RenderSpec(
        prompt="x",
        frames=294,
        sampling={"first_frame": token, "spark": True},
    )
    kept = spec_from_video_payload(
        original,
        {"prompt": "x", "frames": 294, "first_frame": token, "spark": True},
    )
    assert kept.sampling == {"first_frame": token, "spark": True}
    assert "first_frame" not in kept.extra and "spark" not in kept.extra


def test_build_video_payload_rejects_unresolved_refstore_token():
    token = "refstore://" + "b" * 64 + "?ct=image%2Fpng"
    spec = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        sampling={"first_frame": token},
    )
    with pytest.raises(TelaError) as excinfo:
        build_video_payload(spec)
    assert excinfo.value.code == "unresolved_ref_token"
    assert excinfo.value.retryable is False
    assert excinfo.value.param == "first_frame"
    assert "first_frame" in str(excinfo.value)

    prepared = prepare_video_submission(spec)
    assert prepared.ok is False
    assert any(
        item["code"] == "unresolved_ref_token" and item["option"] == "first_frame"
        for item in prepared.errors
    )
    adapter, seen = _tela_adapter_with_video_capture()
    result = adapter.render(spec)
    assert result.success is False
    assert result.error_code == "unresolved_ref_token"
    assert seen == []


def test_cli_command_emits_first_frame_preserved_in_sampling(tmp_path):
    cli = TelaCliAdapter()
    rebuilt = spec_from_video_payload(
        RenderSpec(
            prompt="x",
            frames=294,
            audio=AudioMode.NONE,
            sampling={"first_frame": "/abs/first.png"},
            output_dir=str(tmp_path),
            output_name="clip",
        ),
        {
            "prompt": "x",
            "model": "tela",
            "frames": 294,
            "audio": "none",
            "first_frame": "/abs/first.png",
        },
    )
    assert rebuilt.sampling["first_frame"] == "/abs/first.png"
    cmd = cli.build_command(rebuilt)
    assert cmd[cmd.index("--first-frame") + 1] == "/abs/first.png"


@pytest.mark.parametrize(
    ("key", "flag"),
    [
        ("facefix", "--facefix"),
        ("capture_hessians", "--capture-hessians"),
        ("spark_reblock_reuse", "--spark-reblock-reuse"),
    ],
)
def test_cli_sampling_boolean_flags_survive_prepare_roundtrip(key, flag):
    spec = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        sampling={key: True},
    )
    prepared = prepare_video_submission(spec, transport="cli", env={})
    assert prepared.ok is True
    rebuilt = spec_from_video_payload(prepared.spec, prepared.payload)
    assert rebuilt.sampling[key] is True
    assert key not in rebuilt.extra
    cli = TelaCliAdapter()
    cmd = cli.build_command(rebuilt)
    assert cmd.count(flag) == 1
    assert cli._last_cli_option_notes == []


@pytest.mark.parametrize(
    ("sampling_quant", "extra_quant", "expected"),
    [
        ({"dit": "int8"}, None, ["--quant", "dit=int8"]),
        ({"dit": "int8"}, {"dit": "fp16"}, ["--quant", "dit=fp16"]),
        ("dit=int8", None, ["--quant", "dit=int8"]),
    ],
)
def test_cli_sampling_quant_survives_prepare_roundtrip(
    sampling_quant, extra_quant, expected
):
    extra = {"quant": extra_quant} if extra_quant is not None else {}
    spec = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        sampling={"quant": sampling_quant},
        extra=extra,
    )
    prepared = prepare_video_submission(spec, transport="cli", env={})
    assert prepared.ok is True
    rebuilt = spec_from_video_payload(prepared.spec, prepared.payload)
    cli = TelaCliAdapter()
    cmd = cli.build_command(rebuilt)
    assert cmd.count("--quant") == 1
    start = cmd.index("--quant")
    assert cmd[start : start + 2] == expected
    assert cli._last_cli_option_notes == []


def test_cli_sampling_bool_explicit_false_and_extra_override():
    override = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        sampling={"facefix": True},
        extra={"facefix": False},
    )
    prepared = prepare_video_submission(override, transport="cli", env={})
    assert prepared.ok is True
    rebuilt = spec_from_video_payload(prepared.spec, prepared.payload)
    assert rebuilt.sampling["facefix"] is False
    cli = TelaCliAdapter()
    cmd = cli.build_command(rebuilt)
    assert "--facefix" not in cmd
    assert cli._last_cli_option_notes == []

    explicit_false = RenderSpec(
        prompt="x",
        frames=294,
        audio=AudioMode.NONE,
        sampling={"capture_hessians": False},
    )
    prepared_false = prepare_video_submission(
        explicit_false, transport="cli", env={}
    )
    assert prepared_false.ok is True
    rebuilt_false = spec_from_video_payload(
        prepared_false.spec, prepared_false.payload
    )
    assert rebuilt_false.sampling["capture_hessians"] is False
    cli_false = TelaCliAdapter()
    assert "--capture-hessians" not in cli_false.build_command(rebuilt_false)
    assert cli_false._last_cli_option_notes == []


def test_windows_doctor_keeps_original_executable_path(ascii_tmp):
    exe_path = ascii_tmp / "工作台" / "tools" / "tela" / "bin" / "tela.exe"
    exe_path.parent.mkdir(parents=True)
    exe_path.write_bytes(b"TELA")
    exe = str(exe_path)
    alias_root = ascii_tmp / "aliases"
    http_seen: list[list[str]] = []
    http_adapter = TelaAdapter(
        "http://tela.test",
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
        doctor_executable=exe,
        cli_runner=lambda args, env, timeout: (
            http_seen.append(list(args)) or 0,
            json.dumps(DOCTOR_OK),
            "",
        ),
        path_ops=FakeWinOps(),
        alias_root=alias_root,
    )
    http_adapter._run_doctor([])
    assert http_seen and http_seen[0][0] == exe
    assert not alias_root.exists()

    cli_seen: list[list[str]] = []
    cli = TelaCliAdapter(
        executable=exe,
        runner=lambda args, env, timeout: (
            cli_seen.append(list(args)) or 0,
            json.dumps(DOCTOR_OK),
            "",
        ),
        path_ops=FakeWinOps(),
        platform="win32",
        alias_root=alias_root,
    )
    cli._run_doctor()
    assert cli_seen and cli_seen[0][0] == exe
    assert not alias_root.exists()


def test_cli_sampling_size_width_height_and_ignored_option_note(tmp_path):
    cli = TelaCliAdapter()
    cmd = cli.build_command(
        RenderSpec(
            prompt="x",
            frames=294,
            audio=AudioMode.NONE,
            sampling={
                "size": "512x512",
                "width": 1280,
                "height": 720,
                "mystery": 7,
            },
            output_dir=str(tmp_path),
            output_name="clip",
        )
    )
    assert cmd[cmd.index("--size") + 1] == "512x512"
    assert cmd[cmd.index("--width") + 1] == "1280"
    assert cmd[cmd.index("--height") + 1] == "720"
    assert cmd.count("--size") == 1
    assert cmd.count("--width") == 1 and cmd.count("--height") == 1
    assert any(
        note.startswith("cli_option_ignored:mystery:")
        for note in cli._last_cli_option_notes
    )
    conflict_cmd = cli.build_command(
        RenderSpec(
            prompt="x",
            frames=294,
            audio=AudioMode.NONE,
            sampling={"steps": 5, "cfg": 1.5},
            extra={"steps": 9},
            output_dir=str(tmp_path),
            output_name="clip",
        )
    )
    assert conflict_cmd[conflict_cmd.index("--steps") + 1] == "9"
    assert conflict_cmd[conflict_cmd.index("--cfg") + 1] == "1.5"

    calls: list[list[str]] = []

    def runner(args, env, timeout):
        calls.append(list(args))
        return 0, "ok", ""

    cli2 = TelaCliAdapter(executable="tela", runner=runner)
    result = cli2.render(
        RenderSpec(
            prompt="x",
            frames=294,
            audio=AudioMode.NONE,
            sampling={"size": "512x512", "mystery": 7},
            output_dir=str(tmp_path),
            output_name="clip",
        )
    )
    assert result.success is True
    assert calls[0][calls[0].index("--size") + 1] == "512x512"
    assert any(
        note.startswith("cli_option_ignored:mystery:")
        for note in result.metadata["cli_option_notes"]
    )
    assert any(
        note.startswith("cli_option_ignored:mystery:")
        for note in result.metadata["option_validation"]["notes"]
    )


# --------------------------------------------------------------------------- P1-1/P1-3 adapter submission


def _tela_adapter_with_video_capture():
    seen: list[dict] = []

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/videos":
            seen.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "v1", "status": "queued"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return TelaAdapter("http://tela.test", client=client), seen


def test_tela_adapter_video_payload_frame_snapping_and_static():
    adapter, seen = _tela_adapter_with_video_capture()
    for frames, expected in ((192, 192), (294, 294), (651, 651), (288, 294)):
        adapter.submit_video(RenderSpec(prompt="x", frames=frames))
        assert seen[-1]["frames"] == expected
    with pytest.raises(Exception):
        adapter.submit_video(RenderSpec(prompt="x", frames=14405))
    assert len(seen) == 4  # invalid frames never reached HTTP
    adapter.submit_video(RenderSpec(prompt="x", frames=1, audio=AudioMode.NONE))
    assert seen[-1]["frames"] == 1


def test_tela_adapter_render_metadata_records_frame_and_window_plan(tmp_path):
    routes = {
        ("POST", "/v1/videos"): httpx.Response(200, json={"id": "v1", "status": "completed"}),
        ("GET", "/v1/videos/v1/content"): httpx.Response(200, content=b"VIDEO"),
    }

    def handler(req):
        key = (req.method, req.url.path)
        if key in routes:
            return routes[key]
        return httpx.Response(404)

    adapter = TelaAdapter(
        "http://tela.test", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = adapter.render(
        RenderSpec(
            prompt="x",
            frames=288,
            sampling={"cfg": 2.0, "sampler": "euler_ancestral", "steps": 20},
            extra={"spectral": "on", "vram_gb": 10},
            output_dir=str(tmp_path),
            output_name="clip",
        )
    )
    assert result.success is True
    assert result.frames == 294
    meta = result.metadata
    assert meta["frame_plan"]["requested_frames"] == 288
    assert meta["frame_plan"]["effective_frames"] == 294
    assert meta["frame_plan"]["trim_extra_frames"] == 6
    assert meta["window_plan"]["needs_windowed"] is True
    assert any(
        entry["option"] == "spectral"
        for entry in meta["option_validation"]["corrections"]
    )


# --------------------------------------------------------------------------- P1-3 scheduler downgrade retry


class _FlakyEngine:
    name = "flaky"

    def __init__(self, results: list[RenderResult]) -> None:
        self._results = list(results)
        self.specs: list[RenderSpec] = []
        self.calls = 0
        self.free_calls = 0

    def render(self, spec, *, cancel=None, on_progress=None):
        self.calls += 1
        self.specs.append(spec)
        if self._results:
            return self._results.pop(0)
        return RenderResult(success=True, output_path="/tmp/ok.mp4", frames=spec.frames)

    def free(self):
        self.free_calls += 1

    def probe(self):  # pragma: no cover - not used
        raise NotImplementedError

    def health(self):  # pragma: no cover - not used
        raise NotImplementedError


def _scheduler_with(engine, tmp_path):
    queue = JobQueue(InMemoryJobStore(), QueuePolicy(aging_interval=0, backoff_base=1))
    sched = Scheduler(
        queue,
        {"flaky": engine},
        output_dir=tmp_path / "out",
        config=SchedulerConfig(poll_interval=0.01, heartbeat_interval=0.02),
        default_engine="flaky",
    )
    return queue, sched


def test_scheduler_retry_downgrade_once_for_spectral(tmp_path):
    engine = _FlakyEngine(
        [
            RenderResult(success=False, error="spectral is incompatible with cfg>1", retryable=False),
            RenderResult(success=True, output_path="/tmp/out.mp4", frames=294),
        ]
    )
    queue, sched = _scheduler_with(engine, tmp_path)
    _job, _ = queue.submit(
        {
            "engine": "flaky",
            "spec": RenderSpec(
                prompt="x",
                frames=294,
                sampling={"cfg": 2.0, "sampler": "euler", "steps": 20},
                extra={"spectral": "on"},
            ).to_dict(),
        }
    )
    outcome = sched.run_once()
    assert outcome.state == "succeeded"
    assert engine.calls == 2
    assert "spectral" in engine.specs[0].sampling or "spectral" in engine.specs[0].extra
    assert "spectral" not in engine.specs[1].sampling
    assert "spectral" not in engine.specs[1].extra
    assert outcome.result.metadata["retry_downgrade"]["drop_options"] == ["spectral"]
    assert outcome.result.metadata["retry_downgrade"]["retry_succeeded"] is True
    assert outcome.retry_downgrade and outcome.retry_downgrade["rule"] == "spectral"


def test_scheduler_retry_downgrade_only_once_and_unrelated_error_unchanged(tmp_path):
    engine = _FlakyEngine(
        [
            RenderResult(success=False, error="nvenc encoder init failed", retryable=False),
            RenderResult(success=False, error="nvenc still failing", retryable=False),
            RenderResult(success=True, output_path="/tmp/never.mp4", frames=294),
        ]
    )
    queue, sched = _scheduler_with(engine, tmp_path)
    queue.submit(
        {
            "engine": "flaky",
            "spec": RenderSpec(
                prompt="x",
                frames=294,
                extra={"video_codec": "nvenc", "video_preset": "p1"},
            ).to_dict(),
        }
    )
    outcome = sched.run_once()
    assert outcome.state == "failed"
    assert engine.calls == 2  # never loops
    assert "video_codec" not in engine.specs[1].extra
    assert outcome.retry_downgrade["retry_succeeded"] is False

    plain = _FlakyEngine(
        [RenderResult(success=False, error="CUDA out of memory", retryable=False)]
    )
    q2, sched2 = _scheduler_with(plain, tmp_path)
    q2.submit(
        {
            "engine": "flaky",
            "spec": RenderSpec(prompt="x", frames=294, extra={"spectral": "on"}).to_dict(),
        }
    )
    out2 = sched2.run_once()
    assert out2.state == "failed" and plain.calls == 1
    assert out2.retry_downgrade is None


def test_scheduler_retry_drops_first_frame_on_chain_failure(tmp_path):
    engine = _FlakyEngine(
        [
            RenderResult(success=False, error="chain first frame conditioning failed", retryable=False),
            RenderResult(success=True, output_path="/tmp/out.mp4", frames=294),
        ]
    )
    queue, sched = _scheduler_with(engine, tmp_path)
    queue.submit(
        {
            "engine": "flaky",
            "chain": True,
            "spec": RenderSpec(
                prompt="x",
                frames=294,
                extra={"first_frame": "/abs/frame.png", "chain": True},
            ).to_dict(),
        }
    )
    outcome = sched.run_once()
    # Dropping first_frame changes the task semantics (I2VA -> T2VA): the
    # downgraded retry must not be marked succeeded silently (issue #9).
    assert outcome.state == "failed"
    assert engine.calls == 2
    assert engine.specs[0].extra.get("first_frame") == "/abs/frame.png"
    assert "first_frame" not in engine.specs[1].extra
    assert "first_frame_dropped" in (outcome.job.last_error or "")
    retry = outcome.retry_downgrade
    assert retry is not None
    assert retry["rule"] == "chain_first_frame"
    assert retry["retry_succeeded"] is True
    assert retry["accepted"] is False
    assert retry["semantics_changing"] is True
    assert retry["downgrade_rejected"] is True
    assert outcome.result is not None
    metadata_retry = outcome.result.metadata["retry_downgrade"]
    assert metadata_retry["accepted"] is False


class _DenyGpu:
    def acquire(self, request, ttl=None):
        return None

    def release(self, lease_id):  # pragma: no cover - not called
        return None

    def heartbeat(self, lease_id, ttl=None):  # pragma: no cover - not called
        return True


def test_scheduler_claim_next_does_not_reclaim_deferred_job(tmp_path):
    from app.engine.mock import MockEngine

    queue = JobQueue(InMemoryJobStore(), QueuePolicy(aging_interval=0, backoff_base=1))
    sched = Scheduler(
        queue,
        {"mock": MockEngine()},
        output_dir=tmp_path / "out",
        gpu=_DenyGpu(),
        config=SchedulerConfig(poll_interval=0.01, heartbeat_interval=0.02, defer_delay=0.0),
        default_engine="mock",
    )
    job, _ = queue.submit(
        {"spec": RenderSpec(prompt="x", frames=24).to_dict()}, vram_mb=14336
    )
    assert sched.claim_next() is None
    current = queue.store.get(job.id)
    assert current.state.value == "queued"
    assert current.attempts == 0


# --------------------------------------------------------------------------- P1-4 capability probing


def test_tela_adapter_probe_merges_binary_hints_and_evidence(tmp_path):
    binary = tmp_path / "tela.exe"
    binary.write_bytes(
        b"MZ fake tela --controlnet --window-frames --spectral liteca h264_nvenc --spark-reblock-reuse"
    )

    def handler(req):
        if req.url.path == "/health":
            return httpx.Response(200, json=HEALTH_READY)
        if req.url.path == "/v1/models/tela":
            return httpx.Response(
                200,
                json={"data": {"id": "tela", "capabilities": {"video": True, "image": True, "audio": True, "controlnet": False}}},
            )
        return httpx.Response(404)

    adapter = TelaAdapter(
        "http://tela.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        doctor_runner=lambda timeout: DOCTOR_OK,
        doctor_executable=str(binary),
        capability_cache={},
    )
    cap = adapter.probe()
    # doctor remains authoritative and its keys are preserved
    assert cap.doctor["version"] == "0.5.20" and cap.doctor["ok"] is True
    # existing known capability (controlnet=False from model caps) is not
    # downgraded/upgraded by the binary scan; unknown ones are upgraded.
    assert cap.features["controlnet"] is Tri.NO
    assert cap.features["spectral"] is Tri.YES
    assert cap.features["windowed"] is Tri.YES
    binary_probe = cap.doctor["binary_probe"]
    assert binary_probe["source"] == "binary_probe"
    assert binary_probe["binary_path"].endswith("tela.exe")
    evidence = binary_probe["evidence"]
    assert any("--controlnet" in hit for hit in evidence["controlnet"])

    # Missing binary: no crash, no binary_probe injected, doctor untouched.
    missing = TelaAdapter(
        "http://tela.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        doctor_runner=lambda timeout: DOCTOR_OK,
        doctor_executable=str(tmp_path / "missing-tela.exe"),
    )
    cap2 = missing.probe()
    assert cap2.doctor == DOCTOR_OK
    assert "binary_probe" not in cap2.doctor


def test_cli_adapter_and_preflight_probe_binary_capabilities(tmp_path):
    binary = tmp_path / "tela.exe"
    binary.write_bytes(b"--window-frames --controlnet --allow-legacy-render")
    cli = TelaCliAdapter(
        executable=str(binary),
        runner=lambda args, env, timeout: (0, json.dumps(DOCTOR_OK), ""),
        capability_cache={},
    )
    cap = cli.probe()
    assert cap.doctor["version"] == "0.5.20"
    assert cap.features["windowed"] is Tri.YES
    assert cap.features["allow_legacy_render"] is Tri.YES
    assert cap.doctor["binary_probe"]["source"] == "binary_probe"

    direct = probe_binary_capabilities(binary, cache={})
    assert direct["available"] is True
    assert direct["features"]["windowed"] == "yes"
    assert direct["evidence"]["windowed"]
    missing = probe_binary_capabilities(tmp_path / "nope.exe")
    assert missing["available"] is False and missing["reason"] == "missing_binary"
