#!/usr/bin/env python3
"""Build an A/B blind-review page (or aggregate votes) for training samples.

The tool takes two batches of finished images (base model vs new LoRA, or any
two candidate sets), pairs them by manifest or by matching filename stem, and
writes a self-contained HTML review page:

* every pair is shown as "Image A" / "Image B" in a **secret-salted randomized
  order** derived from ``sha256(salt:pair_id)``; the salt and the side mapping
  are stored only in the organiser's ``review.json`` and are never embedded in
  the HTML/JS,
* the reviewer records votes (A better / B better / tie / both bad / skip)
  in the browser (localStorage) with a progress counter; the page summary only
  shows raw A/B counts and never reveals which side is the candidate,
* the exported ``votes.json`` contains only ``{"title", "votes": [{"id",
  "vote"}]}`` (no mapping, no derived candidate/base win rates);
* ``--aggregate votes.json --review review.json`` recomputes candidate/base
  win rates offline using the organiser-only mapping; if a votes file carries
  an ``a_is_candidate`` field that conflicts with ``review.json`` it fails.

Usage (build a page from a manifest or two directories)::

    python scripts/adapters/training_ab_blind_review.py \\
        --manifest pairs.json --out-dir out/blind --title "Ollie A/B" \\
        --salt <organiser-secret>   # optional; random secret salt by default

    python scripts/adapters/training_ab_blind_review.py \\
        --base-dir base/ --candidate-dir lora/ --out-dir out/blind --embed

    python scripts/adapters/training_ab_blind_review.py \\
        --aggregate votes.json --review review.json --summary-out summary.json

Manifest format (relative paths resolve against the manifest directory)::

    {"pairs": [
      {"id": "sample_01", "prompt": "...",
       "base_image": "base/01.png", "candidate_image": "lora/01.png"}
    ]}

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import secrets
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
VOTE_CHOICES = ("a", "b", "tie", "both_bad", "skip")


class AbReviewError(Exception):
    pass


def _image_extension(path: Path) -> str:
    return path.suffix.lower()


def _is_image(path: Path) -> bool:
    return path.is_file() and _image_extension(path) in IMAGE_EXTS


def _pair_id(index: int, raw: Any) -> str:
    text = str(raw or "").strip()
    return text or f"pair_{index + 1:03d}"


def load_manifest_pairs(manifest_path: str | Path) -> list[dict[str, Any]]:
    path = Path(manifest_path).expanduser().resolve()
    if not path.is_file():
        raise AbReviewError(f"manifest does not exist: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise AbReviewError(f"manifest is invalid JSON: {exc}") from None
    if isinstance(document, list):
        raw_pairs: Any = document
    elif isinstance(document, Mapping):
        raw_pairs = None
        for key in ("pairs", "samples", "items", "sample_pairs"):
            value = document.get(key)
            if isinstance(value, list):
                raw_pairs = value
                break
    else:
        raw_pairs = None
    if not isinstance(raw_pairs, list) or not raw_pairs:
        raise AbReviewError("manifest must contain a non-empty pairs/samples list")
    base_dir = path.parent
    pairs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_pairs):
        if not isinstance(item, Mapping):
            raise AbReviewError(f"manifest pair {index} must be an object")
        pair_id = _pair_id(index, item.get("id"))
        if pair_id in seen_ids:
            raise AbReviewError(f"duplicate pair id in manifest: {pair_id!r}")
        seen_ids.add(pair_id)
        base_raw = item.get("base_image") or item.get("base")
        candidate_raw = (
            item.get("candidate_image")
            or item.get("candidate")
            or item.get("lora_image")
            or item.get("lora")
        )
        if not base_raw or not candidate_raw:
            raise AbReviewError(
                f"manifest pair {pair_id!r} needs base_image and candidate_image"
            )
        base_path = Path(str(base_raw)).expanduser()
        if not base_path.is_absolute():
            base_path = (base_dir / base_path).resolve()
        candidate_path = Path(str(candidate_raw)).expanduser()
        if not candidate_path.is_absolute():
            candidate_path = (base_dir / candidate_path).resolve()
        if not _is_image(base_path):
            raise AbReviewError(
                f"base_image is missing or not a supported image: {base_path}"
            )
        if not _is_image(candidate_path):
            raise AbReviewError(
                f"candidate_image is missing or not a supported image: {candidate_path}"
            )
        prompt = item.get("prompt")
        pairs.append(
            {
                "id": pair_id,
                "prompt": str(prompt).strip() if isinstance(prompt, str) else "",
                "base_path": base_path,
                "candidate_path": candidate_path,
            }
        )
    return pairs


def load_directory_pairs(
    base_dir: str | Path, candidate_dir: str | Path
) -> list[dict[str, Any]]:
    base_root = Path(base_dir).expanduser().resolve()
    candidate_root = Path(candidate_dir).expanduser().resolve()
    if not base_root.is_dir():
        raise AbReviewError(f"base directory does not exist: {base_root}")
    if not candidate_root.is_dir():
        raise AbReviewError(f"candidate directory does not exist: {candidate_root}")

    def collect(root: Path) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
            if not _is_image(child):
                continue
            stem = child.stem.lower()
            if stem in found:
                raise AbReviewError(
                    f"ambiguous duplicate stem {stem!r} in {root} "
                    f"({found[stem].name} and {child.name})"
                )
            found[stem] = child
        return found

    base_files = collect(base_root)
    candidate_files = collect(candidate_root)
    if not base_files:
        raise AbReviewError(f"no images found in base directory: {base_root}")
    if not candidate_files:
        raise AbReviewError(
            f"no images found in candidate directory: {candidate_root}"
        )
    missing_candidates = sorted(set(base_files) - set(candidate_files))
    missing_bases = sorted(set(candidate_files) - set(base_files))
    if missing_candidates or missing_bases:
        raise AbReviewError(
            "image sets do not match by filename stem: "
            f"missing_candidates={missing_candidates[:5]} "
            f"missing_bases={missing_bases[:5]}"
        )
    pairs: list[dict[str, Any]] = []
    for stem in sorted(base_files):
        pairs.append(
            {
                "id": stem,
                "prompt": "",
                "base_path": base_files[stem],
                "candidate_path": candidate_files[stem],
            }
        )
    return pairs


def candidate_is_a_for(pair_id: str, salt: Any) -> bool:
    """Deterministic secret-salted blind order; True means Image A is candidate."""

    digest = hashlib.sha256(f"{salt}:{pair_id}".encode()).digest()
    return bool(digest[0] & 1)


def prepare_items(pairs: Sequence[Mapping[str, Any]], salt: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for pair in pairs:
        pair_id = str(pair["id"])
        candidate_is_a = candidate_is_a_for(pair_id, salt)
        items.append(
            {
                "id": pair_id,
                "prompt": str(pair.get("prompt") or ""),
                "base_path": Path(str(pair["base_path"])),
                "candidate_path": Path(str(pair["candidate_path"])),
                "candidate_is_a": candidate_is_a,
            }
        )
    return items


def _data_uri(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise AbReviewError(f"unsupported image header: {path}")
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _script_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def _html_escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { color-scheme: light; --ok: #1a7f37; --bad: #b42318; --muted: #667085; --line: #d0d5dd; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         margin: 0; padding: 20px; max-width: 1400px; margin-inline: auto; background: #f8fafc; color: #101828; }
  h1 { font-size: 22px; margin: 0 0 8px; }
  .hint { color: var(--muted); font-size: 13px; line-height: 1.6; margin: 0 0 14px; }
  .bar { position: sticky; top: 0; z-index: 10; display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
         background: #f8fafc; padding: 10px 0; border-bottom: 1px solid var(--line); margin-bottom: 16px; }
  .bar strong { font-variant-numeric: tabular-nums; }
  button { border: 1px solid var(--line); background: #fff; border-radius: 8px; padding: 7px 12px; cursor: pointer;
           font-size: 13px; color: #101828; }
  button:hover { border-color: #475467; }
  button.active { background: #101828; color: #fff; border-color: #101828; }
  button[data-choice="a"].active, button[data-choice="b"].active { background: var(--ok); border-color: var(--ok); }
  button[data-choice="both_bad"].active { background: var(--bad); border-color: var(--bad); }
  button.primary { background: #155eef; color: #fff; border-color: #155eef; }
  .item { background: #fff; border: 1px solid var(--line); border-radius: 12px; padding: 14px; margin-bottom: 16px; }
  .item-head { display: flex; justify-content: space-between; gap: 10px; align-items: baseline; margin-bottom: 8px; }
  .item-id { font-weight: 600; font-size: 14px; }
  .item-status { color: var(--muted); font-size: 12px; }
  .prompt { color: #344054; font-size: 13px; margin: 0 0 10px; white-space: pre-wrap; }
  .pair { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  figure { margin: 0; border: 1px solid var(--line); border-radius: 10px; padding: 8px; background: #f9fafb; }
  figcaption { font-weight: 700; font-size: 13px; margin-bottom: 6px; }
  img { width: 100%; height: auto; max-height: 460px; object-fit: contain; display: block; background: #fff;
        border-radius: 6px; }
  .choices { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .summary { background: #fff; border: 1px solid var(--line); border-radius: 12px; padding: 16px; margin-top: 16px; }
  .summary table { border-collapse: collapse; margin: 10px 0; font-size: 13px; }
  .summary td, .summary th { border: 1px solid var(--line); padding: 5px 9px; text-align: left; }
  .summary pre { background: #0b1220; color: #e2e8f0; padding: 12px; border-radius: 8px; overflow: auto;
                 font-size: 12px; max-height: 360px; }
  .hidden { display: none; }
  @media (max-width: 760px) { .pair { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<h1>__TITLE__</h1>
<p class="hint">盲评说明：每一对图片以随机顺序显示为 <strong>Image A</strong> / <strong>Image B</strong>。请分别查看两张图并投票；进度保存在本浏览器（localStorage）。本页只汇总 A/B 的票数，不会显示图片身份映射；完成后下载 votes.json 交给组织者，由组织者用 review.json 汇总胜率。</p>
<div class="bar">
  <strong id="progress">0 / __COUNT__</strong>
  <button id="show-summary" class="primary" type="button">查看票数</button>
  <button id="download-votes" type="button">下载 votes.json</button>
  <button id="reset" type="button">重置投票</button>
</div>
<main id="items"></main>
<section id="summary" class="summary hidden">
  <h2>A / B 票数（不含身份映射）</h2>
  <div id="summary-body"></div>
  <pre id="summary-json"></pre>
</section>
<script>
const REVIEW = __REVIEW_JSON__;
const ITEMS = __ITEMS_JSON__;
const CHOICES = __CHOICES_JSON__;
const CHOICE_LABELS = { a: "Image A 更好", b: "Image B 更好", tie: "平手", both_bad: "两者都差", skip: "跳过" };
const STORAGE_KEY = __STORAGE_KEY__;
let state = {};

function loadState() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    if (parsed && typeof parsed === "object") state = parsed;
  } catch (err) { state = {}; }
}

function saveState() {
  try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (err) {}
}

function votedCount() {
  return Object.keys(state).filter(function (key) {
    return CHOICES.indexOf(state[key]) >= 0;
  }).length;
}

function decidedCount() {
  return Object.keys(state).filter(function (key) {
    const value = state[key];
    return value === "a" || value === "b" || value === "tie" || value === "both_bad";
  }).length;
}

function updateProgress() {
  document.getElementById("progress").textContent = votedCount() + " / " + ITEMS.length;
}

function vote(index, choice) {
  state[String(index)] = choice;
  saveState();
  updateItem(index);
  updateProgress();
}

function updateItem(index) {
  const itemEl = document.querySelector('[data-item-index="' + index + '"]');
  if (!itemEl) return;
  const current = state[String(index)] || "";
  itemEl.querySelectorAll("button[data-choice]").forEach(function (button) {
    button.classList.toggle("active", button.getAttribute("data-choice") === current);
  });
  const status = itemEl.querySelector(".item-status");
  status.textContent = current ? ("已记录：" + (CHOICE_LABELS[current] || current)) : "未投票";
}

function renderItems() {
  const root = document.getElementById("items");
  ITEMS.forEach(function (item, index) {
    const section = document.createElement("section");
    section.className = "item";
    section.setAttribute("data-item-index", String(index));
    const head = document.createElement("div");
    head.className = "item-head";
    const idEl = document.createElement("span");
    idEl.className = "item-id";
    idEl.textContent = "样本 " + (index + 1) + " / " + ITEMS.length + " · " + item.id;
    const statusEl = document.createElement("span");
    statusEl.className = "item-status";
    statusEl.textContent = "未投票";
    head.appendChild(idEl);
    head.appendChild(statusEl);
    section.appendChild(head);
    if (item.prompt) {
      const promptEl = document.createElement("p");
      promptEl.className = "prompt";
      promptEl.textContent = item.prompt;
      section.appendChild(promptEl);
    }
    const pair = document.createElement("div");
    pair.className = "pair";
    [["A", item.aSrc], ["B", item.bSrc]].forEach(function (entry) {
      const figure = document.createElement("figure");
      const caption = document.createElement("figcaption");
      caption.textContent = "Image " + entry[0];
      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = "Image " + entry[0];
      img.src = entry[1];
      figure.appendChild(caption);
      figure.appendChild(img);
      pair.appendChild(figure);
    });
    section.appendChild(pair);
    const choices = document.createElement("div");
    choices.className = "choices";
    CHOICES.forEach(function (choice) {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("data-choice", choice);
      button.textContent = CHOICE_LABELS[choice] || choice;
      button.addEventListener("click", function () { vote(index, choice); });
      choices.appendChild(button);
    });
    section.appendChild(choices);
    root.appendChild(section);
    updateItem(index);
  });
}

function computeCounts() {
  const counts = { a: 0, b: 0, tie: 0, both_bad: 0, skip: 0 };
  ITEMS.forEach(function (_item, index) {
    const raw = state[String(index)] || "skip";
    const choice = CHOICES.indexOf(raw) >= 0 ? raw : "skip";
    counts[choice] += 1;
  });
  const voted = ITEMS.length - counts.skip;
  return {
    total: ITEMS.length,
    voted: voted,
    decided: decidedCount(),
    counts: counts
  };
}

function buildVotesDocument() {
  const votes = ITEMS.map(function (item, index) {
    const raw = state[String(index)] || "skip";
    const vote = CHOICES.indexOf(raw) >= 0 ? raw : "skip";
    return { id: item.id, vote: vote };
  });
  return { title: REVIEW.title, votes: votes };
}

function renderSummary() {
  const summary = computeCounts();
  const body = document.getElementById("summary-body");
  const rows = [
    ["总样本数", summary.total],
    ["已投票（非跳过）", summary.voted],
    ["已判定（a/b/tie/both_bad）", summary.decided],
    ["Image A 更好", summary.counts.a],
    ["Image B 更好", summary.counts.b],
    ["平手", summary.counts.tie],
    ["两者都差", summary.counts.both_bad],
    ["跳过", summary.counts.skip]
  ];
  let table = "<table><tbody>";
  rows.forEach(function (row) {
    table += "<tr><th>" + row[0] + "</th><td>" + row[1] + "</td></tr>";
  });
  table += "</tbody></table>";
  body.innerHTML = table;
  document.getElementById("summary-json").textContent = JSON.stringify(buildVotesDocument(), null, 2);
  document.getElementById("summary").classList.remove("hidden");
}

function downloadVotes() {
  const doc = buildVotesDocument();
  const blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "votes.json";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function resetVotes() {
  if (!window.confirm("确定清空当前浏览器里的所有投票？")) return;
  state = {};
  saveState();
  ITEMS.forEach(function (_item, index) { updateItem(index); });
  updateProgress();
  document.getElementById("summary").classList.add("hidden");
}

loadState();
renderItems();
updateProgress();
document.getElementById("show-summary").addEventListener("click", renderSummary);
document.getElementById("download-votes").addEventListener("click", downloadVotes);
document.getElementById("reset").addEventListener("click", resetVotes);
</script>
</body>
</html>
"""


