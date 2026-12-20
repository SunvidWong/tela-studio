"""Per-episode audit report aggregation (read-only)."""

from __future__ import annotations

import json
from typing import Any

from .licensing import evaluate_license_gate
from .repo import (
    artifact_url,
    col,
    cut_summary,
    cut_to_dict,
    latest_cut_row,
    list_artifact_rows,
    list_cut_rows,
    new_id,
    series_row,
    tracks_from_row,
)
from .reviews_bridge import collect_review_summary
from .storage import now_iso


def latest_subtitle_summary(db, episode_id: str) -> dict[str, Any]:
    rows = list_artifact_rows(db, episode_id, kinds=("srt", "ass"))
    if not rows:
        return {"available": False, "version": None, "cues": 0}
    latest_version = max(int(row["version"] or 0) for row in rows)
    selected = {}
    for row in rows:
        if int(row["version"] or 0) != latest_version:
            continue
        kind = row["kind"]
        if kind not in selected:
            selected[kind] = row
    result: dict[str, Any] = {
        "available": True,
        "version": latest_version,
        "cues": 0,
        "retime": None,
        "cut_id": None,
        "cut_version": None,
        "whisper": None,
    }
    for kind in ("srt", "ass"):
        row = selected.get(kind)
        if row is None:
            result[kind] = None
            continue
        result[kind] = {
            "artifact_id": row["id"],
            "url": artifact_url(episode_id, row["id"]),
            "path": col(row, "path"),
            "sha256": col(row, "sha256"),
            "size_bytes": col(row, "size_bytes"),
            "version": int(row["version"] or 1),
        }
    for row in selected.values():
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            metadata = {}
        if metadata:
            result["cues"] = int(metadata.get("count", result["cues"]) or 0)
            result["retime"] = metadata.get("retime", result["retime"])
            result["cut_id"] = metadata.get("cut_id", result["cut_id"])
            result["cut_version"] = metadata.get("cut_version", result["cut_version"])
            result["whisper"] = metadata.get("whisper", result["whisper"])
            break
    return result


def latest_dialogue_summary(db, episode_id: str) -> dict[str, Any]:
    rows = list_artifact_rows(db, episode_id, kinds=("dialogue_check",))
    if not rows:
        return {"available": False, "status": "not_run", "version": None}
    row = rows[0]
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    flags = metadata.get("flags") or []
    return {
        "available": True,
        "status": "flagged" if flags else "clean",
        "version": int(row["version"] or 1),
        "artifact_id": row["id"],
        "url": artifact_url(episode_id, row["id"]),
        "path": col(row, "path"),
        "sha256": col(row, "sha256"),
        "passed": metadata.get("passed"),
        "verdict": metadata.get("verdict"),
        "flagged": len(flags),
        "summary": metadata.get("summary") or {},
        "auto_reject": False,
        "flags": flags,
    }


def _deliveries(db, episode_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        """SELECT id,episode_id,cut_id,cut_version,version,manifest_path,
                  audit_report_path,created_by,created_at
           FROM delivery_receipt WHERE episode_id=? ORDER BY version DESC, rowid DESC""",
        (episode_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _artifacts_summary(db, episode_id: str) -> list[dict[str, Any]]:
    result = []
    for row in list_artifact_rows(db, episode_id):
        result.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "version": int(row["version"] or 1),
                "cut_id": col(row, "cut_id"),
                "cut_version": col(row, "cut_version"),
                "path": col(row, "path"),
                "sha256": col(row, "sha256"),
                "size_bytes": col(row, "size_bytes"),
                "url": artifact_url(episode_id, row["id"]),
                "created_at": col(row, "created_at"),
            }
        )
    return result


