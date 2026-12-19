"""Dataset, dataset item (approved-source filtering) and immutable snapshot logic."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from . import adapters as training_adapters
from .common import (
    atomic_write_text,
    canonical_hash,
    check_series,
    dumps,
    load_json,
    now_iso,
    redact,
    safe_component,
)
from .serializers import serialize_dataset, serialize_item

VISIBLE = "(? IS NULL OR {col} IN (SELECT value FROM json_each(?)))"


def _uuid(prefix: str) -> str:
    return prefix + uuid4().hex


def fetch_dataset(db, dataset_id: str, user: Principal):
    row = db.execute("SELECT * FROM dataset WHERE id=?", (dataset_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="dataset", id=dataset_id)
    check_series(user, row["series_id"])
    return row


def fetch_items(db, dataset_id: str) -> list[Any]:
    return db.execute(
        "SELECT * FROM dataset_item WHERE dataset_id=? ORDER BY created_at, id",
        (dataset_id,),
    ).fetchall()


def create_dataset(db, user: Principal, body) -> dict[str, Any]:
    if body.series_id is not None:
        check_series(user, body.series_id)
    dataset_id = _uuid("ds_")
    now = now_iso()
    license_name = body.license if body.license is not None else "unspecified"
    consent_json = dumps(body.consent) if body.consent is not None else None
    db.execute(
        "INSERT INTO dataset(id,manifest_path,status,name,series_id,kind,description,license,"
        "consent_json,item_count,manifest_hash,manifest_json,frozen_at,version,created_by,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            dataset_id,
            None,
            "draft",
            body.name,
            body.series_id,
            body.kind.value,
            body.description,
            license_name,
            consent_json,
            0,
            None,
            None,
            None,
            1,
            user.agent,
            now,
            now,
        ),
    )
    events.append(
        db,
        "dataset.created",
        dataset_id,
        {
            "dataset_id": dataset_id,
            "name": body.name,
            "kind": body.kind.value,
            "series_id": body.series_id,
            "license": license_name,
            "created_by": user.agent,
        },
        body.series_id,
    )
    row = fetch_dataset(db, dataset_id, user)
    return serialize_dataset(row, [])


def list_datasets(db, user: Principal) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT d.*, "
        "(SELECT COUNT(*) FROM dataset_item i WHERE i.dataset_id=d.id) AS calc_item_count, "
        "(SELECT COUNT(*) FROM dataset_item i WHERE i.dataset_id=d.id "
        " AND COALESCE(i.negative,0)=0 AND COALESCE(i.split,'train')='train') AS calc_train_count, "
        "(SELECT COUNT(*) FROM dataset_item i WHERE i.dataset_id=d.id "
        " AND COALESCE(i.split,'train')='val') AS calc_val_count, "
        "(SELECT COUNT(*) FROM dataset_item i WHERE i.dataset_id=d.id "
        " AND COALESCE(i.negative,0)=1) AS calc_negative_count "
        "FROM dataset d WHERE (? IS NULL OR d.series_id IN (SELECT value FROM json_each(?))) "
        "ORDER BY d.created_at DESC, d.id",
        (user.series, user.series),
    ).fetchall()
    result = []
    for raw in rows:
        data = dict(raw)
        data["item_count"] = data.get("calc_item_count", 0)
        data["train_count"] = data.get("calc_train_count", 0)
        data["val_count"] = data.get("calc_val_count", 0)
        data["negative_count"] = data.get("calc_negative_count", 0)
        result.append(serialize_dataset(data))
    return result


def get_dataset(db, user: Principal, dataset_id: str) -> dict[str, Any]:
    row = fetch_dataset(db, dataset_id, user)
    items = fetch_items(db, dataset_id)
    return serialize_dataset(row, items)


def _db_source_fallback(db, source_type: str, source_id: str):
    """Resolve a render/ff source from the core render + review tables.

    Injected fake source lookups remain the primary path; this fallback lets
    the default wiring use approved core renders without extra glue.
    """

    if source_type not in ("render", "ff"):
        return None
    row = db.execute("SELECT * FROM render WHERE id=?", (source_id,)).fetchone()
    if row is None:
        return None
    render = dict(row)
    review = db.execute(
        "SELECT * FROM review WHERE subject_type='render' AND subject_id=? "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (source_id,),
    ).fetchone()
    verdict = None
    review_id = None
    pass_flagged = False
    approved = False
    if review is not None:
        review_data = dict(review)
        review_id = review_data.get("id")
        verdict_raw = review_data.get("verdict")
        verdict = str(verdict_raw).strip().lower() if verdict_raw is not None else None
        tags = _review_tags(review_data)
        pass_flagged = verdict == "pass-flagged" or "pass-flagged" in tags
        status = str(review_data.get("status") or "").strip().lower()
        approved = verdict == "pass" and not pass_flagged and status not in (
            "pending",
            "shadow",
            "superseded",
        )
    try:
        version = int(render.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    return training_adapters.normalize_source(
        {
            "source_type": source_type,
            "source_id": source_id,
            "approved": approved,
            "verdict": verdict,
            "pass_flagged": pass_flagged,
            "redone": version > 1,
            "rejected": verdict in ("fail", "rejected", "reject"),
            "path": render.get("path"),
            "source_review_id": review_id,
            "license": None,
        },
        source_type,
        source_id,
    )


def _lookup_source(db, adapters, source_type: str, source_id: str):
    lookup = getattr(adapters, "source_lookup", None)
    if lookup is None:
        return None
    try:
        if callable(lookup) and not hasattr(lookup, "lookup"):
            raw = lookup(source_type, source_id)
        elif hasattr(lookup, "lookup"):
            raw = lookup.lookup(source_type, source_id)
        elif callable(lookup):
            raw = lookup(source_type, source_id)
        else:
            raw = None
    except Error:
        raise
    except Exception as exc:  # pragma: no cover - defensive for injected lookups
        raise Error(
            "source_lookup_failed",
            502,
            source_type=source_type,
            source_id=source_id,
            detail=str(exc)[:200],
        ) from exc
    record = training_adapters.normalize_source(raw, source_type, source_id)
    if record is None:
        record = _db_source_fallback(db, source_type, source_id)
    return record


def _review_row(db, review_id: str):
    return db.execute("SELECT * FROM review WHERE id=?", (review_id,)).fetchone()


def _review_tags(data: Mapping[str, Any]) -> list[str]:
    raw = data.get("tags")
    if raw is None:
        return []
    parsed = load_json(raw, None)
    if isinstance(parsed, list):
        return [str(item).strip() for item in parsed]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        return [part.strip() for part in text.split(",") if part.strip()]
    return [str(raw)]


def _validate_review(db, review_id: str, *, negative: bool) -> list[str]:
    row = _review_row(db, review_id)
    if row is None:
        return ["source_review_not_found"]
    data = dict(row)
    verdict_raw = data.get("verdict")
    verdict = str(verdict_raw).strip().lower() if verdict_raw is not None else None
    tags = _review_tags(data)
    flagged = verdict == "pass-flagged" or "pass-flagged" in tags
    status_raw = data.get("status")
    status = str(status_raw).strip().lower() if status_raw is not None else None
    reasons: list[str] = []
    if status in ("pending", "shadow", "superseded"):
        reasons.append("source_review_not_approved")
    if negative:
        if flagged:
            reasons.append("source_review_pass_flagged")
        elif verdict in ("fail", "rejected"):
            pass
        else:
            reasons.append("source_review_not_rejected")
    else:
        if flagged:
            reasons.append("source_review_pass_flagged")
        elif verdict == "pass":
            pass
        elif verdict in ("fail", "unsure", "rejected"):
            reasons.append("source_review_rejected")
        else:
            reasons.append("source_review_not_approved")
    return list(dict.fromkeys(reasons))


def _compute_sha256(record, body_path: str | None) -> str:
    if record.sha256:
        text = str(record.sha256).strip().lower()
        if text:
            return text
    if record.content is not None:
        data = record.content
        if isinstance(data, str):
            data = data.encode("utf8")
        if isinstance(data, (bytes, bytearray)):
            return hashlib.sha256(bytes(data)).hexdigest()
    seed = f"{record.source_type}:{record.source_id}:{body_path or record.path or ''}"
    return hashlib.sha256(seed.encode("utf8")).hexdigest()


def add_item(request, db, user: Principal, dataset_id: str, body) -> dict[str, Any]:
    dataset = fetch_dataset(db, dataset_id, user)
    if (dataset["status"] or "draft") == "frozen":
        raise Error(
            "dataset_frozen",
            409,
            dataset_id=dataset_id,
            dataset_status="frozen",
            manifest_hash=dataset["manifest_hash"],
        )

    adapters = request.app.state.training_adapters
    record = _lookup_source(db, adapters, body.source_type.value, body.source_id)
    if record is None:
        raise Error(
            "source_not_eligible",
            422,
            source_type=body.source_type.value,
            source_id=body.source_id,
            reasons=["source_not_found"],
        )

    reasons: list[str] = []
    if body.negative:
        rejected = bool(record.rejected or record.verdict in ("fail", "rejected", "reject"))
        if not rejected:
            reasons.append("source_not_rejected")
        if record.approved and not rejected:
            reasons.append("source_approved_not_rejected")
    else:
        if record.pass_flagged or record.verdict == "pass-flagged":
            reasons.append("source_pass_flagged")
        if record.redone or record.stale or record.retake_count > 0:
            reasons.append("source_redone")
        if record.rejected or record.verdict in ("fail", "unsure", "rejected", "reject"):
            reasons.append("source_review_rejected")
        if not record.approved:
            reasons.append("source_not_approved")

    effective_review_id = body.source_review_id or record.source_review_id
    if effective_review_id:
        review_reasons = _validate_review(db, effective_review_id, negative=body.negative)
        reasons.extend(review_reasons)

    reasons = list(dict.fromkeys(reasons))
    if reasons:
        raise Error(
            "source_not_eligible",
            422,
            source_type=body.source_type.value,
            source_id=body.source_id,
            source_review_id=effective_review_id,
            reasons=reasons,
        )

    if body.negative:
        split = body.split.value if body.split is not None else "val"
        if split == "train":
            raise Error(
                "negative_cannot_train",
                422,
                fields=["split"],
                reason="negative samples are eval-only (val split)",
            )
    else:
        split = body.split.value if body.split is not None else "train"

    path = body.path or record.path
    sha256 = _compute_sha256(record, body.path)
    if not path:
        path = f"training/datasets/{dataset_id}/items/{record.source_type}/{record.source_id}"
    duplicate = db.execute(
        "SELECT id, sha256, source_type, source_id FROM dataset_item "
        "WHERE dataset_id=? AND (sha256=? OR (source_type=? AND source_id=?)) LIMIT 1",
        (dataset_id, sha256, record.source_type, record.source_id),
    ).fetchone()
    if duplicate is not None:
        raise Error(
            "duplicate_item",
            409,
            dataset_id=dataset_id,
            existing_item_id=duplicate["id"],
            sha256=sha256,
            source_type=record.source_type,
            source_id=record.source_id,
        )

    item_id = _uuid("dsi_")
    now = now_iso()
    license_name = record.license or dataset["license"]
    consent_value = record.consent if record.consent is not None else load_json(dataset["consent_json"], None)
    source_meta = {
        **record.meta,
        "verdict": record.verdict,
        "approved": record.approved,
        "pass_flagged": record.pass_flagged,
        "redone": record.redone,
        "rejected": record.rejected,
        "retake_count": record.retake_count,
        "series_id": record.series_id,
    }
    db.execute(
        "INSERT INTO dataset_item(id,dataset_id,asset_id,source_review_id,source_type,source_id,"
        "path,sha256,split,negative,caption,tags_json,license,consent_json,approved_by,"
        "source_meta_json,status,created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            item_id,
            dataset_id,
            record.source_id if record.source_type == "asset" else None,
            effective_review_id,
            record.source_type,
            record.source_id,
            path,
            sha256,
            split,
            1 if body.negative else 0,
            body.caption if body.caption is not None else record.caption,
            dumps(body.tags or record.tags),
            license_name,
            dumps(consent_value) if consent_value is not None else None,
            user.agent,
            dumps(source_meta),
            "eval_only" if body.negative else "accepted",
            user.agent,
            now,
            now,
        ),
    )
    db.execute(
        "UPDATE dataset SET version=version+1, updated_at=? WHERE id=?",
        (now, dataset_id),
    )
    events.append(
        db,
        "dataset.item_added",
        dataset_id,
        {
            "dataset_id": dataset_id,
            "item_id": item_id,
            "source_type": record.source_type,
            "source_id": record.source_id,
            "split": split,
            "negative": bool(body.negative),
            "sha256": sha256,
            "added_by": user.agent,
        },
        dataset["series_id"],
    )
    row = db.execute("SELECT * FROM dataset_item WHERE id=?", (item_id,)).fetchone()
    return serialize_item(row)


def _manifest_item(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source_type": row["source_type"],
        "source_id": row["source_id"],
        "source_review_id": row["source_review_id"],
        "path": row["path"],
        "sha256": row["sha256"],
        "split": row["split"] or ("val" if row["negative"] else "train"),
        "negative": bool(row["negative"]),
        "caption": row["caption"],
        "tags": load_json(row["tags_json"], []) or [],
        "license": row["license"],
        "consent": redact(load_json(row["consent_json"], None)),
        "approved_by": row["approved_by"],
        "created_at": row["created_at"],
    }


def _snapshot_response(dataset_row, manifest: dict[str, Any]) -> dict[str, Any]:
    view = serialize_dataset(dataset_row)
    view["dataset_id"] = view["id"]
    view["manifest"] = manifest
    view["manifest_hash"] = manifest.get("manifest_hash") or dataset_row["manifest_hash"]
    view["status"] = "frozen"
    view["item_count"] = manifest.get("item_count", view["item_count"])
    view["train_count"] = manifest.get("train_count", view["train_count"])
    view["val_count"] = manifest.get("val_count", view["val_count"])
    view["negative_count"] = manifest.get("negative_count", view["negative_count"])
    return view


def snapshot(request, db, user: Principal, dataset_id: str, body) -> dict[str, Any]:
    dataset = fetch_dataset(db, dataset_id, user)
    expected = body.expected_version if body is not None else None
    current_version = int(dataset["version"] or 1)
    if expected is not None and expected != current_version:
        raise Error("stale_version", 409, current_version=current_version)

    if (dataset["status"] or "draft") == "frozen":
        manifest = load_json(dataset["manifest_json"], None)
        if not isinstance(manifest, dict) or not dataset["manifest_hash"]:
            raise Error("manifest_missing", 409, dataset_id=dataset_id)
        return _snapshot_response(dataset, manifest)

    rows = fetch_items(db, dataset_id)
    if not rows:
        raise Error("dataset_empty", 409, dataset_id=dataset_id)

    items = [_manifest_item(row) for row in rows]
    items.sort(key=lambda item: (item["source_type"] or "", item["source_id"] or "", item["id"]))
    train_ids = [
        item["id"] for item in items if item["split"] == "train" and not item["negative"]
    ]
    val_ids = [item["id"] for item in items if item["split"] == "val"]
    negative_ids = [item["id"] for item in items if item["negative"]]
    train_negative = [
        item["id"] for item in items if item["negative"] and item["split"] == "train"
    ]
    if train_negative:
        raise Error("negative_in_train_split", 409, items=train_negative)

    frozen_at = now_iso()
    manifest: dict[str, Any] = {
        "manifest_version": 1,
        "dataset_id": dataset_id,
        "name": dataset["name"],
        "series_id": dataset["series_id"],
        "kind": dataset["kind"],
        "description": dataset["description"] or "",
        "license": dataset["license"],
        "consent": redact(load_json(dataset["consent_json"], None)),
        "created_by": dataset["created_by"],
        "frozen_at": frozen_at,
        "items": items,
        "splits": {"train": train_ids, "val": val_ids},
        "negative_item_ids": negative_ids,
        "item_count": len(items),
        "train_count": len(train_ids),
        "val_count": len(val_ids),
        "negative_count": len(negative_ids),
        "dedup": {
            "by": "sha256",
            "unique_item_count": len({item["sha256"] for item in items}),
        },
        "source_policy": {
            "approved_only": True,
            "excluded": ["pass-flagged", "redone", "rejected"],
            "negative_samples_eval_only": True,
        },
    }
    manifest_hash = canonical_hash(manifest)
    manifest["manifest_hash"] = manifest_hash

    root = Path(request.app.state.settings.data_root)
    relative = f"training/datasets/{safe_component(dataset_id)}/manifest.json"
    import json as _json

    written = atomic_write_text(
        root,
        relative,
        _json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
    )
    db.execute(
        "UPDATE dataset SET status='frozen', manifest_hash=?, manifest_json=?, manifest_path=?, "
        "frozen_at=?, updated_at=? WHERE id=?",
        (manifest_hash, dumps(manifest), str(written), frozen_at, frozen_at, dataset_id),
    )
    events.append(
        db,
        "dataset.snapshotted",
        dataset_id,
        {
            "dataset_id": dataset_id,
            "manifest_hash": manifest_hash,
            "item_count": len(items),
            "train_count": len(train_ids),
            "val_count": len(val_ids),
            "negative_count": len(negative_ids),
            "frozen_by": user.agent,
        },
        dataset["series_id"],
    )
    row = fetch_dataset(db, dataset_id, user)
    return _snapshot_response(row, manifest)


def get_manifest(db, user: Principal, dataset_id: str) -> dict[str, Any]:
    dataset = fetch_dataset(db, dataset_id, user)
    if (dataset["status"] or "draft") != "frozen":
        raise Error(
            "dataset_not_frozen",
            409,
            dataset_id=dataset_id,
            dataset_status=dataset["status"] or "draft",
        )
    manifest = load_json(dataset["manifest_json"], None)
    if not isinstance(manifest, dict):
        raise Error("manifest_missing", 409, dataset_id=dataset_id)
    return manifest
