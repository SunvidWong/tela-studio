"""Tests for the tela error catalog (``app.engine.tela_messages``)."""
from __future__ import annotations

import httpx
import pytest

from app.engine.base import CancelToken, RenderSpec
from app.engine.tela import TelaAdapter, TelaError
from app.engine.tela_messages import (
    CATALOG,
    CATEGORIES,
    catalog,
    error_detail,
    explain,
    explain_tail,
    lookup,
)


def test_catalog_shape_and_uniqueness():
    codes = [issue.code for issue in CATALOG]
    assert len(codes) == len(set(codes))
    assert len(codes) >= 35
    for item in catalog():
        assert item["code"] and item["title"] and item["detail"]
        assert item["category"] in CATEGORIES
        assert item["hints"] and all(isinstance(hint, str) and hint for hint in item["hints"])
        assert item["pattern"]
    present = {issue.category for issue in CATALOG}
    assert {
        "memory",
        "model",
        "request",
        "params",
        "paths",
        "runtime",
        "media",
    } <= present


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (
            "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB; 4.50 / 83.20 GiB free",
            "vram_oom",
        ),
        ("RuntimeError: CUDA out of memory", "vram_oom"),
        ("MemoryError: unable to allocate array", "system_ram_oom"),
        ("RuntimeError: Memory Allocation failed while mapping weights", "memory_allocation_failed"),
        ("Failed to allocate 403 MiB for tensor", "memory_allocation_failed"),
        ("RuntimeError: scratch overflow while allocating workspace", "scratch_overflow"),
        (
            "OSError: [WinError 1455] The paging file is too small for this operation to complete",
            "winerror_1455",
        ),
        ("OSError: [WinError 8] Not enough memory resources are available", "winerror_8"),
        (
            "Error loading text_encoder: shape mismatch for qwen3vl.proj.weight",
            "shape_mismatch_text_encoder",
        ),
        ("RuntimeError: size mismatch for vae.decoder.conv.weight", "shape_mismatch_vae"),
        (
            "Error(s) in loading state_dict for UNet: size mismatch for blocks.0.weight",
            "shape_mismatch_checkpoint",
        ),
        ("RuntimeError: weight has shape [1, 2], expected [1, 3]", "shape_mismatch_checkpoint"),
        ("RuntimeError: no tensor blocks.42", "trim_checkpoint_unsupported"),
        (
            "不支持该 trim checkpoint：checkpoint=fastvideo_fasth3_trim_8step_int8_convrot.safetensors "
            "只有 42 个主 blocks（blocks.0..41），而 tela 0.5.20 serve 按 50-block H3 加载"
            "（预期 blocks.0..49），缺少 blocks.42",
            "trim_checkpoint_unsupported",
        ),
        ("RuntimeError: No tensor named blocks.0.attn.weight in checkpoint", "missing_tensor"),
        ("ValueError: LoRA not found: 3dsrx.safetensors", "lora_not_found"),
        ("RuntimeError: lora 3dsrx incompatible rank 64 vs base 32", "lora_incompatible"),
        ("ValueError: nvfp4 weights require Blackwell (RTX 50) GPU", "quant_requires_blackwell"),
        ("FileNotFoundError: checkpoint minimax-h3.pt not found", "checkpoint_not_found"),
        ("ValueError: preset D:/configs/m0.txt not found", "preset_not_found"),
        ("RuntimeError: tokenizer directory not found", "tokenizer_missing"),
        ("RuntimeError: text_encoder file does not exist", "text_encoder_missing"),
        ("doctor: missing_components=['vae']", "doctor_missing_components"),
        ("ValueError: frames must be 17k+5, got 250", "frames_not_17k_plus_5"),
        ("ValueError: --extend requires tail frames (39+51k)", "extend_frames_invalid"),
        ("ValueError: width must be a multiple of 32, got 500", "size_not_multiple_of_32"),
        ("ValueError: height 5000 is out of range", "size_out_of_range"),
        ("ValueError: unsupported fps=30", "fps_invalid"),
        ("ValueError: duration exceeds maximum supported length", "duration_too_long"),
        ("ValueError: windowed mode does not support cfg > 1", "windowed_cfg_conflict"),
        ("ValueError: guidance requires cfg > 1", "guidance_requires_cfg"),
        (
            "ValueError: latent upscaler and pixel upscaler cannot run in the same pass",
            "upscaler_conflict",
        ),
        ("ValueError: spectral is incompatible with windowed mode", "speed_option_conflict"),
        ("ValueError: controlnet is not supported in this mode", "controlnet_conflict"),
        ("ValueError: --dub requires a video file", "dub_requires_video"),
        ("HTTP 400: 'sampling' must be a scalar value", "payload_schema_mismatch"),
        ("UnicodeEncodeError: 'gbk' codec can't encode character '\\u5de5'", "windows_non_ascii_path_1113"),
        ("OSError: [WinError 5] Access is denied", "winerror_5"),
        (
            "OSError: [WinError 32] The process cannot access the file because it is being used by another process",
            "winerror_32",
        ),
        ("OSError: [WinError 112] There is not enough space on the disk", "winerror_112"),
        ("OSError: [WinError 2] The system cannot find the file specified", "winerror_2"),
        ("OSError: [WinError 3] The system cannot find the path specified", "winerror_3"),
        ("OSError: (win32 error 2) The system cannot find the file specified", "winerror_2"),
        ("OSError: (win32 error 5) Access is denied", "winerror_5"),
        ("OSError: (win32 error 32) The process cannot access the file", "winerror_32"),
        ("OSError: (win32 error 112) There is not enough space on the disk", "winerror_112"),
        ("OSError: (win32 error 1455) The paging file is too small", "winerror_1455"),
        ("OSError: (win32 error 10013) forbidden socket access", "port_conflict_or_reserved"),
        (
            "OSError: [WinError 10013] An attempt was made to access a socket in a way forbidden",
            "port_conflict_or_reserved",
        ),
        ("httpx.ConnectError: [Errno 61] Connection refused", "engine_unreachable"),
        ("HTTP 503: Service Unavailable (still loading weights)", "engine_loading"),
        ("RuntimeError: the engine has no weights loaded", "no_weights_loaded"),
        ("HTTP 401: invalid api key", "engine_auth"),
        ("HTTP 404: no route /v1/unknown", "engine_route_not_found"),
        (
            "tela error (409): cannot delete a video job while in_progress",
            "cancel_conflict_409",
        ),
        ("tela video job cancelled", "render_cancelled"),
        ("EngineTimeout: timed out waiting for tela video job v1 after 30s", "timeout"),
        ("cudaErrorInsufficientDriver: driver too old", "cuda_driver_too_old"),
        ("ffmpeg exited with code 1: Unknown encoder 'libx264'", "ffmpeg_failed"),
        ("tela /v1/videos returned no JSON object", "engine_bad_response"),
        ("tela serve process exited with code 1", "engine_process_exit"),
    ],
)
def test_explain_table(text, code):
    result = explain(text)
    assert result.known is True
    assert result.code == code
    assert result.original == text.strip()
    assert result.title and result.detail and result.hints