def _render_parameters(db, render_ids: list[str]) -> list[dict[str, Any]]:
    result = []
    for rid in render_ids:
        row = db.execute(
            "SELECT id,shot_id,prompt_id,version,path,status FROM render WHERE id=?",
            (rid,),
        ).fetchone()
        result.append(
            {
                "render_id": rid,
                "found": row is not None,
                "shot_id": col(row, "shot_id"),
                "prompt_id": col(row, "prompt_id"),
                "version": col(row, "version"),
                "path": col(row, "path"),
                "status": col(row, "status"),
            }
        )
    return result


def _table_columns(db, table: str) -> set[str]:
    try:
        return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
    except Exception:  # pragma: no cover - table missing
        return set()


def _table_exists(db, table: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    )


def provider_model_snapshot(
    db, episode_id: str, series_id: str | None, render_ids: list[str]
) -> dict[str, Any]:
    """Tolerant provider/model snapshot for the audit report (plan §8/§13)."""

    prompts: list[dict[str, Any]] = []
    try:
        rows = db.execute(
            """SELECT p.id, p.type, p.provider, p.model, p.author_agent, p.request_id,
                      p.source, p.skill_version, p.shot_id
               FROM prompt_task p JOIN shot s ON s.id = p.shot_id
               WHERE s.episode_id = ? ORDER BY p.created_at""",
            (episode_id,),
        ).fetchall()
        prompts = [dict(row) for row in rows]
    except Exception:  # pragma: no cover - schema tolerant
        prompts = []
    renders: list[dict[str, Any]] = []
    for rid in render_ids:
        try:
            row = db.execute(
                "SELECT id, shot_id, prompt_id, version, status FROM render WHERE id=?",
                (rid,),
            ).fetchone()
        except Exception:  # pragma: no cover - schema tolerant
            row = None
        if row is None:
            continue
        render = dict(row)
        if render.get("prompt_id"):
            try:
                prompt = db.execute(
                    "SELECT provider, model, author_agent, request_id FROM prompt_task WHERE id=?",
                    (render["prompt_id"],),
                ).fetchone()
            except Exception:  # pragma: no cover
                prompt = None
            if prompt is not None:
                render.update(
                    {
                        "provider": prompt["provider"],
                        "model": prompt["model"],
                        "author_agent": prompt["author_agent"],
                        "request_id": prompt["request_id"],
                    }
                )
        renders.append(render)
    calls: list[dict[str, Any]] = []
    if series_id and _table_exists(db, "provider_call"):
        columns = _table_columns(db, "provider_call")
        selected = [
            name
            for name in (
                "id",
                "provider",
                "model",
                "request_id",
                "task",
                "cost",
                "status",
                "created_at",
            )
            if name in columns
        ]
        if "series_id" in columns and selected:
            try:
                rows = db.execute(
                    f"SELECT {', '.join(selected)} FROM provider_call WHERE series_id=? "
                    "ORDER BY created_at",
                    (series_id,),
                ).fetchall()
                calls = [dict(row) for row in rows]
            except Exception:  # pragma: no cover
                calls = []
    providers = sorted({str(item.get("provider")) for item in prompts if item.get("provider")})
    models = sorted({str(item.get("model")) for item in prompts if item.get("model")})
    return {
        "prompts": prompts,
        "renders": renders,
        "provider_calls": calls,
        "providers": providers,
        "models": models,
    }


def cost_summary(db, episode_id: str, series_id: str | None) -> dict[str, Any]:
    """Tolerant cost roll-up from provider_call / provider_call_ledger."""

    result: dict[str, Any] = {
        "currency": "usd",
        "provider_call_cost": 0.0,
        "provider_call_count": 0,
        "ledger_cost": 0.0,
        "ledger_calls": 0,
        "available": False,
    }
    if _table_exists(db, "provider_call"):
        columns = _table_columns(db, "provider_call")
        if {"cost", "series_id"} <= columns:
            try:
                row = db.execute(
                    "SELECT COALESCE(SUM(cost),0), COUNT(*) FROM provider_call WHERE series_id=?",
                    (series_id,),
                ).fetchone()
                result["provider_call_cost"] = round(float(row[0] or 0.0), 6)
                result["provider_call_count"] = int(row[1] or 0)
                result["available"] = True
            except Exception:  # pragma: no cover
                pass
    if _table_exists(db, "provider_call_ledger"):
        columns = _table_columns(db, "provider_call_ledger")
        if {"episode", "estimated_cost", "actual_cost"} <= columns:
            try:
                row = db.execute(
                    """SELECT COALESCE(SUM(COALESCE(actual_cost, estimated_cost)),0), COUNT(*)
                       FROM provider_call_ledger WHERE episode=?""",
                    (episode_id,),
                ).fetchone()
                result["ledger_cost"] = round(float(row[0] or 0.0), 6)
                result["ledger_calls"] = int(row[1] or 0)
                result["available"] = True
            except Exception:  # pragma: no cover
                pass
    return result


