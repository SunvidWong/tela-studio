"""Tests for the paired A/B VLM quality evaluator bridge and adapter contract.

Covers ``scripts/adapters/training_eval_quality.py`` with a fake VLM HTTP
transport (invocation payload, blind A/B order, parsing, rubric aggregation,
error/timeout/empty-sample fail-closed behaviour), a loopback ``/api/chat``
server smoke through the real CLI, and the ``CommandEvaluatorAdapter``
anti-gaming gate (paired comparison + minimum sample count + required keys).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from app.jobs.subprocess_runner import ProcessResult
from app.training import (
    CommandEvaluatorAdapter,
    EvaluatorCommandConfig,
    TrainingFailed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
QUALITY_SCRIPT = REPO_ROOT / "scripts" / "adapters" / "training_eval_quality.py"

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-payload"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


quality_bridge = _load(QUALITY_SCRIPT, "tela_training_eval_quality_bridge")


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def __call__(self, url, payload, timeout):
        index = len(self.calls)
        self.calls.append({"url": url, "payload": payload, "timeout": timeout})
        return self.handler(index, url, payload, timeout)


def _scores(value: float) -> dict[str, float]:
    return {dim: float(value) for dim in quality_bridge.RUBRIC_DIMENSIONS}


def _ollama_response(
    a_scores,
    b_scores,
    winner: str = "A",
    *,
    reason: str = "looks fine",
    content: str | None = None,
    model: str = "qwen3-vl:8b",
    prompt_tokens: int = 100,
    eval_tokens: int = 50,
) -> dict:
    if content is None:
        content = json.dumps(
            {"a": a_scores, "b": b_scores, "winner": winner, "reason": reason}
        )
    return {
        "model": model,
        "message": {"role": "assistant", "content": content},
        "prompt_eval_count": prompt_tokens,
        "eval_count": eval_tokens,
        "done_reason": "stop",
    }


def _make_pairs(root: Path, count: int = 4, ids: list[str] | None = None) -> list[dict]:
    pairs = []
    for index in range(count):
        base = root / "samples" / f"base_{index}.png"
        candidate = root / "samples" / f"candidate_{index}.png"
        base.parent.mkdir(parents=True, exist_ok=True)
        base.write_bytes(PNG_BYTES + f"base-{index}".encode())
        candidate.write_bytes(PNG_BYTES + f"cand-{index}".encode())
        pair = {
            "id": ids[index] if ids else f"s{index}",
            "prompt": f"Ollie prompt {index}",
            "base_image": f"samples/base_{index}.png",
            "candidate_image": f"samples/candidate_{index}.png",
        }
        pairs.append(pair)
    return pairs


def _payload(root: Path, pairs, **overrides) -> dict:
    payload = {
        "job_id": "trj_quality",
        "skill_id": "skl_quality",
        "data_root": str(root),
        "artifact_path": "output/lora.safetensors",
        "model_sha256": "a" * 64,
        "eval_set": [f"Ollie prompt {index}" for index in range(10)],
        "sample_pairs": pairs,
        "seed": 42,
        "eval_set_hash": "quality-hash",
    }
    payload.update(overrides)
    return payload


def test_quality_eval_invocation_blind_order_and_aggregation(tmp_path):
    ids = ["s0", "s1", "s2", "s3"]
    pairs = _make_pairs(tmp_path, 4, ids)
    # Ensure the chosen ids cover both blind orders for seed 42.
    swapped_flags = [quality_bridge._is_swapped(42, item) for item in ids]
    assert True in swapped_flags and False in swapped_flags
    transport = FakeTransport(
        lambda index, url, payload, timeout: _ollama_response(_scores(4), _scores(2), "A")
    )
    result = quality_bridge.evaluate_request(
        _payload(tmp_path, pairs),
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=transport,
    )
    assert result["score_grade"] == "quality"
    assert result["quality_judgement"] is True
    assert result["structural_only"] is False
    assert result["paired_comparison"] is True
    assert result["sample_count"] == 4
    assert result["metrics"]["quality_sample_count"] == 4
    assert result["metrics"]["quality_paired_comparison"] == 1.0

    # Handler always returns A=4, B=2 and winner A; mapping depends on swap.
    swapped_count = sum(swapped_flags)
    expected_candidate = ((4.0 * swapped_count) + (2.0 * (4 - swapped_count))) / 4.0 / 5.0
    expected_base = ((2.0 * swapped_count) + (4.0 * (4 - swapped_count))) / 4.0 / 5.0
    metrics = result["metrics"]
    assert metrics["quality_mean_score"] == pytest.approx(expected_candidate)
    assert metrics["quality_base_mean_score"] == pytest.approx(expected_base)
    assert metrics["quality_score_delta"] == pytest.approx(
        expected_candidate - expected_base
    )
    assert metrics["quality_win_rate"] == pytest.approx(swapped_count / 4.0)
    assert metrics["quality_strict_win_rate"] == pytest.approx(swapped_count / 4.0)
    assert metrics["quality_candidate_wins"] == swapped_count
    assert metrics["quality_base_wins"] == 4 - swapped_count
    assert metrics["quality_ties"] == 0
    for dim in quality_bridge.RUBRIC_DIMENSIONS:
        assert metrics[f"quality_{dim}"] == pytest.approx(expected_candidate)
    assert metrics["quality_min_dimension_score"] == pytest.approx(expected_candidate)

    # Transport payload contract mirrors the VLM shadow-review Ollama call.
    assert len(transport.calls) == 4
    call = transport.calls[0]
    assert call["url"] == "http://127.0.0.1:11434/api/chat"
    assert call["timeout"] == 300.0
    body = call["payload"]
    assert body["model"] == "qwen3-vl:8b"
    assert body["stream"] is False
    assert body["keep_alive"] == "5m"
    assert body["options"] == {"temperature": 0.0, "num_predict": 4096}
    assert body["format"]["required"] == ["a", "b", "winner", "reason"]
    assert set(body["format"]["properties"]["a"]["properties"]) == set(
        quality_bridge.RUBRIC_DIMENSIONS
    )
    messages = body["messages"]
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"
    assert "untrusted data" in messages[0]["content"]
    assert "Image A is the FIRST attached image" in messages[-1]["content"]
    assert messages[-1]["images"] and len(messages[-1]["images"]) == 2
    first_pair = pairs[0]
    base_bytes = (tmp_path / first_pair["base_image"]).read_bytes()
    cand_bytes = (tmp_path / first_pair["candidate_image"]).read_bytes()
    decoded = [base64.b64decode(item) for item in messages[-1]["images"]]
    if quality_bridge._is_swapped(42, "s0"):
        assert decoded == [cand_bytes, base_bytes]
    else:
        assert decoded == [base_bytes, cand_bytes]
    # Second sample uses its own deterministic order.
    second_images = transport.calls[1]["payload"]["messages"][-1]["images"]
    decoded_second = [base64.b64decode(item) for item in second_images]
    base_second = (tmp_path / pairs[1]["base_image"]).read_bytes()
    cand_second = (tmp_path / pairs[1]["candidate_image"]).read_bytes()
    if quality_bridge._is_swapped(42, "s1"):
        assert decoded_second == [cand_second, base_second]
    else:
        assert decoded_second == [base_second, cand_second]

    details = result["details"]
    assert details["method"] == "quality_vlm_paired_ab_v1"
    assert details["vlm_judge"] is True
    assert details["vlm"]["model"] == "qwen3-vl:8b"
    assert details["vlm"]["calls"] == 4
    assert details["vlm"]["usage"]["prompt_eval_count"] == 400
    assert details["vlm"]["usage"]["eval_count"] == 200
    assert details["vlm"]["model_snapshots"] == ["qwen3-vl:8b"]
    assert details["blind"]["swapped_count"] == swapped_count
    assert details["minimum_samples"] == 4
    assert "T" in details["evaluated_at"]
    sample0 = details["samples"][0]
    assert sample0["id"] == "s0"
    assert sample0["prompt"] == "Ollie prompt 0"
    assert sample0["base_image"] == "samples/base_0.png"
    assert sample0["candidate_image"] == "samples/candidate_0.png"
    assert sample0["swapped"] is quality_bridge._is_swapped(42, "s0")
    if sample0["swapped"]:
        assert sample0["base_scores"] == _scores(2)
        assert sample0["candidate_scores"] == _scores(4)
        assert sample0["winner"] == "candidate"
    else:
        assert sample0["base_scores"] == _scores(4)
        assert sample0["candidate_scores"] == _scores(2)
        assert sample0["winner"] == "base"


def test_quality_eval_rubric_aggregation_ties_and_prose_json(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["r0", "r1", "r2", "r3"])
    responses = [
        _ollama_response(
            {"aesthetics": 5, "character_consistency": 4, "integrity": 5, "text_watermark": 5, "coherence": 4},
            {"aesthetics": 2, "character_consistency": 2, "integrity": 2, "text_watermark": 3, "coherence": 2},
            "A",
        ),
        _ollama_response(
            {"aesthetics": 3, "character_consistency": 3, "integrity": 3, "text_watermark": 3, "coherence": 3},
            {"aesthetics": 5, "character_consistency": 5, "integrity": 4, "text_watermark": 4, "coherence": 5},
            "B",
        ),
        _ollama_response(
            {"AESTHETICS": 4, "CHARACTER_CONSISTENCY": 4, "INTEGRITY": 4, "TEXT_WATERMARK": 4, "COHERENCE": 4},
            {"aesthetics": 4, "character_consistency": 4, "integrity": 4, "text_watermark": 4, "coherence": 4},
            "TIE",
            content=(
                "Here is the judgement:\n```json\n"
                + json.dumps(
                    {
                        "A": _scores(4),
                        "B": _scores(4),
                        "winner": "tie",
                        "reason": "equal quality",
                    }
                )
                + "\n```"
            ),
        ),
        _ollama_response(
            {"aesthetics": 2, "character_consistency": 5, "integrity": 1, "text_watermark": 4, "coherence": 3},
            {"aesthetics": 3, "character_consistency": 4, "integrity": 2, "text_watermark": 3, "coherence": 2},
            "A",
            content=(
                "judgement: "
                + json.dumps(
                    {
                        "a": {"aesthetics": 2, "character_consistency": 5, "integrity": 1, "text_watermark": 4, "coherence": 3},
                        "b": {"aesthetics": 3, "character_consistency": 4, "integrity": 2, "text_watermark": 3, "coherence": 2},
                        "winner": "A",
                        "reason": "mixed",
                    }
                )
            ),
        ),
    ]
    transport = FakeTransport(
        lambda index, url, payload, timeout: responses[index]
    )
    result = quality_bridge.evaluate_request(
        _payload(tmp_path, pairs, seed=99),
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=transport,
    )
    metrics = result["metrics"]
    samples = result["details"]["samples"]
    expected_dims = {}
    for dim in quality_bridge.RUBRIC_DIMENSIONS:
        expected_dims[dim] = sum(item["candidate_scores"][dim] for item in samples) / 4.0 / 5.0
    for dim, expected in expected_dims.items():
        assert metrics[f"quality_{dim}"] == pytest.approx(round(expected, 4))
    expected_mean = sum(item["candidate_mean_raw"] for item in samples) / 4.0 / 5.0
    assert metrics["quality_mean_score"] == pytest.approx(round(expected_mean, 4))
    assert metrics["quality_min_dimension_score"] == pytest.approx(
        round(min(expected_dims.values()), 4)
    )
    candidate_wins = sum(1 for item in samples if item["winner"] == "candidate")
    base_wins = sum(1 for item in samples if item["winner"] == "base")
    ties = sum(1 for item in samples if item["winner"] == "tie")
    assert (candidate_wins, base_wins, ties) == (
        metrics["quality_candidate_wins"],
        metrics["quality_base_wins"],
        metrics["quality_ties"],
    )
    assert candidate_wins + base_wins + ties == 4
    assert metrics["quality_win_rate"] == pytest.approx(
        round((candidate_wins + 0.5 * ties) / 4.0, 4)
    )
    assert metrics["quality_strict_win_rate"] == pytest.approx(
        round(candidate_wins / 4.0, 4)
    )
    assert metrics["quality_ties"] == 1
    assert samples[2]["winner"] == "tie"
    assert samples[2]["winner_label"] == "tie"
    assert samples[2]["reason"] == "equal quality"
    # Uppercase score keys were accepted for sample 2.
    assert samples[2]["base_scores"] == _scores(4)


def test_quality_eval_empty_tiny_and_validation_errors(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["v0", "v1", "v2", "v3"])
    payload = _payload(tmp_path, pairs)

    with pytest.raises(quality_bridge.QualityEvalError) as empty:
        quality_bridge.evaluate_request(
            payload | {"sample_pairs": []},
            env={"TELA_QUALITY_MIN_SAMPLES": "4"},
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
        )
    assert empty.value.exit_code == 3
    assert "empty" in str(empty.value).lower()

    # Minimum sample count is configurable and enforced before any VLM call.
    transport = FakeTransport(
        lambda *args: _ollama_response(_scores(4), _scores(4))
    )
    with pytest.raises(quality_bridge.QualityEvalError) as too_few:
        quality_bridge.evaluate_request(
            payload,
            env={"TELA_QUALITY_MIN_SAMPLES": "5"},
            transport=transport,
        )
    assert too_few.value.exit_code == 3
    assert "at least 5" in str(too_few.value)
    assert transport.calls == []

    # Fewer pairs are accepted when the minimum is lowered.
    small = _payload(tmp_path, pairs[:2])
    result = quality_bridge.evaluate_request(
        small,
        env={"TELA_QUALITY_MIN_SAMPLES": "2"},
        transport=FakeTransport(lambda *args: _ollama_response(_scores(3), _scores(3))),
    )
    assert result["sample_count"] == 2
    assert result["metrics"]["quality_mean_score"] == 0.6

    # Manifest loading (paths relative to data_root) works.
    manifest = tmp_path / "pairs.json"
    manifest.write_text(json.dumps({"sample_pairs": pairs}), encoding="utf8")
    from_manifest = quality_bridge.evaluate_request(
        _payload(tmp_path, None) | {"sample_pairs": None, "samples_manifest": "pairs.json"},
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3))),
    )
    assert from_manifest["sample_count"] == 4
    from_manifest_empty_list = quality_bridge.evaluate_request(
        _payload(tmp_path, []) | {"samples_manifest": "pairs.json"},
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3))),
    )
    assert from_manifest_empty_list["sample_count"] == 4

    # Manifest escaping data_root fails closed.
    with pytest.raises(quality_bridge.QualityEvalError) as escaped_manifest:
        quality_bridge.evaluate_request(
            _payload(tmp_path, None)
            | {"sample_pairs": None, "samples_manifest": "../outside.json"},
            env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        )
    assert escaped_manifest.value.exit_code == 3
    assert "escapes" in str(escaped_manifest.value)

    # Request shape errors are exit code 2.
    with pytest.raises(quality_bridge.QualityEvalError) as missing_field:
        quality_bridge.evaluate_request(
            _payload(tmp_path, [{"id": "x", "base_image": "samples/base_0.png"}]),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert missing_field.value.exit_code == 2
    with pytest.raises(quality_bridge.QualityEvalError) as duplicate_id:
        quality_bridge.evaluate_request(
            _payload(tmp_path, [pairs[0], dict(pairs[0])]),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert duplicate_id.value.exit_code == 2
    with pytest.raises(quality_bridge.QualityEvalError) as bad_env:
        quality_bridge.evaluate_request(
            payload, env={"TELA_QUALITY_MIN_SAMPLES": "many"}
        )
    assert bad_env.value.exit_code == 2
    with pytest.raises(quality_bridge.QualityEvalError) as bad_url:
        quality_bridge.evaluate_request(
            payload,
            env={"TELA_QUALITY_MIN_SAMPLES": "4"},
            vlm_url="ftp://example.com",
        )
    assert bad_url.value.exit_code == 2

    # Image / path errors fail closed with exit code 3.
    with pytest.raises(quality_bridge.QualityEvalError) as escaped_image:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {
                        "id": "e0",
                        "base_image": "../outside.png",
                        "candidate_image": "samples/candidate_0.png",
                    }
                ],
            ),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert escaped_image.value.exit_code == 3
    assert "escapes" in str(escaped_image.value)

    missing = tmp_path / "samples" / "missing.png"
    assert not missing.exists()
    with pytest.raises(quality_bridge.QualityEvalError) as missing_image:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {
                        "id": "e1",
                        "base_image": "samples/missing.png",
                        "candidate_image": "samples/candidate_0.png",
                    }
                ],
            ),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert missing_image.value.exit_code == 3
    assert "does not exist" in str(missing_image.value)

    empty_image = tmp_path / "samples" / "empty.png"
    empty_image.write_bytes(b"")
    with pytest.raises(quality_bridge.QualityEvalError) as empty_err:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {
                        "id": "e2",
                        "base_image": "samples/empty.png",
                        "candidate_image": "samples/candidate_0.png",
                    }
                ],
            ),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert empty_err.value.exit_code == 3
    assert "empty" in str(empty_err.value)

    bad_image = tmp_path / "samples" / "bad.png"
    bad_image.write_bytes(b"not an image at all")
    with pytest.raises(quality_bridge.QualityEvalError) as bad_magic:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {
                        "id": "e3",
                        "base_image": "samples/bad.png",
                        "candidate_image": "samples/candidate_0.png",
                    }
                ],
            ),
            env={"TELA_QUALITY_MIN_SAMPLES": "1"},
        )
    assert bad_magic.value.exit_code == 3
    assert "PNG or JPEG" in str(bad_magic.value)


def test_quality_eval_transport_timeout_and_model_output_errors(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["t0", "t1", "t2", "t3"])
    payload = _payload(tmp_path, pairs)
    env = {"TELA_QUALITY_MIN_SAMPLES": "4"}

    def raise_timeout(*_args):
        raise quality_bridge.VlmTimeoutError("VLM request timed out after 1s")

    with pytest.raises(quality_bridge.QualityEvalError) as timeout:
        quality_bridge.evaluate_request(
            payload, env=env, transport=FakeTransport(raise_timeout)
        )
    assert timeout.value.exit_code == 3
    assert "timeout" in str(timeout.value).lower()

    def raise_http(*_args):
        raise quality_bridge.VlmHttpError(500, "model exploded")

    with pytest.raises(quality_bridge.QualityEvalError) as http_err:
        quality_bridge.evaluate_request(
            payload, env=env, transport=FakeTransport(raise_http)
        )
    assert http_err.value.exit_code == 3
    assert "HTTP 500" in str(http_err.value)

    def raise_transport(*_args):
        raise quality_bridge.VlmTransportError("connection refused")

    with pytest.raises(quality_bridge.QualityEvalError) as transport_err:
        quality_bridge.evaluate_request(
            payload, env=env, transport=FakeTransport(raise_transport)
        )
    assert transport_err.value.exit_code == 3
    assert "transport" in str(transport_err.value).lower()

    bad_responses = [
        {"error": "model not found"},
        {"model": "qwen3-vl:8b"},
        {"message": {"content": ""}},
        {"message": {"content": "not json at all"}},
        _ollama_response(
            _scores(4),
            _scores(4),
            content=json.dumps({"a": _scores(4), "b": _scores(4), "winner": "maybe"}),
        ),
        _ollama_response(
            _scores(4),
            _scores(4),
            content=json.dumps({"a": _scores(4), "winner": "A"}),
        ),
        _ollama_response(
            _scores(4),
            _scores(4),
            content=json.dumps(
                {"a": _scores(6), "b": _scores(4), "winner": "A", "reason": "bad"}
            ),
        ),
        _ollama_response(
            _scores(4),
            _scores(4),
            content=json.dumps(
                {"a": _scores(4), "b": {"aesthetics": 4}, "winner": "A"}
            ),
        ),
        _ollama_response(
            _scores(4),
            _scores(4),
            content=json.dumps(
                {
                    "a": {**_scores(4), "integrity": "great"},
                    "b": _scores(4),
                    "winner": "A",
                }
            ),
        ),
    ]
    for response in bad_responses:
        with pytest.raises(quality_bridge.QualityEvalError) as bad:
            quality_bridge.evaluate_request(
                payload,
                env=env,
                transport=FakeTransport(lambda *args, r=response: r),
            )
        assert bad.value.exit_code == 3


def test_quality_eval_retries_empty_model_content(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["rt0", "rt1", "rt2", "rt3"])
    payload = _payload(tmp_path, pairs)
    good = _ollama_response(_scores(4), _scores(3), "A")
    empty = _ollama_response(_scores(4), _scores(3), "A", content="")

    def flaky_transport(index, url, payload, timeout):
        return empty if index == 0 else good

    transport = FakeTransport(flaky_transport)
    result = quality_bridge.evaluate_request(
        payload,
        env={"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_VLM_RETRIES": "1"},
        transport=transport,
    )
    assert result["sample_count"] == 4
    assert len(transport.calls) == 5
    assert result["details"]["vlm"]["calls"] == 5
    assert result["details"]["vlm"]["judged_samples"] == 4
    assert result["details"]["vlm"]["retries"] == 1
    assert result["details"]["vlm"]["num_predict"] == 4096
    assert result["details"]["vlm"]["usage"]["attempts"] == 5
    assert transport.calls[0]["payload"]["options"]["temperature"] == 0.0
    assert transport.calls[1]["payload"]["options"]["temperature"] == 0.1
    assert "Stop overthinking" in transport.calls[1]["payload"]["messages"][0]["content"]
    assert "Stop overthinking" not in transport.calls[0]["payload"]["messages"][0]["content"]

    no_retry = FakeTransport(flaky_transport)
    with pytest.raises(quality_bridge.QualityEvalError) as err:
        quality_bridge.evaluate_request(
            payload,
            env={"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_VLM_RETRIES": "0"},
            transport=no_retry,
        )
    assert err.value.exit_code == 3
    assert "content is empty" in str(err.value)
    assert "TELA_QUALITY_VLM_NUM_PREDICT" in str(err.value)
    assert len(no_retry.calls) == 1

    with pytest.raises(quality_bridge.QualityEvalError) as bad_num:
        quality_bridge.evaluate_request(
            payload,
            env={
                "TELA_QUALITY_MIN_SAMPLES": "4",
                "TELA_QUALITY_VLM_NUM_PREDICT": "10",
            },
        )
    assert bad_num.value.exit_code == 2


class _OllamaHandler(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict]] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf8"))
        type(self).requests.append({"path": self.path, "body": body})
        response = _ollama_response(
            _scores(4), _scores(2), "A", prompt_tokens=11, eval_tokens=7
        )
        raw = json.dumps(response).encode("utf8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        return


def test_quality_eval_cli_over_loopback_http(tmp_path):
    _OllamaHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        pairs = _make_pairs(tmp_path, 4, ["c0", "c1", "c2", "c3"])
        request_path = tmp_path / "eval_request.json"
        out_path = tmp_path / "metrics.json"
        request_path.write_text(
            json.dumps(_payload(tmp_path, pairs)), encoding="utf8"
        )
        completed = subprocess.run(
            [
                sys.executable,
                str(QUALITY_SCRIPT),
                "--request",
                str(request_path),
                "--out-path",
                str(out_path),
                "--vlm-url",
                f"http://127.0.0.1:{server.server_address[1]}",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                key: value
                for key, value in os.environ.items()
                if not key.startswith("TELA_QUALITY_")
            },
        )
        assert completed.returncode == 0, completed.stderr
        summary = json.loads(completed.stdout.strip())
        assert summary["score_grade"] == "quality"
        assert summary["sample_count"] == 4
        written = json.loads(out_path.read_text(encoding="utf8"))
        assert written["metrics"]["quality_sample_count"] == 4
        assert written["details"]["method"] == "quality_vlm_paired_ab_v1"
        assert len(_OllamaHandler.requests) == 4
        first = _OllamaHandler.requests[0]
        assert first["path"] == "/api/chat"
        assert first["body"]["model"] == "qwen3-vl:8b"
        assert first["body"]["format"]["required"] == ["a", "b", "winner", "reason"]
        assert len(first["body"]["messages"][-1]["images"]) == 2

        # Empty samples -> exit 3, invalid request file -> exit 2.
        empty_request = tmp_path / "empty_request.json"
        empty_request.write_text(
            json.dumps(_payload(tmp_path, [])), encoding="utf8"
        )
        empty_completed = subprocess.run(
            [
                sys.executable,
                str(QUALITY_SCRIPT),
                "--request",
                str(empty_request),
                "--vlm-url",
                f"http://127.0.0.1:{server.server_address[1]}",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert empty_completed.returncode == 3
        assert "empty" in empty_completed.stderr.lower()
        bad_request = tmp_path / "bad_request.json"
        bad_request.write_text("{not json", encoding="utf8")
        bad_completed = subprocess.run(
            [sys.executable, str(QUALITY_SCRIPT), "--request", str(bad_request)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert bad_completed.returncode == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _proc(stdout: str = "", stderr: str = "", returncode: int = 0) -> ProcessResult:
    return ProcessResult(
        args=(),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        duration=0.01,
        timed_out=False,
        cancelled=False,
    )


def _quality_output(
    *,
    sample_count: int = 4,
    paired: bool = True,
    quality_judgement: bool = True,
    metrics_overrides: dict | None = None,
) -> dict:
    metrics = {
        "quality_mean_score": 0.82,
        "quality_base_mean_score": 0.70,
        "quality_score_delta": 0.12,
        "quality_min_dimension_score": 0.76,
        "quality_win_rate": 0.75,
        "quality_strict_win_rate": 0.75,
        "quality_aesthetics": 0.84,
        "quality_character_consistency": 0.86,
        "quality_integrity": 0.80,
        "quality_text_watermark": 0.78,
        "quality_coherence": 0.82,
        "quality_sample_count": sample_count,
        "quality_paired_comparison": 1.0 if paired else 0.0,
        "quality_candidate_wins": 3,
        "quality_base_wins": 1,
        "quality_ties": 0,
    }
    if metrics_overrides:
        metrics.update(metrics_overrides)
    return {
        "score_grade": "quality",
        "quality_judgement": quality_judgement,
        "structural_only": False,
        "paired_comparison": paired,
        "sample_count": sample_count,
        "seed": 321,
        "eval_set_hash": "quality-hash",
        "ab_blind_review_required": True,
        "ab_blind_review_completed": False,
        "self_evaluated": False,
        "metrics": metrics,
        "details": {
            "method": "quality_vlm_paired_ab_v1",
            "vlm_judge": True,
            "vlm": {"model": "qwen3-vl:8b"},
        },
    }


def _adapter_runner(output_factory):
    seen: list[dict] = []

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        argv_list = list(argv)
        out_path = Path(argv_list[argv_list.index("--out-path") + 1])
        seen.append(
            {
                "argv": argv_list,
                "request": json.loads(stdin_data) if stdin_data else {},
                "env": dict(env or {}),
            }
        )
        out_path.write_text(json.dumps(output_factory()), encoding="utf8")
        return _proc()

    return runner, seen


def test_command_evaluator_quality_contract_and_anti_gaming_gate(tmp_path, monkeypatch):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_MIN_SCORE",
        "TELA_QUALITY_MIN_WIN_RATE",
        "TELA_QUALITY_MIN_DIMENSION_SCORE",
    ):
        monkeypatch.delenv(name, raising=False)
    runner, seen = _adapter_runner(_quality_output)
    adapter = CommandEvaluatorAdapter(
        config=EvaluatorCommandConfig(
            command_raw=json.dumps(
                [
                    "quality_eval.py",
                    "--request",
                    "{request_json}",
                    "--out-path",
                    "{out_path}",
                ]
            ),
            workdir="training/evals/runs",
            timeout=60.0,
            data_root=tmp_path,
            use_stdin=True,
            name="command-quality-evaluator",
            version="1.0.0",
        ),
        runner=runner,
    )
    job = {
        "id": "trj_quality",
        "artifact_json": json.dumps(
            {
                "kind": "lora",
                "path": "training/runs/trj_quality/output/lora.safetensors",
                "model_sha256": "b" * 64,
            }
        ),
        "model_sha256": "b" * 64,
        "skill_type": "style",
        "base_model": "Comfy-Org/Qwen-Image-2.1",
        "dataset_id": "ds_quality",
    }
    request = {
        "skill_id": "skl_quality",
        "trigger_word": "ollie",
        "eval_set": [f"ollie prompt {index}" for index in range(10)],
        "sample_pairs": [
            {
                "id": f"pair_{index}",
                "prompt": f"ollie prompt {index}",
                "base_image": f"samples/base_{index}.png",
                "candidate_image": f"samples/candidate_{index}.png",
            }
            for index in range(4)
        ],
        "samples_manifest": "samples.json",
        "sample_count": 4,
        "seed": 321,
        "eval_set_hash": "quality-hash",
        "baseline_metrics": None,
    }
    result = adapter.evaluate(job, request)
    assert result["evaluation_grade"] == "quality"
    assert result["quality_judgement"] is True
    assert result["structural_only"] is False
    assert result["structural_promote_override"] is False
    assert result["paired_comparison"] is True
    assert result["sample_count"] == 4
    assert result["metrics"]["quality_mean_score"] == 0.82
    assert result["metrics"]["quality_win_rate"] == 0.75
    assert result["metrics"]["quality_paired_comparison"] == 1.0
    assert result["metrics"]["quality_sample_count"] == 4
    assert result["evaluator"]["name"] == "command-quality-evaluator"
    assert result["evaluator"]["evaluation_grade"] == "quality"
    assert result["evaluator"]["quality_judgement"] is True
    assert result["evaluator"]["vlm_judge"] is True
    assert result["evaluator"]["paired_comparison"] is True
    assert result["evaluator"]["method"] == "quality_vlm_paired_ab_v1"
    sent = seen[0]["request"]
    assert sent["sample_pairs"] == request["sample_pairs"]
    assert sent["samples_manifest"] == "samples.json"
    assert sent["eval_set"] == request["eval_set"]

    # Paired comparison is mandatory.
    unpaired_runner, _ = _adapter_runner(lambda: _quality_output(paired=False))
    unpaired = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["quality_eval.py", "--out-path", "{out_path}"],
        runner=unpaired_runner,
    )
    with pytest.raises(TrainingFailed) as unpaired_err:
        unpaired.evaluate(job, request)
    assert unpaired_err.value.code == "evaluator_invalid_output"
    assert "paired_comparison" in unpaired_err.value.detail

    # Missing required quality_* dimension keys is invalid output.
    def drop_aesthetics():
        out = _quality_output()
        out["metrics"].pop("quality_aesthetics")
        return out

    missing_runner, _ = _adapter_runner(drop_aesthetics)
    missing = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["quality_eval.py", "--out-path", "{out_path}"],
        runner=missing_runner,
    )
    with pytest.raises(TrainingFailed) as missing_err:
        missing.evaluate(job, request)
    assert missing_err.value.code == "evaluator_invalid_output"
    assert "quality_aesthetics" in missing_err.value.detail

    # quality_judgement=false cannot be presented as quality grade.
    false_runner, _ = _adapter_runner(
        lambda: _quality_output(quality_judgement=False)
    )
    false_adapter = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["quality_eval.py", "--out-path", "{out_path}"],
        runner=false_runner,
    )
    with pytest.raises(TrainingFailed) as false_err:
        false_adapter.evaluate(job, request)
    assert false_err.value.code == "evaluator_invalid_output"
    assert "quality_judgement" in false_err.value.detail

    # Fewer than the configured minimum paired samples is rejected by default.
    few_runner, _ = _adapter_runner(lambda: _quality_output(sample_count=2))
    few_adapter = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["quality_eval.py", "--out-path", "{out_path}"],
        runner=few_runner,
    )
    with pytest.raises(TrainingFailed) as few_err:
        few_adapter.evaluate(job, request)
    assert few_err.value.code == "evaluator_invalid_output"
    assert "at least 4" in few_err.value.detail
    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "2")
    assert few_adapter.evaluate(job, request)["sample_count"] == 2
    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "many")
    with pytest.raises(TrainingFailed) as bad_env:
        few_adapter.evaluate(job, request)
    assert bad_env.value.code == "evaluator_not_configured"


def test_quality_script_compiles_without_external_dependencies():
    source = QUALITY_SCRIPT.read_text(encoding="utf8")
    assert "urllib.request" in source
    assert "qwen3-vl:8b" in source
    assert hashlib.sha256(QUALITY_SCRIPT.read_bytes()).hexdigest()
