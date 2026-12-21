"""Tests for the paired A/B VLM quality evaluator bridge and adapter contract.

Covers ``scripts/adapters/training_eval_quality.py`` with a fake VLM HTTP
transport (invocation payload, blind A/B order, bidirectional order check,
parsing, rubric aggregation, provenance, duplicate-image rejection,
error/timeout/empty-sample fail-closed behaviour), a loopback ``/api/chat``
server smoke through the real CLI, and the ``CommandEvaluatorAdapter``
anti-gaming gate (quality grade key contract, paired comparison, minimum
sample count, metrics consistency, provenance binding, legacy-grade block).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import threading
import zlib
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


def _write_png(
    path: Path,
    *,
    width: int = 32,
    height: int = 32,
    pattern: str = "left",
    metadata: str | None = None,
    compression: int = 6,
) -> Path:
    rows: list[bytes] = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            if pattern == "left":
                color = (255, 255, 255) if x < width // 2 else (0, 0, 0)
            elif pattern == "top":
                color = (255, 255, 255) if y < height // 2 else (0, 0, 0)
            elif pattern == "diag":
                color = (255, 255, 255) if x > y else (0, 0, 0)
            else:
                color = (
                    (255, 255, 255)
                    if ((x // 4 + y // 4) % 2 == 0)
                    else (0, 0, 0)
                )
            row.extend(color)
        rows.append(bytes(row))

    def chunk(chunk_type: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + chunk_type
            + payload
            + struct.pack(">I", zlib.crc32(chunk_type + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    if metadata:
        parts.append(chunk(b"tEXt", b"Comment\x00" + metadata.encode()))
    parts.append(chunk(b"IDAT", zlib.compress(b"".join(rows), compression)))
    parts.append(chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(parts))
    return path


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


def _write_server_manifest(
    root: Path,
    job_id: str = "trj_quality",
    artifact_sha256: str = "a" * 64,
    count: int = 4,
) -> dict:
    canonical = root / "training" / "jobs" / job_id / "quality_samples"
    canonical.mkdir(parents=True, exist_ok=True)
    samples = []
    image_shas = []
    for index in range(count):
        base = canonical / f"base_{index}.png"
        candidate = canonical / f"candidate_{index}.png"
        base.write_bytes(PNG_BYTES + f"server-base-{index}".encode())
        candidate.write_bytes(PNG_BYTES + f"server-cand-{index}".encode())
        base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
        candidate_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
        sample_id = f"pair_{index}"
        samples.append(
            {
                "id": sample_id,
                "prompt": f"Ollie server prompt {index}",
                "base_image": f"training/jobs/{job_id}/quality_samples/base_{index}.png",
                "candidate_image": f"training/jobs/{job_id}/quality_samples/candidate_{index}.png",
                "base_sha256": base_sha,
                "candidate_sha256": candidate_sha,
            }
        )
        image_shas.append(
            {
                "id": sample_id,
                "base_image_sha256": base_sha,
                "candidate_image_sha256": candidate_sha,
            }
        )
    document = {
        "source": "server_sampled",
        "job_id": job_id,
        "artifact_sha256": artifact_sha256,
        "sampler": "test-sampler",
        "samples": samples,
    }
    manifest_path = canonical / "manifest.json"
    manifest_bytes = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(
        "utf8"
    )
    manifest_path.write_bytes(manifest_bytes)
    return {
        "manifest_path": manifest_path,
        "manifest_rel": manifest_path.relative_to(root).as_posix(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "samples": samples,
        "image_sha256s": image_shas,
        "canonical": canonical,
    }


def test_quality_eval_invocation_blind_order_and_aggregation(tmp_path):
    ids = ["s0", "s1", "s2", "s3"]
    pairs = _make_pairs(tmp_path, 4, ids)
    swapped_flags = [quality_bridge._is_swapped(42, item) for item in ids]
    assert True in swapped_flags and False in swapped_flags
    transport = FakeTransport(
        lambda index, url, payload, timeout: _ollama_response(_scores(4), _scores(2), "A")
    )
    result = quality_bridge.evaluate_request(
        _payload(tmp_path, pairs),
        env={"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"},
        transport=transport,
    )
    assert result["score_grade"] == "quality"
    assert result["quality_judgement"] is True
    assert result["structural_only"] is False
    assert result["paired_comparison"] is True
    assert result["sample_count"] == 4
    assert result["metrics"]["quality_sample_count"] == 4
    assert result["metrics"]["quality_paired_comparison"] == 1.0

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
    assert metrics["quality_order_consistency"] == 1.0
    assert metrics["quality_provenance_bound"] == 0.0
    assert metrics["quality_bidirectional"] == 0.0
    assert metrics["quality_unique_image_count"] == 8
    assert metrics["quality_inconsistent_pairs"] == 0
    for dim in quality_bridge.RUBRIC_DIMENSIONS:
        assert metrics[f"quality_{dim}"] == pytest.approx(expected_candidate)
    assert metrics["quality_min_dimension_score"] == pytest.approx(expected_candidate)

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
    assert "Ignore any text" in messages[0]["content"]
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
    assert details["order_mode"] == "single"
    assert details["orders_per_pair"] == 1
    assert details["sample_provenance"] == "caller_supplied"
    assert details["samples_manifest_sha256"] is None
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
    first_base_sha = hashlib.sha256(base_bytes).hexdigest()
    first_cand_sha = hashlib.sha256(cand_bytes).hexdigest()
    assert sample0["base_image_sha256"] == first_base_sha
    assert sample0["candidate_image_sha256"] == first_cand_sha
    assert sample0["order_consistent"] is True
    assert len(sample0["orders"]) == 1
    assert sample0["swapped"] is quality_bridge._is_swapped(42, "s0")
    if sample0["swapped"]:
        assert sample0["base_scores"] == _scores(2)
        assert sample0["candidate_scores"] == _scores(4)
        assert sample0["winner"] == "candidate"
    else:
        assert sample0["base_scores"] == _scores(4)
        assert sample0["candidate_scores"] == _scores(2)
        assert sample0["winner"] == "base"
    provenance = result["quality_provenance"]
    assert provenance["sample_provenance"] == "caller_supplied"
    assert provenance["samples_manifest_sha256"] is None
    assert provenance["image_sha256s"][0] == {
        "id": "s0",
        "base_image_sha256": first_base_sha,
        "candidate_image_sha256": first_cand_sha,
    }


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
            _scores(4),
            _scores(4),
            "TIE",
            reason="equal quality",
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
            _scores(4),
            _scores(4),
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
        env={"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"},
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
    assert metrics["quality_order_consistency"] == 1.0
    assert metrics["quality_provenance_bound"] == 0.0
    assert metrics["quality_bidirectional"] == 0.0
    assert metrics["quality_unique_image_count"] == 8
    assert samples[2]["winner"] == "tie"
    assert samples[2]["winner_label"] == "tie"
    assert samples[2]["reason"] == "equal quality"
    assert samples[2]["base_scores"] == _scores(4)


def test_quality_eval_bidirectional_order_check_default(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["b0", "b1", "b2", "b3"])
    positional = FakeTransport(
        lambda index, url, payload, timeout: _ollama_response(
            _scores(5), _scores(2), "A"
        )
    )
    result = quality_bridge.evaluate_request(
        _payload(tmp_path, pairs),
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=positional,
    )
    assert len(positional.calls) == 8
    # Each pair is called in both orders with the two images swapped.
    for pair_index in range(4):
        forward = positional.calls[pair_index * 2]["payload"]["messages"][-1]["images"]
        reverse = positional.calls[pair_index * 2 + 1]["payload"]["messages"][-1]["images"]
        assert forward[0] == reverse[1]
        assert forward[1] == reverse[0]
    metrics = result["metrics"]
    assert result["details"]["order_mode"] == "bidirectional"
    assert result["details"]["orders_per_pair"] == 2
    assert result["details"]["minimum_samples"] == 4
    assert metrics["quality_bidirectional"] == 1.0
    assert metrics["quality_order_consistency"] == 0.0
    assert metrics["quality_inconsistent_pairs"] == 4
    assert metrics["quality_candidate_wins"] == 0
    assert metrics["quality_base_wins"] == 0
    assert metrics["quality_ties"] == 4
    assert metrics["quality_win_rate"] == 0.5
    assert metrics["quality_strict_win_rate"] == 0.0
    # Position bias cancels out in the averaged scores (5 and 2 -> 3.5 / 5).
    assert metrics["quality_mean_score"] == pytest.approx(0.7)
    assert metrics["quality_base_mean_score"] == pytest.approx(0.7)
    assert metrics["quality_score_delta"] == pytest.approx(0.0)
    for dim in quality_bridge.RUBRIC_DIMENSIONS:
        assert metrics[f"quality_{dim}"] == pytest.approx(0.7)
    for sample in result["details"]["samples"]:
        assert sample["order_consistent"] is False
        assert sample["winner"] == "tie"
        assert len(sample["orders"]) == 2
        assert sample["orders"][0]["candidate_is_a"] is not sample["orders"][1]["candidate_is_a"]

    def consistent_transport(index, url, payload, timeout):
        winner = "A" if index % 2 == 0 else "B"
        return _ollama_response(_scores(4), _scores(3), winner)

    consistent = quality_bridge.evaluate_request(
        _payload(tmp_path, pairs),
        env={"TELA_QUALITY_MIN_SAMPLES": "4"},
        transport=FakeTransport(consistent_transport),
    )
    assert consistent["metrics"]["quality_order_consistency"] == 1.0
    assert consistent["metrics"]["quality_inconsistent_pairs"] == 0
    assert consistent["metrics"]["quality_candidate_wins"] + consistent["metrics"]["quality_base_wins"] == 4
    for sample in consistent["details"]["samples"]:
        assert sample["order_consistent"] is True
        assert sample["winner_orders"][0] == sample["winner_orders"][1]


def test_quality_eval_empty_duplicate_and_validation_errors(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["v0", "v1", "v2", "v3"])
    payload = _payload(tmp_path, pairs)
    env = {"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"}

    with pytest.raises(quality_bridge.QualityEvalError) as empty:
        quality_bridge.evaluate_request(
            payload | {"sample_pairs": []},
            env=env,
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
        )
    assert empty.value.exit_code == 3
    assert "empty" in str(empty.value).lower()

    transport = FakeTransport(
        lambda *args: _ollama_response(_scores(4), _scores(4))
    )
    with pytest.raises(quality_bridge.QualityEvalError) as too_few:
        quality_bridge.evaluate_request(
            payload,
            env={"TELA_QUALITY_MIN_SAMPLES": "5", "TELA_QUALITY_BIDIRECTIONAL": "0"},
            transport=transport,
        )
    assert too_few.value.exit_code == 3
    assert "at least 5" in str(too_few.value)
    assert transport.calls == []

    small = _payload(tmp_path, pairs[:2])
    result = quality_bridge.evaluate_request(
        small,
        env={"TELA_QUALITY_MIN_SAMPLES": "2", "TELA_QUALITY_BIDIRECTIONAL": "0"},
        transport=FakeTransport(lambda *args: _ollama_response(_scores(3), _scores(3))),
    )
    assert result["sample_count"] == 2
    assert result["metrics"]["quality_mean_score"] == 0.6
    assert result["metrics"]["quality_unique_image_count"] == 4

    manifest = tmp_path / "pairs.json"
    manifest.write_text(json.dumps({"sample_pairs": pairs}), encoding="utf8")
    from_manifest = quality_bridge.evaluate_request(
        _payload(tmp_path, None) | {"sample_pairs": None, "samples_manifest": "pairs.json"},
        env=env,
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3))),
    )
    assert from_manifest["sample_count"] == 4
    assert from_manifest["details"]["sample_provenance"] == "caller_supplied"
    assert from_manifest["details"]["samples_manifest_sha256"] == hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()
    from_manifest_empty_list = quality_bridge.evaluate_request(
        _payload(tmp_path, []) | {"samples_manifest": "pairs.json"},
        env=env,
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3))),
    )
    assert from_manifest_empty_list["sample_count"] == 4

    with pytest.raises(quality_bridge.QualityEvalError) as escaped_manifest:
        quality_bridge.evaluate_request(
            _payload(tmp_path, None)
            | {"sample_pairs": None, "samples_manifest": "../outside.json"},
            env=env,
        )
    assert escaped_manifest.value.exit_code == 3
    assert "escapes" in str(escaped_manifest.value)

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
            env=env,
            vlm_url="ftp://example.com",
        )
    assert bad_url.value.exit_code == 2

    # Non-loopback HTTP is rejected unless explicitly allowed; https is allowed.
    with pytest.raises(quality_bridge.QualityEvalError) as remote_http:
        quality_bridge.evaluate_request(
            payload,
            env=env,
            vlm_url="http://vlm.example.test:11434",
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
        )
    assert remote_http.value.exit_code == 2
    assert "TELA_QUALITY_VLM_ALLOW_REMOTE" in str(remote_http.value)
    remote_allowed = quality_bridge.evaluate_request(
        payload,
        env={**env, "TELA_QUALITY_VLM_ALLOW_REMOTE": "1"},
        vlm_url="http://vlm.example.test:11434",
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
    )
    assert remote_allowed["sample_count"] == 4
    remote_https = quality_bridge.evaluate_request(
        payload,
        env=env,
        vlm_url="https://vlm.example.test",
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
    )
    assert remote_https["sample_count"] == 4

    # P0-1: identical base/candidate image bytes and duplicate image content.
    same = _payload(
        tmp_path,
        [
            {
                "id": "same0",
                "base_image": "samples/base_0.png",
                "candidate_image": "samples/base_0.png",
            }
        ],
    )
    with pytest.raises(quality_bridge.QualityEvalError) as identical:
        quality_bridge.evaluate_request(
            same,
            env={"TELA_QUALITY_MIN_SAMPLES": "1", "TELA_QUALITY_BIDIRECTIONAL": "0"},
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
        )
    assert identical.value.exit_code == 3
    assert "identical" in str(identical.value)

    duplicated = _payload(
        tmp_path,
        [
            pairs[0],
            {
                "id": "dup0",
                "base_image": "samples/base_0.png",
                "candidate_image": "samples/candidate_1.png",
            },
        ],
    )
    with pytest.raises(quality_bridge.QualityEvalError) as duplicate_content:
        quality_bridge.evaluate_request(
            duplicated,
            env={"TELA_QUALITY_MIN_SAMPLES": "1", "TELA_QUALITY_BIDIRECTIONAL": "0"},
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(4))),
        )
    assert duplicate_content.value.exit_code == 3
    assert "duplicate image content" in str(duplicate_content.value)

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


def test_quality_eval_provenance_server_manifest_and_caller(tmp_path):
    env = {"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"}
    caller_pairs = _make_pairs(tmp_path, 4, ["p0", "p1", "p2", "p3"])
    transport = FakeTransport(
        lambda *args: _ollama_response(_scores(4), _scores(3), "A")
    )
    caller = quality_bridge.evaluate_request(
        _payload(tmp_path, caller_pairs),
        env=env,
        transport=transport,
    )
    assert caller["metrics"]["quality_provenance_bound"] == 0.0
    assert caller["details"]["sample_provenance"] == "caller_supplied"
    assert caller["quality_provenance"]["samples_manifest_sha256"] is None

    # Canonical server manifest under training/jobs/<job_id>/quality_samples.
    server_root = tmp_path / "server"
    server_root.mkdir()
    server = _write_server_manifest(server_root)
    server_payload = {
        "job_id": "trj_quality",
        "data_root": str(server_root),
        "model_sha256": "a" * 64,
        "artifact_path": "training/jobs/trj_quality/quality_samples/manifest.json",
        "sample_pairs": None,
        "samples_manifest": server["manifest_rel"],
        "seed": 42,
        "eval_set_hash": "quality-hash",
    }
    server_result = quality_bridge.evaluate_request(
        server_payload,
        env=env,
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3), "A")),
    )
    assert server_result["metrics"]["quality_provenance_bound"] == 1.0
    assert server_result["metrics"]["quality_unique_image_count"] == 8
    assert server_result["details"]["sample_provenance"] == "job_artifacts"
    assert server_result["details"]["samples_manifest_sha256"] == server["manifest_sha256"]
    assert server_result["details"]["manifest_claim_ignored"] is False
    assert server_result["quality_provenance"]["image_sha256s"] == server["image_sha256s"]
    assert server_result["details"]["samples"][0]["base_image_sha256"] == server["samples"][0]["base_sha256"]

    # A manifest claiming server_sampled outside the canonical job directory is
    # treated as caller_supplied (claim ignored) and cannot satisfy the gate.
    claimed_root = tmp_path / "claimed"
    claimed_root.mkdir()
    claimed_pairs = _make_pairs(claimed_root, 4, ["c0", "c1", "c2", "c3"])
    claimed_manifest = claimed_root / "manifest.json"
    claimed_manifest.write_text(
        json.dumps(
            {
                "source": "server_sampled",
                "job_id": "trj_quality",
                "artifact_sha256": "a" * 64,
                "samples": claimed_pairs,
            }
        ),
        encoding="utf8",
    )
    claimed = quality_bridge.evaluate_request(
        _payload(claimed_root, None)
        | {"sample_pairs": None, "samples_manifest": "manifest.json"},
        env=env,
        transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3), "A")),
    )
    assert claimed["metrics"]["quality_provenance_bound"] == 0.0
    assert claimed["details"]["sample_provenance"] == "caller_supplied"
    assert claimed["details"]["manifest_claim_ignored"] is True

    # Wrong artifact sha in a canonical server manifest fails closed.
    bad_artifact_root = tmp_path / "bad-artifact"
    bad_artifact_root.mkdir()
    bad_artifact = _write_server_manifest(bad_artifact_root, artifact_sha256="b" * 64)
    with pytest.raises(quality_bridge.QualityEvalError) as artifact_err:
        quality_bridge.evaluate_request(
            {
                **server_payload,
                "data_root": str(bad_artifact_root),
                "samples_manifest": bad_artifact["manifest_rel"],
            },
            env=env,
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3), "A")),
        )
    assert artifact_err.value.exit_code == 3
    assert "artifact_sha256" in str(artifact_err.value)

    # Wrong image sha in a canonical server manifest fails closed.
    bad_sha_root = tmp_path / "bad-sha"
    bad_sha_root.mkdir()
    bad_sha = _write_server_manifest(bad_sha_root)
    manifest_doc = json.loads(bad_sha["manifest_path"].read_text(encoding="utf8"))
    manifest_doc["samples"][0]["candidate_sha256"] = "0" * 64
    bad_sha["manifest_path"].write_text(json.dumps(manifest_doc), encoding="utf8")
    with pytest.raises(quality_bridge.QualityEvalError) as sha_err:
        quality_bridge.evaluate_request(
            {
                **server_payload,
                "data_root": str(bad_sha_root),
                "samples_manifest": bad_sha["manifest_rel"],
            },
            env=env,
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3), "A")),
        )
    assert sha_err.value.exit_code == 3
    assert "sha256" in str(sha_err.value)

    # Server manifest image escaping the job quality_samples directory fails closed.
    escape_root = tmp_path / "escape"
    escape_root.mkdir()
    escape = _write_server_manifest(escape_root)
    outside = escape_root / "outside.png"
    outside.write_bytes(PNG_BYTES + b"outside")
    manifest_doc = json.loads(escape["manifest_path"].read_text(encoding="utf8"))
    manifest_doc["samples"][0]["candidate_image"] = "outside.png"
    manifest_doc["samples"][0]["candidate_sha256"] = hashlib.sha256(
        outside.read_bytes()
    ).hexdigest()
    escape["manifest_path"].write_text(json.dumps(manifest_doc), encoding="utf8")
    with pytest.raises(quality_bridge.QualityEvalError) as escape_err:
        quality_bridge.evaluate_request(
            {
                **server_payload,
                "data_root": str(escape_root),
                "samples_manifest": escape["manifest_rel"],
            },
            env=env,
            transport=FakeTransport(lambda *args: _ollama_response(_scores(4), _scores(3), "A")),
        )
    assert escape_err.value.exit_code == 3
    assert "escapes" in str(escape_err.value)


def test_quality_eval_transport_timeout_and_model_output_errors(tmp_path):
    pairs = _make_pairs(tmp_path, 4, ["t0", "t1", "t2", "t3"])
    payload = _payload(tmp_path, pairs)
    env = {"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"}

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
    env = {"TELA_QUALITY_MIN_SAMPLES": "4", "TELA_QUALITY_BIDIRECTIONAL": "0"}

    def flaky_transport(index, url, payload, timeout):
        return empty if index == 0 else good

    transport = FakeTransport(flaky_transport)
    result = quality_bridge.evaluate_request(
        payload, env={**env, "TELA_QUALITY_VLM_RETRIES": "1"}, transport=transport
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
            payload, env={**env, "TELA_QUALITY_VLM_RETRIES": "0"}, transport=no_retry
        )
    assert err.value.exit_code == 3
    assert "content is empty" in str(err.value)
    assert "TELA_QUALITY_VLM_NUM_PREDICT" in str(err.value)
    assert len(no_retry.calls) == 1

    with pytest.raises(quality_bridge.QualityEvalError) as bad_num:
        quality_bridge.evaluate_request(
            payload,
            env={**env, "TELA_QUALITY_VLM_NUM_PREDICT": "10"},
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
        assert summary["evaluation_grade"] == "quality"
        assert summary["paired_comparison"] is True
        assert summary["sample_count"] == 4
        assert "quality_provenance" in summary
        written = json.loads(out_path.read_text(encoding="utf8"))
        assert written["metrics"]["quality_sample_count"] == 4
        assert written["metrics"]["quality_bidirectional"] == 1.0
        assert written["details"]["method"] == "quality_vlm_paired_ab_v1"
        assert written["details"]["order_mode"] == "bidirectional"
        # Default bidirectional: 2 calls per pair.
        assert len(_OllamaHandler.requests) == 8
        first = _OllamaHandler.requests[0]
        assert first["path"] == "/api/chat"
        assert first["body"]["model"] == "qwen3-vl:8b"
        assert first["body"]["format"]["required"] == ["a", "b", "winner", "reason"]
        assert len(first["body"]["messages"][-1]["images"]) == 2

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


def _image_shas_for_request(pairs: list[dict], root: Path) -> list[dict]:
    result = []
    for index, pair in enumerate(pairs):
        base = (root / pair["base_image"]).read_bytes()
        cand = (root / pair["candidate_image"]).read_bytes()
        result.append(
            {
                "id": pair.get("id") or f"pair_{index + 1:03d}",
                "base_image_sha256": hashlib.sha256(base).hexdigest(),
                "candidate_image_sha256": hashlib.sha256(cand).hexdigest(),
            }
        )
    return result


def _quality_output(
    *,
    sample_count: int = 4,
    paired: bool = True,
    quality_judgement: bool = True,
    sample_provenance: str = "caller_supplied",
    provenance_bound: float = 0.0,
    manifest_sha256: str | None = None,
    image_sha256s: list[dict] | None = None,
    candidate_wins: int | None = None,
    base_wins: int | None = None,
    ties: int = 0,
    mean_score: float = 0.82,
    base_mean: float = 0.70,
    min_dimension: float = 0.78,
    dims: dict | None = None,
    order_consistency: float = 1.0,
    bidirectional: float = 1.0,
    metrics_overrides: dict | None = None,
    score_grade: str = "quality",
) -> dict:
    if candidate_wins is None:
        candidate_wins = 3 if sample_count == 4 else sample_count
    if base_wins is None:
        base_wins = sample_count - candidate_wins - ties
    win_rate = round((candidate_wins + 0.5 * ties) / sample_count, 4)
    strict_win_rate = round(candidate_wins / sample_count, 4)
    dim_values = dims or {
        "aesthetics": 0.80,
        "character_consistency": 0.86,
        "integrity": 0.84,
        "text_watermark": 0.78,
        "coherence": 0.82,
    }
    inconsistent_pairs = round((1.0 - order_consistency) * sample_count)
    metrics = {
        "quality_mean_score": mean_score,
        "quality_base_mean_score": base_mean,
        "quality_score_delta": round(mean_score - base_mean, 4),
        "quality_min_dimension_score": min_dimension,
        "quality_win_rate": win_rate,
        "quality_strict_win_rate": strict_win_rate,
        **{f"quality_{key}": value for key, value in dim_values.items()},
        "quality_order_consistency": order_consistency,
        "quality_provenance_bound": provenance_bound,
        "quality_bidirectional": bidirectional,
        "quality_sample_count": sample_count,
        "quality_paired_comparison": 1.0 if paired else 0.0,
        "quality_candidate_wins": candidate_wins,
        "quality_base_wins": base_wins,
        "quality_ties": ties,
        "quality_unique_image_count": 2 * sample_count,
        "quality_inconsistent_pairs": inconsistent_pairs,
    }
    if metrics_overrides:
        metrics.update(metrics_overrides)
    return {
        "score_grade": score_grade,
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
        "quality_provenance": {
            "sample_provenance": sample_provenance,
            "samples_manifest_sha256": manifest_sha256,
            "image_sha256s": image_sha256s or [],
        },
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


def _make_adapter(tmp_path: Path, runner):
    return CommandEvaluatorAdapter(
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


def test_command_evaluator_quality_contract_and_anti_gaming_gate(tmp_path, monkeypatch):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_MIN_SCORE",
        "TELA_QUALITY_MIN_WIN_RATE",
        "TELA_QUALITY_MIN_DIMENSION_SCORE",
        "TELA_QUALITY_MIN_SCORE_DELTA",
        "TELA_QUALITY_MIN_ORDER_CONSISTENCY",
        "TELA_QUALITY_ALLOW_CALLER_PAIRS",
        "TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE",
    ):
        monkeypatch.delenv(name, raising=False)
    pairs = _make_pairs(tmp_path, 4, [f"pair_{index}" for index in range(4)])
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
        "sample_pairs": pairs,
        "samples_manifest": "samples.json",
        "sample_count": 4,
        "seed": 321,
        "eval_set_hash": "quality-hash",
        "baseline_metrics": None,
    }
    image_shas = _image_shas_for_request(pairs, tmp_path)
    runner, seen = _adapter_runner(
        lambda: _quality_output(image_sha256s=image_shas)
    )
    adapter = _make_adapter(tmp_path, runner)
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
    assert result["metrics"]["quality_provenance_bound"] == 0.0
    assert result["metrics"]["quality_sample_provenance"] == "caller_supplied"
    assert result["metrics"]["quality_samples_manifest_sha256"] is None
    assert result["metrics"]["quality_image_sha256s"] == image_shas
    assert result["quality_provenance"]["image_sha256s"] == image_shas
    assert result["evaluator"]["name"] == "command-quality-evaluator"
    assert result["evaluator"]["evaluation_grade"] == "quality"
    assert result["evaluator"]["quality_judgement"] is True
    assert result["evaluator"]["vlm_judge"] is True
    assert result["evaluator"]["paired_comparison"] is True
    assert result["evaluator"]["method"] == "quality_vlm_paired_ab_v1"
    assert result["evaluator"]["sample_provenance"] == "caller_supplied"
    sent = seen[0]["request"]
    assert sent["sample_pairs"] == pairs
    assert sent["samples_manifest"] == "samples.json"
    assert sent["eval_set"] == request["eval_set"]

    unpaired_runner, _ = _adapter_runner(
        lambda: _quality_output(paired=False, image_sha256s=image_shas)
    )
    with pytest.raises(TrainingFailed) as unpaired_err:
        _make_adapter(tmp_path, unpaired_runner).evaluate(job, request)
    assert unpaired_err.value.code == "evaluator_invalid_output"
    assert "paired_comparison" in unpaired_err.value.detail

    def drop_aesthetics():
        out = _quality_output(image_sha256s=image_shas)
        out["metrics"].pop("quality_aesthetics")
        return out

    missing_runner, _ = _adapter_runner(drop_aesthetics)
    with pytest.raises(TrainingFailed) as missing_err:
        _make_adapter(tmp_path, missing_runner).evaluate(job, request)
    assert missing_err.value.code == "evaluator_invalid_output"
    assert "quality_aesthetics" in missing_err.value.detail

    false_runner, _ = _adapter_runner(
        lambda: _quality_output(quality_judgement=False, image_sha256s=image_shas)
    )
    with pytest.raises(TrainingFailed) as false_err:
        _make_adapter(tmp_path, false_runner).evaluate(job, request)
    assert false_err.value.code == "evaluator_invalid_output"
    assert "quality_judgement" in false_err.value.detail

    # Fewer than the configured minimum paired samples is rejected by default.
    two_pairs = _make_pairs(tmp_path / "two", 2, ["t0", "t1"])
    two_shas = _image_shas_for_request(two_pairs, tmp_path / "two")
    two_root = tmp_path / "two"
    two_request = {
        **request,
        "sample_pairs": two_pairs,
        "sample_count": 2,
    }
    two_job = {**job, "id": "trj_two"}
    few_runner, _ = _adapter_runner(
        lambda: _quality_output(
            sample_count=2, candidate_wins=2, base_wins=0, image_sha256s=two_shas
        )
    )
    few_adapter = _make_adapter(two_root, few_runner)
    with pytest.raises(TrainingFailed) as few_err:
        few_adapter.evaluate(two_job, two_request)
    assert few_err.value.code == "evaluator_invalid_output"
    assert "at least 4" in few_err.value.detail
    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "2")
    assert few_adapter.evaluate(two_job, two_request)["sample_count"] == 2
    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "many")
    with pytest.raises(TrainingFailed) as bad_env:
        few_adapter.evaluate(two_job, two_request)
    assert bad_env.value.code == "evaluator_not_configured"
    monkeypatch.delenv("TELA_QUALITY_MIN_SAMPLES")

    # P0-1: duplicate image content in caller samples is rejected.
    dup_pairs = [
        pairs[0],
        {
            "id": "dup0",
            "base_image": pairs[0]["base_image"],
            "candidate_image": pairs[1]["candidate_image"],
        },
    ]
    dup_request = {**request, "sample_pairs": dup_pairs}
    dup_shas = _image_shas_for_request(dup_pairs, tmp_path)
    dup_runner, _ = _adapter_runner(
        lambda: _quality_output(image_sha256s=dup_shas)
    )
    with pytest.raises(TrainingFailed) as dup_err:
        _make_adapter(tmp_path, dup_runner).evaluate(job, dup_request)
    assert dup_err.value.code == "evaluator_invalid_output"
    assert "duplicate image content" in dup_err.value.detail

    same_request = {
        **request,
        "sample_pairs": [
            {
                "id": "same0",
                "base_image": pairs[0]["base_image"],
                "candidate_image": pairs[0]["base_image"],
            }
        ],
    }
    with pytest.raises(TrainingFailed) as same_err:
        _make_adapter(
            tmp_path,
            _adapter_runner(
                lambda: _quality_output(sample_count=1, candidate_wins=1, base_wins=0)
            )[0],
        ).evaluate(job, same_request)
    assert same_err.value.code == "evaluator_invalid_output"
    assert "identical" in same_err.value.detail

    # P0-1: provenance spoofing from a caller-supplied request is rejected.
    spoof_runner, _ = _adapter_runner(
        lambda: _quality_output(
            sample_provenance="job_artifacts",
            provenance_bound=1.0,
            image_sha256s=image_shas,
        )
    )
    with pytest.raises(TrainingFailed) as spoof_err:
        _make_adapter(tmp_path, spoof_runner).evaluate(job, request)
    assert spoof_err.value.code == "evaluator_invalid_output"
    assert "provenance" in spoof_err.value.detail

    # P0-1: output image sha evidence must match the validated files.
    wrong_sha = [
        dict(image_shas[0], candidate_image_sha256="0" * 64),
        *image_shas[1:],
    ]
    wrong_runner, _ = _adapter_runner(
        lambda: _quality_output(image_sha256s=wrong_sha)
    )
    with pytest.raises(TrainingFailed) as wrong_sha_err:
        _make_adapter(tmp_path, wrong_runner).evaluate(job, request)
    assert wrong_sha_err.value.code == "evaluator_invalid_output"
    assert "sha256" in wrong_sha_err.value.detail

    # P2: win/loss/tie counts and derived raters must be internally consistent.
    bad_counts_runner, _ = _adapter_runner(
        lambda: _quality_output(
            image_sha256s=image_shas,
            metrics_overrides={
                "quality_candidate_wins": 2,
                "quality_base_wins": 1,
                "quality_ties": 0,
            },
        )
    )
    with pytest.raises(TrainingFailed) as bad_counts:
        _make_adapter(tmp_path, bad_counts_runner).evaluate(job, request)
    assert bad_counts.value.code == "evaluator_invalid_output"
    assert "do not add up" in bad_counts.value.detail
    bad_rate_runner, _ = _adapter_runner(
        lambda: _quality_output(
            image_sha256s=image_shas,
            metrics_overrides={"quality_win_rate": 0.2},
        )
    )
    with pytest.raises(TrainingFailed) as bad_rate:
        _make_adapter(tmp_path, bad_rate_runner).evaluate(job, request)
    assert bad_rate.value.code == "evaluator_invalid_output"
    assert "quality_win_rate" in bad_rate.value.detail

    # P0-1: canonical server-sampled manifest bound to the job artifact is accepted.
    server_root = tmp_path / "server_root"
    server_root.mkdir()
    server = _write_server_manifest(server_root, job_id="trj_quality", artifact_sha256="b" * 64)
    server_request = {
        **request,
        "sample_pairs": None,
        "samples_manifest": server["manifest_rel"],
        "sample_count": 4,
    }
    server_runner, _ = _adapter_runner(
        lambda: _quality_output(
            sample_provenance="job_artifacts",
            provenance_bound=1.0,
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    )
    server_adapter = _make_adapter(server_root, server_runner)
    server_result = server_adapter.evaluate(job, server_request)
    assert server_result["metrics"]["quality_provenance_bound"] == 1.0
    assert server_result["metrics"]["quality_sample_provenance"] == "job_artifacts"
    assert (
        server_result["metrics"]["quality_samples_manifest_sha256"]
        == server["manifest_sha256"]
    )
    assert server_result["metrics"]["quality_image_sha256s"] == server["image_sha256s"]
    assert server_result["evaluator"]["sample_provenance"] == "job_artifacts"
    assert server_result["quality_provenance"]["samples_manifest_path"] == server["manifest_rel"]

    # The same server manifest with a caller-bound output is rejected.
    server_spoof_runner, _ = _adapter_runner(
        lambda: _quality_output(
            sample_provenance="caller_supplied",
            provenance_bound=0.0,
            manifest_sha256=None,
            image_sha256s=server["image_sha256s"],
        )
    )
    with pytest.raises(TrainingFailed) as server_spoof:
        _make_adapter(server_root, server_spoof_runner).evaluate(job, server_request)
    assert server_spoof.value.code == "evaluator_invalid_output"
    assert "provenance" in server_spoof.value.detail

    # P2: stdout JSON fallback carries paired_comparison + provenance evidence.
    def stdout_runner(
        argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None
    ):
        return _proc(stdout=json.dumps(_quality_output(image_sha256s=image_shas)))

    stdout_adapter = CommandEvaluatorAdapter(
        config=EvaluatorCommandConfig(
            command_raw=json.dumps(["quality_eval.py"]),
            workdir="training/evals/runs",
            timeout=60.0,
            data_root=tmp_path,
            use_stdin=True,
            name="command-quality-evaluator",
            version="1.0.0",
        ),
        runner=stdout_runner,
    )
    stdout_result = stdout_adapter.evaluate(job, request)
    assert stdout_result["evaluation_grade"] == "quality"
    assert stdout_result["paired_comparison"] is True
    assert stdout_result["metrics"]["quality_provenance_bound"] == 0.0
    assert stdout_result["evaluator"]["method"] == "quality_vlm_paired_ab_v1"

    # P0-2: quality grade with only legacy score keys is rejected.
    legacy_metrics = {
        "style_consistency": 0.92,
        "character_consistency": 0.90,
        "qa_pass_rate": 0.88,
        "fail_recall": 0.85,
    }

    def legacy_output(**extra):
        out = {
            "metrics": dict(legacy_metrics),
            "details": {"method": "legacy_eval_v1"},
        }
        out.update(extra)
        return out

    quality_runner, _ = _adapter_runner(
        lambda: legacy_output(score_grade="quality")
    )
    with pytest.raises(TrainingFailed) as quality_legacy:
        _make_adapter(tmp_path, quality_runner).evaluate(job, request)
    assert quality_legacy.value.code == "evaluator_invalid_output"
    assert "legacy score keys" in quality_legacy.value.detail

    quality_method_runner, _ = _adapter_runner(
        lambda: legacy_output(details={"method": "quality_legacy_v1"})
    )
    with pytest.raises(TrainingFailed) as method_legacy:
        _make_adapter(tmp_path, quality_method_runner).evaluate(job, request)
    assert method_legacy.value.code == "evaluator_invalid_output"
    assert "quality_*" in method_legacy.value.detail

    # No explicit grade: legacy path is recorded as evaluation_grade=legacy.
    legacy_runner, _ = _adapter_runner(lambda: legacy_output())
    legacy_result = _make_adapter(tmp_path, legacy_runner).evaluate(job, request)
    assert legacy_result["evaluation_grade"] == "legacy"
    assert legacy_result["quality_judgement"] is False
    assert legacy_result["legacy_promote_override"] is False
    assert legacy_result["metrics"]["style_consistency"] == 0.92
    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", "1")
    legacy_override = _make_adapter(tmp_path, legacy_runner).evaluate(job, request)
    assert legacy_override["legacy_promote_override"] is True


def test_quality_eval_rejects_reencoded_and_near_duplicate_images(tmp_path):
    env = {"TELA_QUALITY_MIN_SAMPLES": "1", "TELA_QUALITY_BIDIRECTIONAL": "0"}
    base = _write_png(tmp_path / "samples" / "left.png", pattern="left")
    reencoded = _write_png(
        tmp_path / "samples" / "left_reencoded.png",
        pattern="left",
        metadata="reencoded-copy",
        compression=9,
    )
    assert base.read_bytes() != reencoded.read_bytes()
    assert hashlib.sha256(base.read_bytes()).hexdigest() != hashlib.sha256(
        reencoded.read_bytes()
    ).hexdigest()
    transport = FakeTransport(
        lambda *args: _ollama_response(_scores(4), _scores(3), "A")
    )
    with pytest.raises(quality_bridge.QualityEvalError) as near_same_pair:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {
                        "id": "re0",
                        "base_image": "samples/left.png",
                        "candidate_image": "samples/left_reencoded.png",
                    }
                ],
            ),
            env=env,
            transport=transport,
        )
    assert near_same_pair.value.exit_code == 3
    assert "near-duplicate" in str(near_same_pair.value)
    assert transport.calls == []

    _write_png(tmp_path / "samples" / "top.png", pattern="top")
    _write_png(tmp_path / "samples" / "diag.png", pattern="diag")
    with pytest.raises(quality_bridge.QualityEvalError) as near_across_pairs:
        quality_bridge.evaluate_request(
            _payload(
                tmp_path,
                [
                    {"id": "a0", "base_image": "samples/left.png", "candidate_image": "samples/top.png"},
                    {"id": "a1", "base_image": "samples/left_reencoded.png", "candidate_image": "samples/diag.png"},
                ],
            ),
            env={"TELA_QUALITY_MIN_SAMPLES": "2", "TELA_QUALITY_BIDIRECTIONAL": "0"},
            transport=transport,
        )
    assert near_across_pairs.value.exit_code == 3
    assert "near-duplicate" in str(near_across_pairs.value)

    # Distinct valid images still pass and carry perceptual hashes in details.
    _write_png(tmp_path / "samples" / "checker.png", pattern="checker")
    result = quality_bridge.evaluate_request(
        _payload(
            tmp_path,
            [
                {"id": "ok0", "base_image": "samples/left.png", "candidate_image": "samples/top.png"},
                {"id": "ok1", "base_image": "samples/diag.png", "candidate_image": "samples/checker.png"},
            ],
        ),
        env={"TELA_QUALITY_MIN_SAMPLES": "2", "TELA_QUALITY_BIDIRECTIONAL": "0"},
        transport=FakeTransport(
            lambda *args: _ollama_response(_scores(4), _scores(3), "A")
        ),
    )
    assert result["sample_count"] == 2
    assert result["details"]["samples"][0]["base_phash"]
    assert result["details"]["samples"][0]["candidate_phash"]
    assert result["details"]["samples"][1]["base_phash"]


def test_command_evaluator_rejects_reencoded_duplicate_samples(tmp_path, monkeypatch):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_ALLOW_CALLER_PAIRS",
        "TELA_QUALITY_BIDIRECTIONAL",
    ):
        monkeypatch.delenv(name, raising=False)
    base = _write_png(tmp_path / "samples" / "left.png", pattern="left")
    reencoded = _write_png(
        tmp_path / "samples" / "left_reencoded.png",
        pattern="left",
        metadata="reencoded-copy",
    )
    pairs = [
        {
            "id": "pair_0",
            "base_image": "samples/left.png",
            "candidate_image": "samples/left_reencoded.png",
        }
    ]
    job = {
        "id": "trj_reencoded",
        "model_sha256": "c" * 64,
        "skill_type": "style",
        "base_model": "Comfy-Org/Qwen-Image-2.1",
        "dataset_id": "ds_reencoded",
    }
    request = {
        "skill_id": "skl_reencoded",
        "eval_set": [f"prompt {index}" for index in range(10)],
        "sample_pairs": pairs,
        "sample_count": 1,
        "seed": 1,
        "eval_set_hash": "hash",
    }
    runner, _ = _adapter_runner(
        lambda: _quality_output(sample_count=1, candidate_wins=1, base_wins=0)
    )
    with pytest.raises(TrainingFailed) as err:
        _make_adapter(tmp_path, runner).evaluate(job, request)
    assert err.value.code == "evaluator_invalid_output"
    assert "near-duplicate" in err.value.detail
    assert base.exists() and reencoded.exists()


def test_quality_script_compiles_without_external_dependencies():
    source = QUALITY_SCRIPT.read_text(encoding="utf8")
    assert "urllib.request" in source
    assert "qwen3-vl:8b" in source
    assert hashlib.sha256(QUALITY_SCRIPT.read_bytes()).hexdigest()