def test_vram_formatter_extracts_free_and_total():
    result = explain("CUDA out of memory; 4.50 / 83.20 GiB free")
    assert result.code == "vram_oom"
    assert "4.50" in result.detail and "83.20" in result.detail
    no_numbers = explain("CUDA out of memory")
    assert "GiB / 总量" not in no_numbers.detail


def test_trim_checkpoint_formatter_extracts_missing_block_and_count():
    result = explain(
        "不支持该 trim checkpoint：checkpoint=fastvideo_fasth3_trim_8step_int8_convrot.safetensors "
        "只有 42 个主 blocks（blocks.0..41），而 tela 0.5.20 serve 按 50-block H3 加载"
        "（预期 blocks.0..49），缺少 blocks.42"
    )
    assert result.code == "trim_checkpoint_unsupported"
    assert result.known is True
    assert "blocks.42" in result.detail
    assert "42 个主 blocks" in result.detail
    assert any("minimax_h3_fl2va_pruned_int8_convrot.safetensors" in hint for hint in result.hints)
    assert "tela_preflight" in " ".join(result.hints)
    raw = explain("tela: no tensor blocks.42")
    assert raw.code == "trim_checkpoint_unsupported"
    assert "blocks.42" in raw.detail
    # LoRA context must fall through to missing_tensor instead of blaming trim.
    lora = explain("lora 3dsrx: no tensor blocks.3 in lora")
    assert lora.code == "missing_tensor"
    lora_short = explain("lora: no tensor blocks.3")
    assert lora_short.code == "missing_tensor"
    # Range spelling blocks.10..41 must not backtrack into a bogus blocks.1.
    ranged = explain("trim checkpoint with blocks.10..41 and 50-block layout")
    assert ranged.code == "trim_checkpoint_unsupported"
    assert "错误文本指向缺少" not in ranged.detail


