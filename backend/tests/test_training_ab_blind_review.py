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
    assert [pair["id"] for pair in directory_pairs] == ["01", "02"]
    assert directory_pairs[0]["base_path"] == base.resolve()
    assert directory_pairs[1]["candidate_path"] == cand2.resolve()

    only_base = tmp_path / "only-base"
    _png(only_base / "extra.png", "extra")
    with pytest.raises(ab_review.AbReviewError) as mismatch:
        ab_review.load_directory_pairs(only_base, tmp_path / "lora")
    assert "do not match" in str(mismatch.value)

    dup = tmp_path / "dup"
    _png(dup / "one.png", "a")
    _png(dup / "one.jpg", "b")
    with pytest.raises(ab_review.AbReviewError) as duplicate:
        ab_review.load_directory_pairs(dup, tmp_path / "lora")
    assert "duplicate stem" in str(duplicate.value)

    bad_manifest = tmp_path / "bad.json"
    bad_manifest.write_text(
        json.dumps({"pairs": [{"id": "x", "base_image": "missing.png"}]}),
        encoding="utf8",
    )
    with pytest.raises(ab_review.AbReviewError):
        ab_review.load_manifest_pairs(bad_manifest)


def test_blind_order_secret_salt_and_html_hides_mapping(tmp_path):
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
    salt = "organiser-secret-salt"
    flags = [ab_review.candidate_is_a_for(f"s{index}", salt) for index in range(4)]
    assert flags == [
        ab_review.candidate_is_a_for(f"s{index}", salt) for index in range(4)
    ]
    assert flags != [
        ab_review.candidate_is_a_for(f"s{index}", "different-secret-salt")
        for index in range(4)
    ]

    out_dir = tmp_path / "blind"
    result = ab_review.write_review(
        pairs,
        out_dir=out_dir,
        title="Ollie A/B <blind>",
        salt=salt,
        embed=False,
    )
    assert result["count"] == 4
    assert "salt" not in result
    html_path = Path(result["html_path"])
    review_path = Path(result["review_json_path"])
    assert html_path.is_file() and review_path.is_file()
    assert not review_path.is_relative_to(out_dir)
    assert review_path.name == "review.json"
    assert "private" in result["warning"]
    html_text = html_path.read_text(encoding="utf8")
    assert "Ollie A/B &lt;blind&gt;" in html_text
    assert "Image A" in html_text and "Image B" in html_text
    assert "Image A 更好" in html_text and "两者都差" in html_text
    assert "localStorage" in html_text
    assert "function vote(" in html_text
    assert "function computeCounts()" in html_text
    assert "downloadVotes" in html_text
    # P1-1: mapping/salt are never embedded; summary is raw A/B counts only.
    assert salt not in html_text
    assert "aIsCandidate" not in html_text
    assert "a_is_candidate" not in html_text
    assert "candidate" not in html_text.lower()
    assert "base_wins" not in html_text
    assert "preference_score" not in html_text
    # Prompt injection cannot close the script tag.
    assert "</script><script>alert(1)" not in html_text
    assert "\\u003cscript" in html_text
    # Opaque image filenames do not reveal base/candidate paths.
    assert "base/" not in html_text and "cand/" not in html_text
    assert "images/item_001_a.png" in html_text
    assert "images/item_001_b.png" in html_text
    images_dir = Path(result["images_dir"])
    assert len(list(images_dir.glob("*.png"))) == 8
    review_doc = json.loads(review_path.read_text(encoding="utf8"))
    assert review_doc["title"] == "Ollie A/B <blind>"
    assert review_doc["salt"] == salt
    assert [item["id"] for item in review_doc["items"]] == ["s0", "s1", "s2", "s3"]
    assert [item["a_is_candidate"] for item in review_doc["items"]] == flags
    assert review_doc["items"][0]["base_image"] == str(pairs[0]["base_path"])
    assert review_doc["items"][0]["candidate_image"] == str(pairs[0]["candidate_path"])

    embedded_dir = tmp_path / "blind-embed"
    embedded = ab_review.write_review(
        pairs[:2],
        out_dir=embedded_dir,
        title="Embedded",
        salt="embed-salt",
        embed=True,
    )
    assert embedded["images_dir"] is None
    embedded_html = Path(embedded["html_path"]).read_text(encoding="utf8")
    assert "data:image/png;base64," in embedded_html
    assert len(list(embedded_dir.glob("images/*"))) == 0

    # A random secret salt is generated when none is supplied and is only in review.json.
    random_dir = tmp_path / "blind-random"
    random_result = ab_review.write_review(
        pairs[:1], out_dir=random_dir, title="Random salt"
    )
    random_review = json.loads(
        Path(random_result["review_json_path"]).read_text(encoding="utf8")
    )
    assert isinstance(random_review["salt"], str) and len(random_review["salt"]) >= 32
    assert random_review["salt"] not in Path(random_result["html_path"]).read_text(
        encoding="utf8"
    )


