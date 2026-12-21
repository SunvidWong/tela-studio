#!/usr/bin/env python3
"""Structural/smoke evaluator bridge for the Training command adapter.

Implements the ``CommandEvaluatorAdapter`` JSON contract (backend/app/training/
real_adapters.py) without any external model or network access:

* reads the evaluation request JSON from stdin / ``--request`` /
  ``TELA_EVALUATOR_REQUEST_JSON``,
* resolves the LoRA artifact (``artifact_path`` relative to ``data_root``, or
  an absolute path inside it), verifies its sha256 against ``model_sha256`` /
  ``artifact_sha256`` and parses the safetensors header with the standard
  library only (tensor count, parameter count, dtypes, rank pairs, shape
  sanity),
* inspects the holdout prompt set (count, uniqueness, trigger-word coverage
  when a trigger word is available),
* computes deterministic 0..1 **structural** scores (``structural_*`` keys) and
  writes them as ``metrics.json`` plus a ``details`` block that spells out
  exactly which structural checks produced each score.

This is **not** a VLM/quality judge: `score_grade="structural"`,
`quality_judgement=false`, `structural_only=true` and
`ab_blind_review_required=true` are always emitted, and the four quality score
keys (``style_consistency`` / ``character_consistency`` / ``qa_pass_rate`` /
``fail_recall``) are **not** emitted as metrics.  Proxy values live under
``proxy_quality_scores`` only for smoke runs that explicitly opt in to
``TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE=1`` in the adapter.

Integrity failures (empty artifact, declared sha256 mismatch, invalid or
inconsistent safetensors payload) raise ``EvalError(exit_code=3)`` so the API
cannot record a passing verdict for a swapped/corrupted artifact.

Exit codes: 0 success, 2 request/config error, 3 artifact/evaluation error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import struct
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STRUCTURAL_KEYS = (
    "structural_artifact_integrity",
    "structural_lora_pair_consistency",
    "structural_trigger_coverage",
    "structural_prompt_set_validation",
)
MAX_HEADER_BYTES = 128 * 1024 * 1024

_DTYPE_BYTES = {
    "F64": 8,
    "F32": 4,
    "F16": 2,
    "BF16": 2,
    "I64": 8,
    "I32": 4,
    "I16": 2,
    "I8": 1,
    "U64": 8,
    "U32": 4,
    "U16": 2,
    "U8": 1,
    "BOOL": 1,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
}


class EvalError(Exception):
    def __init__(self, message: str, *, exit_code: int = 2):
        super().__init__(message)
        self.exit_code = exit_code


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_safetensors_header(path: Path) -> dict[str, Any]:
    """Parse a safetensors header with the standard library only."""

    size = path.stat().st_size
    if size < 8:
        raise EvalError("artifact is smaller than a safetensors header", exit_code=3)
    with path.open("rb") as handle:
        raw_len = handle.read(8)
        header_len = struct.unpack("<Q", raw_len)[0]
        if header_len == 0 or header_len > MAX_HEADER_BYTES or header_len + 8 > size:
            raise EvalError("artifact has an invalid safetensors header length", exit_code=3)
        header_bytes = handle.read(header_len)
    try:
        header = json.loads(header_bytes.decode("utf8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EvalError(f"artifact safetensors header is not JSON: {exc}", exit_code=3) from None
    if not isinstance(header, dict):
        raise EvalError("artifact safetensors header is not an object", exit_code=3)
    tensors: dict[str, dict[str, Any]] = {}
    metadata: dict[str, Any] = {}
    for name, info in header.items():
        if name == "__metadata__":
            if isinstance(info, dict):
                metadata = info
            continue
        if not isinstance(info, dict):
            raise EvalError(f"tensor entry {name!r} is not an object", exit_code=3)
        shape = info.get("shape")
        dtype = info.get("dtype")
        offsets = info.get("data_offsets")
        if (
            not isinstance(shape, list)
            or not all(isinstance(dim, int) and dim >= 0 for dim in shape)
            or not isinstance(dtype, str)
            or not isinstance(offsets, list)
            or len(offsets) != 2
        ):
            raise EvalError(f"tensor entry {name!r} has an invalid shape/dtype/offsets", exit_code=3)
        numel = 1
        for dim in shape:
            numel *= dim
        tensors[name] = {
            "shape": shape,
            "dtype": dtype,
            "numel": numel,
            "bytes": max(0, int(offsets[1]) - int(offsets[0])),
        }
    return {
        "size_bytes": size,
        "header_bytes": header_len,
        "tensors": tensors,
        "metadata": metadata,
    }


def summarize_tensors(tensors: dict[str, dict[str, Any]]) -> dict[str, Any]:
    dtypes: dict[str, int] = {}
    param_count = 0
    lora_pairs = 0
    lora_pairs_consistent = 0
    names = set(tensors)
    seen: set[str] = set()
    for name, info in tensors.items():
        dtypes[info["dtype"]] = dtypes.get(info["dtype"], 0) + 1
        param_count += int(info["numel"])
        if name in seen:
            continue
        partner = None
        for old, new in (
            ("lora_down", "lora_up"),
            ("lora_A", "lora_B"),
            ("lora_a", "lora_b"),
            ("lora.down", "lora.up"),
            ("lora_A.weight", "lora_B.weight"),
        ):
            if old in name:
                candidate = name.replace(old, new)
                if candidate in names:
                    partner = candidate
                    break
            elif new in name:
                candidate = name.replace(new, old)
                if candidate in names:
                    partner = candidate
                    break
        if partner is not None:
            seen.add(name)
            seen.add(partner)
            lora_pairs += 1
            shape_a = tensors[name]["shape"]
            shape_b = tensors[partner]["shape"]
            ranks_a = [dim for dim in shape_a if dim > 0]
            ranks_b = [dim for dim in shape_b if dim > 0]
            if ranks_a and ranks_b and min(ranks_a) == min(ranks_b):
                lora_pairs_consistent += 1
    return {
        "tensor_count": len(tensors),
        "param_count": param_count,
        "dtypes": dtypes,
        "lora_pairs": lora_pairs,
        "lora_pairs_consistent": lora_pairs_consistent,
        "lora_pair_ratio": (
            round(lora_pairs_consistent / lora_pairs, 4) if lora_pairs else None
        ),
    }


def _resolve_artifact(payload: dict[str, Any]) -> Path:
    raw = str(payload.get("artifact_path") or "").strip()
    if not raw:
        artifact = payload.get("artifact")
        if isinstance(artifact, dict):
            raw = str(artifact.get("path") or "").strip()
    if not raw:
        raise EvalError("evaluation request has no artifact_path")
    data_root = Path(
        str(
            payload.get("data_root")
            or os.environ.get("TELA_EVALUATOR_DATA_ROOT")
            or os.environ.get("TELA_WORKBENCH_ROOT")
            or "."
        )
    ).expanduser().resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = data_root / candidate
    candidate = candidate.resolve()
    if not candidate.is_relative_to(data_root):
        raise EvalError("artifact path escapes data_root", exit_code=3)
    if not candidate.is_file():
        raise EvalError(f"artifact file does not exist: {candidate.name}", exit_code=3)
    return candidate


def evaluate_request(payload: dict[str, Any]) -> dict[str, Any]:
    artifact = _resolve_artifact(payload)
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    size = artifact.stat().st_size
    if size <= 0:
        raise EvalError("artifact file is empty", exit_code=3)
    check("artifact_not_empty", True, f"size_bytes={size}")
    actual_sha = _sha256(artifact)
    declared = str(
        payload.get("model_sha256")
        or payload.get("artifact_sha256")
        or ""
    ).strip().lower()
    declared_sha_present = bool(declared)
    sha_ok = bool(declared) and declared == actual_sha
    if declared_sha_present:
        if not sha_ok:
            raise EvalError(
                "artifact sha256 mismatch: declared "
                f"{declared[:16]}… actual {actual_sha[:16]}…",
                exit_code=3,
            )
        check("artifact_sha_matches", sha_ok, f"actual={actual_sha[:16]}…")
    else:
        check("artifact_sha_matches", True, "no declared sha256 to compare")

    try:
        header = parse_safetensors_header(artifact)
    except EvalError as exc:
        raise EvalError(f"invalid safetensors artifact: {exc}", exit_code=3) from None
    check("safetensors_header_valid", True, "ok")
    summary = summarize_tensors(header["tensors"])
    if summary["tensor_count"] <= 0:
        raise EvalError("artifact contains no tensors", exit_code=3)
    check("tensors_present", True, f"tensors={summary['tensor_count']}")
    total_bytes = sum(info["bytes"] for info in header["tensors"].values())
    expected_payload = header["header_bytes"] + 8
    bytes_sane = total_bytes <= max(0, size - expected_payload)
    if summary["param_count"] <= 0 or not bytes_sane:
        raise EvalError(
            "artifact tensor payload is inconsistent with the safetensors header",
            exit_code=3,
        )
    check("tensor_shapes_valid", True, f"param_count={summary['param_count']}")
    pair_ratio = summary.get("lora_pair_ratio")
    if pair_ratio is None:
        check("lora_pairs_consistent", True, "no down/up tensor pairs detected")
        pair_ratio = 1.0
    else:
        check(
            "lora_pairs_consistent",
            pair_ratio >= 1.0,
            f"pairs={summary['lora_pairs']} consistent={summary['lora_pairs_consistent']}",
        )

    eval_set_raw = payload.get("eval_set")
    eval_set = [str(prompt).strip() for prompt in eval_set_raw] if isinstance(eval_set_raw, list) else []
    non_empty = [prompt for prompt in eval_set if prompt]
    unique = sorted(set(non_empty))
    eval_set_size_ok = 10 <= len(non_empty) <= 20
    check(
        "eval_set_size_10_20",
        eval_set_size_ok,
        f"count={len(non_empty)}",
    )
    check(
        "eval_set_prompts_non_empty_unique",
        bool(non_empty) and len(non_empty) == len(unique),
        f"unique={len(unique)}/{len(non_empty)}",
    )

    trigger = str(payload.get("trigger_word") or "").strip()
    if trigger:
        hits = [prompt for prompt in non_empty if trigger.lower() in prompt.lower()]
        trigger_ratio = round(len(hits) / len(non_empty), 4) if non_empty else 0.0
        check(
            "trigger_word_present_in_eval_set",
            trigger_ratio >= 0.5,
            f"trigger={trigger!r} hits={len(hits)}/{len(non_empty)}",
        )
    else:
        trigger_ratio = round(len(unique) / len(non_empty), 4) if non_empty else 0.0

    integrity_names = (
        "artifact_not_empty",
        "artifact_sha_matches",
        "safetensors_header_valid",
        "tensors_present",
        "tensor_shapes_valid",
        "lora_pairs_consistent",
    )
    prompt_names = ("eval_set_size_10_20", "eval_set_prompts_non_empty_unique")
    integrity_checks = [item for item in checks if item["name"] in integrity_names]
    prompt_checks = [item for item in checks if item["name"] in prompt_names]
    integrity_passed = sum(1 for item in integrity_checks if item["ok"])
    prompt_passed = sum(1 for item in prompt_checks if item["ok"])
    structural_integrity = (
        round(integrity_passed / len(integrity_checks), 4) if integrity_checks else 0.0
    )
    structural_lora_pairs = round(min(1.0, max(0.0, float(pair_ratio))), 4)
    structural_trigger = round(min(1.0, max(0.0, float(trigger_ratio))), 4)
    structural_prompt = round(prompt_passed / len(prompt_checks), 4) if prompt_checks else 0.0
    structural_scores = {
        "structural_artifact_integrity": structural_integrity,
        "structural_lora_pair_consistency": structural_lora_pairs,
        "structural_trigger_coverage": structural_trigger,
        "structural_prompt_set_validation": structural_prompt,
    }
    for key, value in structural_scores.items():
        if value != value or math.isinf(value):
            raise EvalError(f"computed metric {key} is not finite", exit_code=3)
    passed = sum(1 for item in checks if item["ok"])
    qa_pass_rate = round(passed / len(checks), 4) if checks else 0.0
    risk_checks = [
        item
        for item in checks
        if item["name"]
        in (
            "artifact_not_empty",
            "artifact_sha_matches",
            "safetensors_header_valid",
            "tensor_shapes_valid",
            "eval_set_prompts_non_empty_unique",
        )
    ]
    risk_passed = sum(1 for item in risk_checks if item["ok"])
    fail_recall = round(risk_passed / len(risk_checks), 4) if risk_checks else 0.0
    proxy_scores = {
        "style_consistency": structural_lora_pairs,
        "character_consistency": structural_trigger,
        "qa_pass_rate": qa_pass_rate,
        "fail_recall": fail_recall,
    }
    for key, value in proxy_scores.items():
        if value != value or math.isinf(value):
            raise EvalError(f"computed proxy metric {key} is not finite", exit_code=3)
    sample_count = payload.get("sample_count")
    if sample_count is None:
        sample_count = len(non_empty)
    return {
        "score_grade": "structural",
        "quality_judgement": False,
        "structural_only": True,
        "metrics": structural_scores,
        "proxy_quality_scores": proxy_scores,
        "sample_count": sample_count,
        "seed": payload.get("seed"),
        "eval_set_hash": payload.get("eval_set_hash"),
        "ab_blind_review_required": True,
        "ab_blind_review_completed": False,
        "self_evaluated": False,
        "details": {
            "method": "structural_smoke_v1",
            "score_grade": "structural",
            "quality_judgement": False,
            "vlm_judge": False,
            "note": (
                "Structural artifact/prompt-set evaluation only; not a visual "
                "quality verdict. Human A/B blind review is still required."
            ),
            "evaluated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "artifact": {
                "path": str(artifact),
                "size_bytes": size,
                "sha256": actual_sha,
                "declared_sha256": declared or None,
                "sha_matches": sha_ok if declared_sha_present else None,
            },
            "tensor_summary": summary,
            "eval_set": {
                "count": len(non_empty),
                "unique": len(unique),
                "trigger_word": trigger or None,
                "trigger_hits": len(
                    [
                        prompt
                        for prompt in non_empty
                        if trigger and trigger.lower() in prompt.lower()
                    ]
                )
                if trigger
                else None,
            },
            "checks": checks,
            "proxy_quality_scores": proxy_scores,
            "score_formulas": {
                "structural_artifact_integrity": "passed integrity checks / integrity checks",
                "structural_lora_pair_consistency": "consistent LoRA down/up tensor pairs / detected pairs (1.0 if generic)",
                "structural_trigger_coverage": "eval prompts containing trigger_word / eval prompts (unique ratio when no trigger)",
                "structural_prompt_set_validation": "passed prompt-set checks / prompt-set checks",
                "proxy_quality_scores": (
                    "smoke-only proxies; never emitted as quality metrics unless the "
                    "adapter sets structural_promote_override via TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE=1"
                ),
            },
        },
    }


def _load_payload(args: argparse.Namespace) -> dict[str, Any]:
    raw: str | None = None
    if args.request:
        raw = Path(args.request).read_text(encoding="utf8")
    elif os.environ.get("TELA_EVALUATOR_REQUEST_JSON"):
        raw = Path(os.environ["TELA_EVALUATOR_REQUEST_JSON"]).read_text(encoding="utf8")
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
    if not raw or not raw.strip():
        raise EvalError("evaluator request JSON is missing")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise EvalError(f"evaluator request JSON is invalid: {exc}") from None
    if not isinstance(payload, dict):
        raise EvalError("evaluator request JSON must be an object")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Structural evaluator bridge for Tela Studio")
    parser.add_argument("--request", help="request JSON path (default stdin / env)")
    parser.add_argument("--out-path", help="metrics.json output path")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        payload = _load_payload(args)
        result = evaluate_request(payload)
        out_path = (
            args.out_path
            or os.environ.get("TELA_EVALUATOR_OUT_PATH")
            or payload.get("out_path")
        )
        if out_path:
            target = Path(str(out_path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf8",
                newline="\n",
            )
        print(
            json.dumps(
                {
                    "metrics": result["metrics"],
                    "sample_count": result["sample_count"],
                    "seed": result["seed"],
                    "eval_set_hash": result["eval_set_hash"],
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            flush=True,
        )
        return 0
    except EvalError as exc:
        print(f"training_eval: {exc}", file=sys.stderr, flush=True)
        return exc.exit_code
    except Exception as exc:  # pragma: no cover - defensive
        print(f"training_eval: unexpected {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