def redo_summary(db, episode_id: str, series_id: str | None = None) -> dict[str, Any]:
    """Reject / retake / redo counters for the episode."""

    result: dict[str, Any] = {
        "render_versions": {},
        "renders_total": 0,
        "retake_jobs": 0,
        "failed_jobs": 0,
        "assemble_jobs": 0,
        "revoked_reviews": 0,
    }
    try:
        rows = db.execute(
            """SELECT r.shot_id AS shot_id, COUNT(*) AS versions,
                      MAX(COALESCE(r.version,1)) AS max_version
               FROM render r JOIN shot s ON s.id=r.shot_id
               WHERE s.episode_id=? GROUP BY r.shot_id""",
            (episode_id,),
        ).fetchall()
        result["render_versions"] = {
            str(row["shot_id"]): {
                "renders": int(row["versions"] or 0),
                "max_version": int(row["max_version"] or 1),
            }
            for row in rows
        }
        result["renders_total"] = sum(
            item["renders"] for item in result["render_versions"].values()
        )
    except Exception:  # pragma: no cover - schema tolerant
        pass
    try:
        row = db.execute(
            """SELECT
                 SUM(CASE WHEN type='retake' OR COALESCE(retry_count,0) > 0 THEN 1 ELSE 0 END),
                 SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END),
                 SUM(CASE WHEN type='assemble' THEN 1 ELSE 0 END),
                 SUM(CASE WHEN COALESCE(retry_count,0) > 0 THEN COALESCE(retry_count,0) ELSE 0 END)
               FROM job WHERE (? IS NULL OR series_id = ?)""",
            (series_id, series_id),
        ).fetchone()
        result["retake_jobs"] = int(row[0] or 0)
        result["failed_jobs"] = int(row[1] or 0)
        result["assemble_jobs"] = int(row[2] or 0)
        result["retry_total"] = int(row[3] or 0)
    except Exception:  # pragma: no cover - schema tolerant
        pass
    try:
        row = db.execute(
            "SELECT COUNT(*) FROM review WHERE subject_type='cut' AND verdict='fail' "
            "AND subject_id IN (SELECT id FROM episode_cut WHERE episode_id=?)",
            (episode_id,),
        ).fetchone()
        result["cut_rejects"] = int(row[0] or 0)
    except Exception:  # pragma: no cover - schema tolerant
        pass
    return result


