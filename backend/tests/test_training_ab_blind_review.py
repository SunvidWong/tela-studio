"""Tests for the A/B blind-review page builder and vote aggregation tool."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
AB_SCRIPT = REPO_ROOT / "scripts" / "adapters" / "training_ab_blind_review.py"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ab_review = _load(AB_SCRIPT, "tela_training_ab_blind_review")


def _png(path: Path, tag: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_MAGIC + tag.encode("utf8"))
    return path


def test_manifest_and_directory_pair_loading(tmp_path):
    base = _png(tmp_path / "base" / "01.png", "base01")
    cand = _png(tmp_path / "lora" / "01.png", "cand01")
    base2 = _png(tmp_path / "base" / "02.jpg", "base02")
    cand2 = _png(tmp_path / "lora" / "02.png", "cand02")
    manifest = tmp_path / "pairs.json"
    manifest.write_text(
        json.dumps(
            {
                "pairs": [
                    {
                        "id": "clip01",
                        "prompt": "Ollie waves <hello>",
                        "base_image": str(base.relative_to(tmp_path)),
                        "candidate_image": str(cand.relative_to(tmp_path)),
                    },
                    {
                        "prompt": "Ollie smiles",
                        "base_image": str(base2.relative_to(tmp_path)),
                        "candidate_image": str(cand2.relative_to(tmp_path)),
                    },
                ]
            }
        ),
        encoding="utf8",
    )
    pairs = ab_review.load_manifest_pairs(manifest)
    assert [pair["id"] for pair in pairs] == ["clip01", "pair_002"]
    assert pairs[0]["base_path"] == base.resolve()
    assert pairs[0]["prompt"] == "Ollie waves <hello>"

    directory_pairs = ab_review.load_directory_pairs(
        tmp_path / "base", tmp_path / "lora"
    )
    # Matched by filename stem even when one extension is .jpg and the other .png.
    assert [pair["id"] for pair in directory_pairs] == ["01", "02"]
    assert directory_pairs[0]["base_path"] == base.resolve()
    assert directory_pairs[1]["candidate_path"] == cand2.resolve()

    # Mismatched sets are rejected rather than silently dropped.
    only_base = tmp_path / "only-base"
    _png(only_base / "extra.png", "extra")
    with pytest.raises(ab_review.AbReviewError) as mismatch:
        ab_review.load_directory_pairs(only_base, tmp_path / "lora")
    assert "do not match" in str(mismatch.value)

    # Duplicate stems in one directory are ambiguous.
    dup = tmp_path / "dup"
    _png(dup / "one.png", "a")
    _png(dup / "one.jpg", "b")
    with pytest.raises(ab_review.AbReviewError) as duplicate:
        ab_review.load_directory_pairs(dup, tmp_path / "lora")
    assert "duplicate stem" in str(duplicate.value)

    # Missing manifest fields / files fail clearly.
    bad_manifest = tmp_path / "bad.json"
    bad_manifest.write_text(
        json.dumps({"pairs": [{"id": "x", "base_image": "missing.png"}]}),
        encoding="utf8",
    )
    with pytest.raises(ab_review.AbReviewError):
        ab_review.load_manifest_pairs(bad_manifest)


def test_blind_order_is_deterministic_and_page_has_no_visible_side_labels(tmp_path):
    pairs = []
    for index in range(4):
        base = _png(tmp_path / "base" / f"s{index}.png", f"base-{index}")
        cand = _png(tmp_path / "cand" / f"s{index}.png", f"cand-{index}")
        pairs.append(
            {
                "id": f"s{index}",
                "prompt": f"Ollie prompt {index} </script><script>alert(1)</script>",
                "base_path": base,
                "candidate_path": cand,
            }
        )
    flags = [ab_review.candidate_is_a_for(f"s{index}", 42) for index in range(4)]
    assert flags == [ab_review.candidate_is_a_for(f"s{index}", 42) for index in range(4)]
    assert True in flags and False in flags

    out_dir = tmp_path / "blind"
    result = ab_review.write_review(
        pairs,
        out_dir=out_dir,
        title="Ollie A/B <blind>",
        seed=42,
        embed=False,
    )
    assert result["count"] == 4
    html_path = Path(result["html_path"])
    review_path = Path(result["review_json_path"])
    assert html_path.is_file() and review_path.is_file()
    html_text = html_path.read_text(encoding="utf8")
    assert "Ollie A/B &lt;blind&gt;" in html_text
    assert "Image A" in html_text and "Image B" in html_text
    assert "Image A 更好" in html_text and "两者都差" in html_text
    assert "localStorage" in html_text
    assert "function vote(" in html_text
    assert "function computeSummary()" in html_text
    assert "downloadVotes" in html_text
    # Prompt injection cannot close the script tag; side mapping is only in JSON.
    assert "</script><script>alert(1)" not in html_text
    assert "base/" not in html_text and "cand/" not in html_text
    assert "images/item_001_a.png" in html_text
    assert "images/item_001_b.png" in html_text
    images_dir = Path(result["images_dir"])
    assert len(list(images_dir.glob("*.png"))) == 8
    review_doc = json.loads(review_path.read_text(encoding="utf8"))
    assert review_doc["title"] == "Ollie A/B <blind>"
    assert [item["id"] for item in review_doc["items"]] == ["s0", "s1", "s2", "s3"]
    assert [item["a_is_candidate"] for item in review_doc["items"]] == flags
    assert review_doc["items"][0]["base_image"] == str(pairs[0]["base_path"])
    assert review_doc["items"][0]["candidate_image"] == str(pairs[0]["candidate_path"])

    embedded_dir = tmp_path / "blind-embed"
    embedded = ab_review.write_review(
        pairs[:2],
        out_dir=embedded_dir,
        title="Embedded",
        seed=7,
        embed=True,
    )
    assert embedded["images_dir"] is None
    embedded_html = Path(embedded["html_path"]).read_text(encoding="utf8")
    assert "data:image/png;base64," in embedded_html
    assert len(list(embedded_dir.glob("images/*"))) == 0


def test_aggregate_votes_maps_blind_side_and_win_rate():
    votes = {
        "title": "demo",
        "seed": 42,
        "votes": [
            {"id": "v1", "vote": "a", "a_is_candidate": True},   # candidate win
            {"id": "v2", "vote": "a", "a_is_candidate": False},  # base win
            {"id": "v3", "vote": "b", "a_is_candidate": True},   # base win
            {"id": "v4", "vote": "b", "a_is_candidate": False},  # candidate win
            {"id": "v5", "vote": "tie", "a_is_candidate": True},
            {"id": "v6", "vote": "both_bad", "a_is_candidate": False},
            {"id": "v7", "vote": "skip", "a_is_candidate": True},
        ],
    }
    summary = ab_review.aggregate_votes(votes)
    assert summary["total"] == 7
    assert summary["decided"] == 6
    assert summary["candidate_wins"] == 2
    assert summary["base_wins"] == 2
    assert summary["ties"] == 1
    assert summary["both_bad"] == 1
    assert summary["skipped"] == 1
    assert summary["scored"] == 5
    assert summary["candidate_win_rate"] == 0.4
    assert summary["base_win_rate"] == 0.4
    assert summary["tie_rate"] == 0.2
    assert summary["preference_score"] == 0.5
    assert summary["conclusion"] == "tie"
    assert summary["counts"] == {"a": 2, "b": 2, "tie": 1, "both_bad": 1, "skip": 1}

    candidate_favoured = {
        "votes": [
            {"id": "a", "vote": "a", "a_is_candidate": True},
            {"id": "b", "vote": "b", "a_is_candidate": False},
            {"id": "c", "vote": "tie", "a_is_candidate": True},
        ]
    }
    summary2 = ab_review.aggregate_votes(candidate_favoured)
    assert summary2["candidate_wins"] == 2
    assert summary2["ties"] == 1
    assert summary2["preference_score"] == 0.8333
    assert summary2["conclusion"] == "candidate"

    # Mapping can also come from the item list when vote entries omit it.
    summary3 = ab_review.aggregate_votes(
        {"votes": [{"id": "x", "vote": "a"}]},
        items=[{"id": "x", "candidate_is_a": True}],
    )
    assert summary3["candidate_wins"] == 1
    assert summary3["conclusion"] == "candidate"

    for bad in (
        {"votes": [{"id": "x", "vote": "maybe", "a_is_candidate": True}]},
        {"votes": [{"id": "x", "vote": "a"}]},
        {"votes": []},
    ):
        with pytest.raises(ab_review.AbReviewError):
            ab_review.aggregate_votes(bad)
    with pytest.raises(ab_review.AbReviewError):
        ab_review.aggregate_votes(
            {
                "votes": [
                    {"id": "x", "vote": "a", "a_is_candidate": True},
                    {"id": "x", "vote": "b", "a_is_candidate": True},
                ]
            }
        )


def test_ab_review_cli_build_and_aggregate(tmp_path):
    base_dir = tmp_path / "base"
    cand_dir = tmp_path / "lora"
    for index in range(3):
        _png(base_dir / f"shot{index}.png", f"base-{index}")
        _png(cand_dir / f"shot{index}.png", f"cand-{index}")
    out_dir = tmp_path / "review"
    completed = subprocess.run(
        [
            sys.executable,
            str(AB_SCRIPT),
            "--base-dir",
            str(base_dir),
            "--candidate-dir",
            str(cand_dir),
            "--out-dir",
            str(out_dir),
            "--seed",
            "42",
            "--title",
            "CLI blind review",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload["count"] == 3
    assert Path(payload["html_path"]).is_file()
    review_doc = json.loads(Path(payload["review_json_path"]).read_text(encoding="utf8"))
    assert review_doc["total"] == 3

    votes = {
        "title": "CLI blind review",
        "seed": "42",
        "votes": [
            {
                "id": item["id"],
                "index": index,
                "vote": "a" if index % 2 == 0 else "b",
                "a_is_candidate": item["a_is_candidate"],
            }
            for index, item in enumerate(review_doc["items"])
        ],
    }
    expected = ab_review.aggregate_votes(votes)
    votes_path = tmp_path / "votes.json"
    votes_path.write_text(json.dumps(votes), encoding="utf8")
    summary_path = tmp_path / "summary.json"
    aggregated = subprocess.run(
        [
            sys.executable,
            str(AB_SCRIPT),
            "--aggregate",
            str(votes_path),
            "--summary-out",
            str(summary_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert aggregated.returncode == 0, aggregated.stderr
    assert json.loads(aggregated.stdout.strip()) == expected
    assert json.loads(summary_path.read_text(encoding="utf8")) == expected

    missing_args = subprocess.run(
        [sys.executable, str(AB_SCRIPT)], capture_output=True, text=True, timeout=60
    )
    assert missing_args.returncode == 2
    mismatch_dir = tmp_path / "mismatch"
    _png(mismatch_dir / "only.png", "only")
    mismatched = subprocess.run(
        [
            sys.executable,
            str(AB_SCRIPT),
            "--base-dir",
            str(mismatch_dir),
            "--candidate-dir",
            str(cand_dir),
            "--out-dir",
            str(tmp_path / "out2"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert mismatched.returncode == 2
    assert "do not match" in mismatched.stderr