def test_aggregate_votes_uses_review_mapping_and_rejects_tampering():
    review = {
        "title": "demo",
        "salt": "secret-salt",
        "items": [
            {"id": "v1", "a_is_candidate": True},
            {"id": "v2", "a_is_candidate": False},
            {"id": "v3", "a_is_candidate": True},
            {"id": "v4", "a_is_candidate": False},
            {"id": "v5", "a_is_candidate": True},
            {"id": "v6", "a_is_candidate": False},
            {"id": "v7", "a_is_candidate": True},
        ],
    }
    votes = {
        "title": "demo",
        "votes": [
            {"id": "v1", "vote": "a"},  # candidate win
            {"id": "v2", "vote": "a"},  # base win
            {"id": "v3", "vote": "b"},  # base win
            {"id": "v4", "vote": "b"},  # candidate win
            {"id": "v5", "vote": "tie"},
            {"id": "v6", "vote": "both_bad"},
            {"id": "v7", "vote": "skip"},
        ],
    }
    summary = ab_review.aggregate_votes(votes, review_document=review)
    assert summary["mapping_source"] == "review.json"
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
            {"id": "v1", "vote": "a"},
            {"id": "v2", "vote": "b"},
            {"id": "v3", "vote": "tie"},
            {"id": "v4", "vote": "skip"},
            {"id": "v5", "vote": "skip"},
            {"id": "v6", "vote": "skip"},
            {"id": "v7", "vote": "skip"},
        ]
    }
    summary2 = ab_review.aggregate_votes(
        candidate_favoured, review_document=review
    )
    assert summary2["candidate_wins"] == 2
    assert summary2["ties"] == 1
    assert summary2["preference_score"] == 0.8333
    assert summary2["conclusion"] == "candidate"

    # A votes file cannot flip the mapping: conflicting a_is_candidate is rejected.
    forged = {
        "votes": [
            {"id": "v1", "vote": "a", "a_is_candidate": False},
            {"id": "v2", "vote": "skip"},
            {"id": "v3", "vote": "skip"},
            {"id": "v4", "vote": "skip"},
            {"id": "v5", "vote": "skip"},
            {"id": "v6", "vote": "skip"},
            {"id": "v7", "vote": "skip"},
        ]
    }
    with pytest.raises(ab_review.AbReviewError) as conflict:
        ab_review.aggregate_votes(forged, review_document=review)
    assert "conflicts with review.json" in str(conflict.value)

    # Matching extra mapping field is ignored (review.json remains authoritative).
    matching = {
        "votes": [
            {"id": "v1", "vote": "a", "a_is_candidate": True},
            {"id": "v2", "vote": "skip"},
            {"id": "v3", "vote": "skip"},
            {"id": "v4", "vote": "skip"},
            {"id": "v5", "vote": "skip"},
            {"id": "v6", "vote": "skip"},
            {"id": "v7", "vote": "skip"},
        ]
    }
    assert (
        ab_review.aggregate_votes(matching, review_document=review)[
            "candidate_wins"
        ]
        == 1
    )

    bad_cases = [
        (
            {"votes": [{"id": "v1", "vote": "maybe"}]},
            review,
        ),
        (
            {"votes": [{"id": "v1", "vote": "a"}, {"id": "v1", "vote": "b"}]},
            review,
        ),
        (
            {"votes": [{"id": "unknown", "vote": "a"}]},
            review,
        ),
        (
            {"votes": [{"id": "v1", "vote": "a"}]},
            review,
        ),
        ({"votes": []}, review),
        ({"votes": [{"id": "v1", "vote": "a"}]}, {"items": []}),
        (
            {"votes": [{"id": "v1", "vote": "a"}]},
            {"items": [{"id": "v1"}]},
        ),
    ]
    for votes_doc, review_doc in bad_cases:
        with pytest.raises(ab_review.AbReviewError):
            ab_review.aggregate_votes(votes_doc, review_document=review_doc)