def build_episode_audit(
    request,
    db,
    ep_row,
    *,
    cut_row=None,
    review_summary: dict[str, Any] | None = None,
    license_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    series = series_row(db, series_id)
    cut_rows = list_cut_rows(db, episode_id)
    cuts = [cut_summary(cut_to_dict(db, row)) for row in cut_rows]
    target_row = cut_row
    if target_row is None:
        target_row = latest_cut_row(db, episode_id, frozen_only=True) or latest_cut_row(
            db, episode_id
        )
    target_cut = cut_to_dict(db, target_row) if target_row is not None else None
    reviews = review_summary or collect_review_summary(
        request, db, ep_row, target_row
    )
    if review_summary is not None:
        reviews = dict(review_summary)
        reviews["q3"] = dict(reviews.get("q3") or {})
    license_gate = (
        license_result
        if license_result is not None
        else evaluate_license_gate(
            db,
            tracks_from_row(target_row["tracks_json"]) if target_row is not None else [],
            episode_id=episode_id,
        )
    )
    subtitles = latest_subtitle_summary(db, episode_id)
    dialogue = latest_dialogue_summary(db, episode_id)
    policy = col(series, "audio_policy", "native") or "native"
    params = {
        "width": col(series, "width", 1376),
        "height": col(series, "height", 768),
        "frame_count": col(series, "frame_count", 294),
        "fps": col(series, "fps", 24.0),
        "resolution": f"{col(series, 'width', 1376)}x{col(series, 'height', 768)}",
        "timeline": target_cut["timeline"] if target_cut else {},
    }
    render_ids = target_cut["render_ids"] if target_cut else []
    snapshot = provider_model_snapshot(db, episode_id, series_id, render_ids)
    report = {
        "id": new_id("audit"),
        "episode_id": episode_id,
        "series_id": series_id,
        "episode": {
            "id": episode_id,
            "series_id": series_id,
            "status": col(ep_row, "status"),
        },
        "generated_at": now_iso(),
        "audio_policy": policy,
        "parameters": params,
        "cut": cut_summary(target_cut) if target_cut else None,
        "cuts": cuts,
        "renders": _render_parameters(db, render_ids),
        "provider_models": snapshot,
        "costs": cost_summary(db, episode_id, series_id),
        "redo": redo_summary(db, episode_id, series_id),
        "reviews": reviews,
        "subtitles": subtitles,
        "dialogue_check": dialogue,
        "license": license_gate,
        "deliveries": _deliveries(db, episode_id),
        "artifacts": _artifacts_summary(db, episode_id),
        "read_only": True,
        "note": (
            "Audit report aggregates cuts/tracks, reviews (Q3), subtitles, "
            "dialogue-check, license gate and delivery receipts."
        ),
    }
    return report


# ---------------------------------------------------------------------------
# Unified (reviews + delivery) audit report
# ---------------------------------------------------------------------------


def _latest_delivery_receipt(db, episode_id: str) -> dict[str, Any] | None:
    try:
        row = db.execute(
            """SELECT * FROM delivery_receipt WHERE episode_id=?
               ORDER BY version DESC, rowid DESC LIMIT 1""",
            (episode_id,),
        ).fetchone()
    except Exception:  # pragma: no cover - schema tolerant
        return None
    if row is None:
        return None
    receipt = dict(row)
    try:
        receipt["response"] = json.loads(receipt.get("response_json") or "{}")
    except (TypeError, ValueError):
        receipt["response"] = {}
    return receipt


def verify_delivered_checksums(deliverables: dict[str, Any]) -> dict[str, Any]:
    """Re-hash delivered files and report drift (read-only)."""

    from .storage import file_info

    checked: list[dict[str, Any]] = []
    drifted: list[dict[str, Any]] = []
    for key in (
        "full_subs",
        "full_nosubs",
        "srt",
        "ass",
        "audit_report",
        "manifest",
        "checksums",
    ):
        entry = deliverables.get(key)
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        info = file_info(entry["path"])
        row = {
            "key": key,
            "path": entry["path"],
            "exists": info["exists"],
            "expected_sha256": entry.get("sha256"),
            "actual_sha256": info["sha256"],
            "matches": bool(info["exists"]) and info["sha256"] == entry.get("sha256"),
        }
        checked.append(row)
        if not row["matches"]:
            drifted.append(row)
    for entry in deliverables.get("stems") or []:
        stem_path = entry.get("path") or entry.get("stem_path")
        if stem_path and not entry.get("placeholder"):
            info = file_info(stem_path)
            row = {
                "key": f"stem:{entry.get('track_type')}",
                "path": stem_path,
                "exists": info["exists"],
                "expected_sha256": entry.get("sha256"),
                "actual_sha256": info["sha256"],
                "matches": bool(info["exists"])
                and info["sha256"] == entry.get("sha256"),
            }
            checked.append(row)
            if not row["matches"]:
                drifted.append(row)
        meta_path = entry.get("metadata_path")
        if not meta_path:
            continue
        info = file_info(meta_path)
        row = {
            "key": f"stem_metadata:{entry.get('track_type')}",
            "path": meta_path,
            "exists": info["exists"],
            "expected_sha256": entry.get("metadata_sha256"),
            "actual_sha256": info["sha256"],
            "matches": bool(info["exists"])
            and info["sha256"] == entry.get("metadata_sha256"),
        }
        checked.append(row)
        if not row["matches"]:
            drifted.append(row)
    return {
        "checked": len(checked),
        "drifted": len(drifted),
        "files": checked,
        "drift": drifted,
        "ok": not drifted,
    }


def audit_report_full(
    request,
    db,
    ep_row,
    *,
    cut_row=None,
    review_summary: dict[str, Any] | None = None,
    license_result: dict[str, Any] | None = None,
    verify_files: bool = True,
) -> dict[str, Any]:
    """Unified single-episode audit report: reviews + delivery + media facts.

    The Review Center keeps ``GET /episodes/{ep}/audit-report``; Delivery
    exposes this richer document on ``GET /episodes/{ep}/delivery-audit`` (and
    embeds it in the delivery receipt/audit artifact).  ``reviews`` comes from
    the tolerant bridge (:func:`collect_review_summary`), so it works both with
    the core ``review`` table and an injected review store/querier.
    """

    report = build_episode_audit(
        request,
        db,
        ep_row,
        cut_row=cut_row,
        review_summary=review_summary,
        license_result=license_result,
    )
    receipt = _latest_delivery_receipt(db, ep_row["id"])
    delivery: dict[str, Any] = {
        "available": bool(receipt),
        "receipts": report.get("deliveries") or [],
    }
    if receipt is not None:
        response = receipt.get("response") or {}
        deliverables = response.get("deliverables") or {}
        delivery.update(
            {
                "delivery_id": receipt.get("id"),
                "version": receipt.get("version"),
                "cut_id": receipt.get("cut_id"),
                "cut_version": receipt.get("cut_version"),
                "created_by": receipt.get("created_by"),
                "created_at": receipt.get("created_at"),
                "manifest_path": receipt.get("manifest_path"),
                "audit_report_path": receipt.get("audit_report_path"),
                "gates": response.get("gates") or [],
                "degraded": bool(
                    (response.get("video") or {}).get("degraded")
                    or (response.get("materialization") or {}).get("degraded")
                ),
                "materialization": response.get("materialization"),
                "video": response.get("video"),
                "deliverables": deliverables,
                "checksums": response.get("checksums") or {},
                "subtitles": response.get("subtitles") or {},
                "license": response.get("license") or report.get("license"),
            }
        )
        if verify_files and deliverables:
            delivery["checksum_verification"] = verify_delivered_checksums(deliverables)
    report["delivery"] = delivery
    report["audit_scope"] = {
        "cut": bool(report.get("cut")),
        "reviews": report.get("reviews", {}).get("source"),
        "delivery_receipt": bool(receipt),
        "subtitles": bool(report.get("subtitles", {}).get("available")),
        "dialogue_check": bool(report.get("dialogue_check", {}).get("available")),
        "provider_models": bool(report.get("provider_models", {}).get("prompts")),
        "costs": bool(report.get("costs", {}).get("available")),
    }
    report["sources"] = {
        "review_center": "GET /api/v1/episodes/{ep}/audit-report (owned by app.reviews)",
        "delivery_audit": "GET /api/v1/episodes/{ep}/delivery-audit (this report)",
        "review_summary": report.get("reviews", {}).get("source"),
        "license_gate": "audio_asset.license_status + voice_profile consent",
        "media": "delivery_artifact (sha256/size) + ffprobe facts recorded by assemble",
    }
    report["schema"] = "tela.delivery.audit_full.v1"
    return report