def render_html(
    items: Sequence[Mapping[str, Any]],
    *,
    title: str,
    refs: Sequence[Mapping[str, str]],
) -> str:
    js_items = []
    for item, ref in zip(items, refs, strict=True):
        js_items.append(
            {
                "id": item["id"],
                "prompt": item["prompt"],
                "aSrc": ref["a"],
                "bSrc": ref["b"],
            }
        )
    storage_key = (
        "tela_ab_blind_review:"
        + hashlib.sha256(
            (title + "|" + "|".join(str(item["id"]) for item in js_items)).encode()
        ).hexdigest()[:16]
    )
    review_json = _script_json({"title": title, "total": len(js_items)})
    items_json = _script_json(js_items)
    choices_json = _script_json(list(VOTE_CHOICES))
    storage_json = _script_json(storage_key)
    return (
        _HTML_TEMPLATE.replace("__TITLE__", _html_escape(title))
        .replace("__COUNT__", str(len(js_items)))
        .replace("__REVIEW_JSON__", review_json)
        .replace("__ITEMS_JSON__", items_json)
        .replace("__CHOICES_JSON__", choices_json)
        .replace("__STORAGE_KEY__", storage_json)
    )


def write_review(
    pairs: Sequence[Mapping[str, Any]],
    *,
    out_dir: str | Path,
    title: str,
    salt: str | None = None,
    embed: bool = True,
    review_out: str | Path | None = None,
) -> dict[str, Any]:
    if not pairs:
        raise AbReviewError("no pairs to render")
    resolved_salt = str(salt).strip() if salt is not None else ""
    if not resolved_salt:
        resolved_salt = secrets.token_hex(16)
    out_root = Path(out_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    if review_out is not None:
        review_path = Path(review_out).expanduser().resolve()
    else:
        organizer_name = f"{out_root.name}.organizer"
        review_path = out_root.parent / organizer_name / "review.json"
    if review_path.is_relative_to(out_root):
        raise AbReviewError(
            "review.json contains the secret salt/A-B mapping and must not be "
            "placed inside the reviewer HTML output directory; pass --review-out "
            "to a separate directory"
        )
    items = prepare_items(pairs, resolved_salt)
    refs: list[dict[str, str]] = []
    image_dir = out_root / "images"
    if embed:
        for item in items:
            candidate_src = _data_uri(item["candidate_path"])
            base_src = _data_uri(item["base_path"])
            if item["candidate_is_a"]:
                refs.append({"a": candidate_src, "b": base_src})
            else:
                refs.append({"a": base_src, "b": candidate_src})
    else:
        image_dir.mkdir(parents=True, exist_ok=True)
        for index, item in enumerate(items):
            base_ext = _image_extension(item["base_path"])
            candidate_ext = _image_extension(item["candidate_path"])
            if base_ext != candidate_ext:
                raise AbReviewError(
                    "base and candidate image extensions differ "
                    f"({base_ext} vs {candidate_ext}); use default embedded mode "
                    "or normalize extensions so file names cannot leak the side"
                )
            if item["candidate_is_a"]:
                a_source, a_ext = item["candidate_path"], candidate_ext
                b_source, b_ext = item["base_path"], base_ext
            else:
                a_source, a_ext = item["base_path"], base_ext
                b_source, b_ext = item["candidate_path"], candidate_ext
            a_name = f"item_{index + 1:03d}_a{a_ext}"
            b_name = f"item_{index + 1:03d}_b{b_ext}"
            (image_dir / a_name).write_bytes(a_source.read_bytes())
            (image_dir / b_name).write_bytes(b_source.read_bytes())
            refs.append({"a": f"images/{a_name}", "b": f"images/{b_name}"})
    html_text = render_html(items, title=title, refs=refs)
    html_path = out_root / "blind_review.html"
    html_path.write_text(html_text, encoding="utf8", newline="\n")
    review_doc = {
        "title": title,
        "salt": resolved_salt,
        "total": len(items),
        "items": [],
    }
    for index, item in enumerate(items):
        item_doc: dict[str, Any] = {
            "id": item["id"],
            "prompt": item["prompt"],
            "base_image": str(item["base_path"]),
            "candidate_image": str(item["candidate_path"]),
            "a_is_candidate": bool(item["candidate_is_a"]),
        }
        if not embed:
            item_doc["a_ref"] = refs[index]["a"]
            item_doc["b_ref"] = refs[index]["b"]
        review_doc["items"].append(item_doc)
    review_path.parent.mkdir(parents=True, exist_ok=True)
    review_path.write_text(
        json.dumps(review_doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
        newline="\n",
    )
    try:
        review_path.chmod(0o600)
    except OSError:
        pass
    return {
        "html_path": str(html_path),
        "review_json_path": str(review_path),
        "images_dir": str(image_dir) if not embed else None,
        "count": len(items),
        "title": title,
        "embed": bool(embed),
        "warning": (
            "review.json contains the secret salt and A/B mapping; keep it "
            "private and never send it to reviewers with blind_review.html"
        ),
    }


def _review_mapping(review_document: Any) -> tuple[dict[str, bool], str | None]:
    if not isinstance(review_document, Mapping):
        raise AbReviewError("review.json must be an object with an items list")
    items = review_document.get("items")
    if not isinstance(items, list) or not items:
        raise AbReviewError("review.json must contain a non-empty items list")
    mapping: dict[str, bool] = {}
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise AbReviewError(f"review.json item {index} must be an object")
        pair_id = str(item.get("id") or "").strip()
        if not pair_id:
            raise AbReviewError(f"review.json item {index} has an empty id")
        if pair_id in mapping:
            raise AbReviewError(f"duplicate id in review.json: {pair_id!r}")
        mapping_value = item.get("a_is_candidate")
        if not isinstance(mapping_value, bool):
            raise AbReviewError(
                f"review.json item {pair_id!r} is missing boolean a_is_candidate"
            )
        mapping[pair_id] = mapping_value
    title = review_document.get("title")
    return mapping, str(title) if isinstance(title, str) else None


def aggregate_votes(
    votes_document: Any,
    *,
    review_document: Any,
) -> dict[str, Any]:
    if not isinstance(votes_document, Mapping):
        raise AbReviewError("votes.json must be an object with a votes list")
    votes_raw = votes_document.get("votes")
    if not isinstance(votes_raw, list) or not votes_raw:
        raise AbReviewError("votes.json must contain a non-empty votes list")
    mapping, review_title = _review_mapping(review_document)
    counts = {"a": 0, "b": 0, "tie": 0, "both_bad": 0, "skip": 0}
    candidate_wins = 0
    base_wins = 0
    ties = 0
    both_bad = 0
    skipped = 0
    seen_ids: set[str] = set()
    for index, entry in enumerate(votes_raw):
        if not isinstance(entry, Mapping):
            raise AbReviewError(f"vote entry {index} must be an object")
        pair_id = str(entry.get("id") or "").strip()
        if not pair_id:
            raise AbReviewError(f"vote entry {index} is missing id")
        if pair_id in seen_ids:
            raise AbReviewError(f"duplicate vote for id {pair_id!r}")
        if pair_id not in mapping:
            raise AbReviewError(f"vote id {pair_id!r} is not present in review.json")
        seen_ids.add(pair_id)
        raw_vote = str(entry.get("vote") or "skip").strip().lower()
        if raw_vote not in VOTE_CHOICES:
            raise AbReviewError(f"invalid vote {raw_vote!r} for entry {index}")
        counts[raw_vote] += 1
        if raw_vote == "skip":
            skipped += 1
            continue
        if raw_vote == "both_bad":
            both_bad += 1
            continue
        if "a_is_candidate" in entry:
            declared = entry.get("a_is_candidate")
            if not isinstance(declared, bool) or declared != mapping[pair_id]:
                raise AbReviewError(
                    f"vote entry {pair_id!r} a_is_candidate conflicts with review.json"
                )
        if raw_vote == "tie":
            ties += 1
            continue
        voted_a = raw_vote == "a"
        if voted_a == mapping[pair_id]:
            candidate_wins += 1
        else:
            base_wins += 1
    missing = sorted(set(mapping) - seen_ids)
    if missing:
        raise AbReviewError(
            f"votes.json is missing votes for review ids: {missing[:5]}"
        )
    total = len(votes_raw)
    decided = total - skipped
    scored = candidate_wins + base_wins + ties
    preference = (candidate_wins + 0.5 * ties) / scored if scored else None
    if preference is None:
        conclusion = "undecided"
    elif preference > 0.5:
        conclusion = "candidate"
    elif preference < 0.5:
        conclusion = "base"
    else:
        conclusion = "tie"
    title = votes_document.get("title")
    return {
        "title": str(title) if isinstance(title, str) else (review_title or ""),
        "total": total,
        "voted": total,
        "decided": decided,
        "counts": counts,
        "candidate_wins": candidate_wins,
        "base_wins": base_wins,
        "ties": ties,
        "both_bad": both_bad,
        "skipped": skipped,
        "scored": scored,
        "candidate_win_rate": round(candidate_wins / scored, 4) if scored else None,
        "base_win_rate": round(base_wins / scored, 4) if scored else None,
        "tie_rate": round(ties / scored, 4) if scored else None,
        "preference_score": round(preference, 4) if preference is not None else None,
        "conclusion": conclusion,
        "mapping_source": "review.json",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build an A/B blind-review HTML page or aggregate votes"
    )
    parser.add_argument("--manifest", help="pairs manifest JSON")
    parser.add_argument("--base-dir", help="directory of base-batch images")
    parser.add_argument("--candidate-dir", help="directory of candidate-batch images")
    parser.add_argument("--out-dir", help="output directory for blind_review.html")
    parser.add_argument(
        "--salt",
        help="organiser secret salt for deterministic A/B order (random by default; stored only in review.json)",
    )
    parser.add_argument(
        "--title", default="Tela training A/B blind review", help="page title"
    )
    parser.add_argument(
        "--embed",
        action="store_true",
        help="(default) embed images as data URIs (single-file HTML)",
    )
    parser.add_argument(
        "--no-embed",
        action="store_true",
        help="copy images to out-dir/images instead of embedding (extensions must match)",
    )
    parser.add_argument(
        "--review-out",
        help=(
            "organizer review.json path; defaults to <out-dir>.organizer/review.json "
            "outside the reviewer HTML directory"
        ),
    )
    parser.add_argument(
        "--aggregate",
        help="path to a votes.json file; print summary JSON instead of building a page",
    )
    parser.add_argument(
        "--review",
        help="organiser review.json path (required with --aggregate; source of A/B mapping)",
    )
    parser.add_argument("--summary-out", help="optional path to write the summary JSON")
    return parser


def _load_json_file(path_raw: str, label: str) -> Any:
    path = Path(path_raw).expanduser().resolve()
    if not path.is_file():
        raise AbReviewError(f"{label} does not exist: {path}")
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise AbReviewError(f"{label} is invalid JSON: {exc}") from None


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.aggregate:
            if not args.review:
                raise AbReviewError("--aggregate requires --review review.json")
            votes_document = _load_json_file(args.aggregate, "votes file")
            review_document = _load_json_file(args.review, "review file")
            summary = aggregate_votes(
                votes_document, review_document=review_document
            )
            text = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True)
            if args.summary_out:
                target = Path(args.summary_out).expanduser()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text + "\n", encoding="utf8", newline="\n")
            print(text, flush=True)
            return 0
        if not args.out_dir:
            raise AbReviewError("--out-dir is required to build a blind review page")
        if args.manifest:
            pairs = load_manifest_pairs(args.manifest)
        elif args.base_dir and args.candidate_dir:
            pairs = load_directory_pairs(args.base_dir, args.candidate_dir)
        else:
            raise AbReviewError(
                "provide --manifest or both --base-dir and --candidate-dir"
            )
        result = write_review(
            pairs,
            out_dir=args.out_dir,
            title=args.title,
            salt=args.salt,
            embed=not args.no_embed,
            review_out=args.review_out,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
        return 0
    except AbReviewError as exc:
        print(f"training_ab_blind_review: {exc}", file=sys.stderr, flush=True)
        return 2
    except Exception as exc:  # pragma: no cover - defensive
        print(
            f"training_ab_blind_review: unexpected {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