def test_blind_review_keeps_review_json_outside_html_and_blocks_ext_leak(tmp_path):
    base_png = _png(tmp_path / "base" / "one.png", "base-one")
    cand_jpg = _png(tmp_path / "cand" / "one.jpg", "cand-one")
    pairs = [
        {
            "id": "one",
            "prompt": "Ollie",
            "base_path": base_png,
            "candidate_path": cand_jpg,
        }
    ]
    out_dir = tmp_path / "safe-review"
    result = ab_review.write_review(
        pairs, out_dir=out_dir, title="Safe review", salt="safe-salt"
    )
    # Default embed mode avoids extension leaks and puts review.json elsewhere.
    assert result["embed"] is True
    assert result["images_dir"] is None
    assert "data:image/png;base64," in Path(result["html_path"]).read_text(
        encoding="utf8"
    )
    review_path = Path(result["review_json_path"])
    assert review_path.parent != out_dir
    assert not review_path.is_relative_to(out_dir)
    assert "private" in result["warning"]

    with pytest.raises(ab_review.AbReviewError) as ext_err:
        ab_review.write_review(
            pairs,
            out_dir=tmp_path / "no-embed-ext",
            title="Ext leak",
            salt="s",
            embed=False,
        )
    assert "extensions differ" in str(ext_err.value)

    same_ext_pairs = [
        {
            "id": "one",
            "prompt": "Ollie",
            "base_path": base_png,
            "candidate_path": _png(tmp_path / "cand" / "two.png", "cand-two"),
        }
    ]
    with pytest.raises(ab_review.AbReviewError) as inside_err:
        ab_review.write_review(
            same_ext_pairs,
            out_dir=tmp_path / "inside",
            title="Inside",
            salt="s",
            embed=False,
            review_out=tmp_path / "inside" / "review.json",
        )
    assert "must not be placed inside" in str(inside_err.value)

    custom_review = tmp_path / "organizer" / "secret-review.json"
    copied = ab_review.write_review(
        same_ext_pairs,
        out_dir=tmp_path / "copied",
        title="Copied",
        salt="s",
        embed=False,
        review_out=custom_review,
    )
    assert copied["images_dir"] is not None
    assert custom_review.is_file()
    assert Path(copied["review_json_path"]) == custom_review.resolve()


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
            "--salt",
            "cli-secret-salt",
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
    assert payload["embed"] is True
    assert payload["images_dir"] is None
    assert Path(payload["html_path"]).is_file()
    review_doc = json.loads(Path(payload["review_json_path"]).read_text(encoding="utf8"))
    assert not Path(payload["review_json_path"]).is_relative_to(out_dir)
    assert review_doc["total"] == 3
    assert review_doc["salt"] == "cli-secret-salt"
    assert "cli-secret-salt" not in Path(payload["html_path"]).read_text(encoding="utf8")

    votes = {
        "title": "CLI blind review",
        "votes": [
            {
                "id": item["id"],
                "vote": "a" if index % 2 == 0 else "b",
            }
            for index, item in enumerate(review_doc["items"])
        ],
    }
    expected = ab_review.aggregate_votes(votes, review_document=review_doc)
    votes_path = tmp_path / "votes.json"
    votes_path.write_text(json.dumps(votes), encoding="utf8")
    summary_path = tmp_path / "summary.json"
    aggregated = subprocess.run(
        [
            sys.executable,
            str(AB_SCRIPT),
            "--aggregate",
            str(votes_path),
            "--review",
            str(payload["review_json_path"]),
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

    missing_review = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--aggregate", str(votes_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert missing_review.returncode == 2
    assert "--review" in missing_review.stderr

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