def test_unknown_keeps_original_text():
    raw = "Wobbleflux invariant violated at frame 9000 while fluxing"
    result = explain(raw)
    assert result.known is False
    assert result.code == "unknown"
    assert result.original == raw
    assert result.hints
    assert error_detail(raw)["original"] == raw


def test_empty_text_is_not_known():
    result = explain("   ")
    assert result.code == "empty"
    assert result.known is False
    assert result.original == ""


def test_misdiagnosis_counterexamples():
    # Normal startup chatter is not an error unless a real failure is present.
    loading = explain("loading weights")
    assert loading.known is False and loading.code == "unknown"
    tail = explain_tail("loading weights\nFatal: unreleased failure")
    assert tail.known is False and tail.code == "unknown"
    # Bare numbers are not HTTP status context.
    assert explain("seed 503 invalid").code == "unknown"
    alloc = explain("Failed to allocate 403 MiB for tensor")
    assert alloc.code == "memory_allocation_failed"
    assert alloc.code not in ("engine_auth", "engine_loading")
    # Contextual status codes are still recognised.
    assert explain("HTTP 503: Service Unavailable (still loading weights)").code == "engine_loading"
    assert explain("HTTP 401: unauthorized").code == "engine_auth"
    assert explain("HTTP 404: no route /v1/unknown").code == "engine_route_not_found"
    excluded = explain_tail(
        "HTTP 503 service unavailable",
        exclude_codes=("engine_loading",),
    )
    assert excluded.known is False and excluded.code == "unknown"


def test_explain_tail_skips_serve_launch_lines_and_preset_names():
    log = "\n".join(
        [
            "[serve] launch: tela serve --preset D:/models/int4-rtx50/preset.txt --listen 127.0.0.1:8765",
            "loading weights",
            "Fatal: wobbleflux exploded",
        ]
    )
    result = explain_tail(log, exclude_codes=("engine_loading",))
    assert result.known is False and result.code == "unknown"
    assert "[serve]" not in result.original
    assert "--preset" not in result.original
    assert "int4-rtx50" not in result.original

    # The same tail without the exclude list must still never blame loading or
    # the launch line for a failure.
    plain = explain_tail(log)
    assert plain.code not in ("engine_loading", "preset_not_found", "quant_requires_blackwell")


def test_explain_tail_skips_noise_and_picks_last_recognised_error():
    log = "\n".join(
        [
            "[tela:perf] step=12 tokens=311",
            "event=video_job_progress",
            "some unrelated startup line",
            "RuntimeError: checkpoint minimax-h3.pt not found",
            "progress=80",
            "",
        ]
    )
    result = explain_tail(log)
    assert result.known is True
    assert result.code == "checkpoint_not_found"
    assert result.original == "RuntimeError: checkpoint minimax-h3.pt not found"


def test_explain_tail_respects_line_window_and_multiline_fallback():
    old_error = "CUDA out of memory"
    noise = [f"filler line {i}" for i in range(12)]
    log = "\n".join([old_error, *noise])
    result = explain_tail(log, lines=8)
    assert result.known is False
    assert old_error not in result.original

    multi = "loading weights failed:\nshape mismatch for vae.decoder.weight\nexpected 16 channels"
    matched = explain_tail(multi, lines=8)
    assert matched.known is True
    assert matched.code == "shape_mismatch_vae"


def test_lookup_and_categories():
    issue = lookup("frames_not_17k_plus_5")
    assert issue is not None and issue.category == "request"
    assert lookup("does_not_exist") is None
    result = explain("CUDA out of memory")
    payload = error_detail("CUDA out of memory")
    assert payload["code"] == "vram_oom"
    assert payload["category_label"] == CATEGORIES["memory"]
    assert payload["hints"] == list(result.hints)


def test_adapter_http_error_carries_explanation():
    def handler(req):
        return httpx.Response(
            507,
            json={"error": {"code": "insufficient_storage", "message": "CUDA out of memory", "type": "server_error"}},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TelaAdapter("http://tela.test", client=client)
    with pytest.raises(TelaError) as excinfo:
        adapter.get_model("tela")
    err = excinfo.value
    assert err.code == "oom"
    assert err.explanation is not None
    assert err.explanation.code == "vram_oom"


def test_adapter_video_failure_and_loading_carry_diagnosis(tmp_path):
    routes = {
        ("POST", "/v1/videos"): httpx.Response(200, json={"id": "v1", "status": "queued"}),
        ("GET", "/v1/videos/v1/events"): httpx.Response(
            200,
            content=(
                b"event: video_job_failed\ndata: "
                b'{"id":"v1","status":"failed","error":"CUDA out of memory. 1.00 / 24.00 GiB free","code":"oom"}\n\n'
            ),
        ),
        ("GET", "/v1/videos/v1"): httpx.Response(
            200,
            json={"id": "v1", "status": "failed", "error": "CUDA out of memory", "code": "oom"},
        ),
    }

    def handler(req):
        key = (req.method, req.url.path)
        if key in routes:
            return routes[key]
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no route"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TelaAdapter("http://tela.test", client=client)
    result = adapter.render(RenderSpec(prompt="x", frames=294, output_dir=str(tmp_path)))
    assert result.success is False and result.error_code == "oom"
    assert result.metadata["diagnosis"]["code"] == "vram_oom"

    loading = TelaAdapter(
        "http://tela.test",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(503, json={"error": {"message": "loading weights"}}))
        ),
    )
    res = loading.render(RenderSpec(prompt="x", frames=294))
    assert res.success is False and res.retryable is True
    # 503 loading is mapped by the adapter to service_unavailable; the job
    # API enriches last_error via tela_messages, and direct error_detail matches.
    assert error_detail(res.error or "")["known"] is True


def test_local_cancel_sends_delete_instead_of_only_dropping_wait(tmp_path):
    state = {"cancelled": False, "deletes": 0}
    token = CancelToken()

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.method == "POST" and path == "/v1/videos":
            return httpx.Response(200, json={"id": "v1", "status": "queued"})
        if path == "/v1/videos/v1/events":
            return httpx.Response(404)
        if req.method == "DELETE" and path == "/v1/videos/v1":
            state["deletes"] += 1
            return httpx.Response(200, json={"deleted": True, "id": "v1", "object": "video.deleted"})
        if path == "/v1/videos/v1":
            if not state["cancelled"]:
                state["cancelled"] = True
                token.cancel("user")
            return httpx.Response(200, json={"id": "v1", "status": "in_progress", "progress": 30})
        return httpx.Response(404, json={"error": {"message": "no route"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TelaAdapter("http://tela.test", client=client, poll_interval=0.001)
    result = adapter.render(
        RenderSpec(prompt="x", frames=294, output_dir=str(tmp_path)), cancel=token
    )
    assert result.success is False and result.cancelled is True
    assert state["deletes"] == 1
    assert result.metadata["cancel"]["deleted"] is True
    assert result.metadata["engine_cancel_confirmed"] is True
