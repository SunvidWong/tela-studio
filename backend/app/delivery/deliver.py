"""Delivery gate + immutable delivery manifest / audit report."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from ..core.errors import Error
from .audit import build_episode_audit
from .licensing import evaluate_license_gate
from .models import DeliverRequest, SubtitlesRequest
from .repo import (
    append_event,
    artifact_row_to_dict,
    artifact_url,
    col,
    cut_stale_state,
    cut_summary,
    cut_to_dict,
    fetch_cut_row,
    get_artifact_row,
    insert_artifact,
    latest_cut_row,
    new_id,
    series_row,
    tracks_from_row,
)
from .reviews_bridge import collect_review_summary
from .storage import (
    atomic_write_text,
    file_info,
    now_iso,
    output_root,
    relative_name,
    safe_segment,
    sha256_text,
)
from .subtitles import generate_subtitles
from .timeline_build import resolve_track_path


def _load_text(path: str | None) -> str | None:
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        return None
    return target.read_text(encoding="utf8")


def _find_cut_subtitle_artifacts(db, cut_id: str, cut_version: int):
    rows = db.execute(
        """SELECT * FROM delivery_artifact
           WHERE kind IN ('srt','ass') ORDER BY version DESC, rowid DESC"""
    ).fetchall()
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = artifact_row_to_dict(row)
        meta = item.get("metadata") or {}
        if meta.get("cut_id") != cut_id or meta.get("cut_version") != cut_version:
            continue
        kind = item["kind"]
        if kind in found:
            continue
        if not item.get("path") or not Path(item["path"]).is_file():
            continue
        found[kind] = item
    if "srt" in found and "ass" in found:
        return found["srt"], found["ass"]
    return None, None


def _ensure_subtitles(db, settings, ep_row, cut_row, user, request):
    srt_artifact, ass_artifact = _find_cut_subtitle_artifacts(
        db, cut_row["id"], int(cut_row["version"] or 1)
    )
    if srt_artifact is None or ass_artifact is None:
        document = generate_subtitles(
            db,
            settings,
            ep_row,
            cut_row,
            user,
            SubtitlesRequest(retime=True),
            request=request,
            record_event=False,
        )
        srt_id = document["srt"]["artifact_id"]
        ass_id = document["ass"]["artifact_id"]
        srt_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], srt_id)
        )
        ass_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], ass_id)
        )
    srt_text = _load_text(srt_artifact.get("path"))
    ass_text = _load_text(ass_artifact.get("path"))
    if srt_text is None or ass_text is None:
        document = generate_subtitles(
            db,
            settings,
            ep_row,
            cut_row,
            user,
            SubtitlesRequest(retime=True),
            request=request,
            record_event=False,
        )
        srt_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], document["srt"]["artifact_id"])
        )
        ass_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], document["ass"]["artifact_id"])
        )
        srt_text = _load_text(srt_artifact["path"]) or ""
        ass_text = _load_text(ass_artifact["path"]) or ""
    return srt_artifact, ass_artifact, srt_text, ass_text


def _placeholder_video(kind: str, episode_id: str, cut_id: str, cut_version: int) -> str:
    return json.dumps(
        {
            "placeholder": True,
            "kind": kind,
            "episode_id": episode_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "note": (
                "Placeholder metadata for the delivered video variant. "
                "Actual MP4 bytes are produced by the assemble/ffmpeg pipeline."
            ),
        },
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def _gate(gates: list, name: str, passed: bool, detail: dict[str, Any] | None = None) -> None:
    gates.append({"gate": name, "passed": bool(passed), "detail": detail or {}})


def deliver_episode(
    db,
    settings,
    ep_row,
    user,
    body: DeliverRequest | None = None,
    *,
    request=None,
    request_id: str | None = None,
) -> dict[str, Any]:
    body = body or DeliverRequest()
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    series = series_row(db, series_id)
    policy = col(series, "audio_policy", "native") or "native"

    cut_row = None
    if body.cut_id:
        cut_row = fetch_cut_row(db, body.cut_id)
        if cut_row["episode_id"] != episode_id:
            raise Error("not_found", 404, cut_id=body.cut_id, episode_id=episode_id)
    else:
        cut_row = latest_cut_row(db, episode_id, frozen_only=True)

    gates: list[dict[str, Any]] = []
    reasons: list[dict[str, Any]] = []
    if cut_row is None:
        latest = latest_cut_row(db, episode_id)
        _gate(
            gates,
            "cut_frozen",
            False,
            {
                "reason": "no frozen cut exists for this episode",
                "latest_cut": cut_summary(cut_to_dict(db, latest)) if latest else None,
            },
        )
        reasons.append(
            {
                "gate": "cut_frozen",
                "code": "cut_not_frozen",
                "message": "no frozen cut exists for this episode",
            }
        )
        raise Error("delivery_gate_failed", 409, gates=gates, reasons=reasons)

    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    cut_status = col(cut_row, "status", "draft") or "draft"
    if cut_status != "frozen":
        _gate(
            gates,
            "cut_frozen",
            False,
            {"cut_id": cut_id, "status": cut_status, "required_status": "frozen"},
        )
        reasons.append(
            {
                "gate": "cut_frozen",
                "code": "cut_not_frozen",
                "message": f"cut {cut_id!r} status is {cut_status!r}; approve (freeze) it first",
                "cut_id": cut_id,
            }
        )
        raise Error("delivery_gate_failed", 409, gates=gates, reasons=reasons, cut_id=cut_id, cut_version=cut_version)
    _gate(gates, "cut_frozen", True, {"cut_id": cut_id, "status": cut_status})

    tracks = tracks_from_row(cut_row["tracks_json"])
    stale, stale_reason = cut_stale_state(db, cut_row, tracks)
    if stale:
        _gate(
            gates,
            "tracks_fresh",
            False,
            {"cut_id": cut_id, "stale_reason": stale_reason},
        )
        reasons.append(
            {
                "gate": "tracks_fresh",
                "code": "stale_tracks",
                "message": f"cut tracks are stale ({stale_reason}); create and approve a new cut version",
                "cut_id": cut_id,
                "stale_reason": stale_reason,
            }
        )
    else:
        _gate(
            gates,
            "tracks_fresh",
            True,
            {"tracks_fingerprint": tracks.fingerprint()},
        )

    review_summary = collect_review_summary(request, db, ep_row, cut_row)
    q3 = review_summary.get("q3") or {}
    if not q3.get("passed"):
        _gate(gates, "q3_review", False, q3)
        reasons.append(
            {
                "gate": "q3_review",
                "code": "q3_review_not_passed",
                "message": "Q3 final review has not passed for this cut version",
                "q3": q3,
            }
        )
    else:
        _gate(gates, "q3_review", True, q3)

    license_result = evaluate_license_gate(db, tracks, episode_id=episode_id)
    if not license_result.get("passed"):
        _gate(gates, "audio_license", False, license_result)
        for violation in license_result.get("violations") or []:
            reasons.append(
                {
                    "gate": "audio_license",
                    "code": violation.get("code", "license_unverified"),
                    "message": violation.get("message"),
                    "asset_id": violation.get("asset_id"),
                    "license_status": violation.get("license_status"),
                }
            )
    else:
        _gate(gates, "audio_license", True, license_result)

    if reasons:
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
        )

    existing = db.execute(
        "SELECT * FROM delivery_receipt WHERE episode_id=? AND cut_id=? AND cut_version=?",
        (episode_id, cut_id, cut_version),
    ).fetchone()
    if existing is not None:
        response = json.loads(existing["response_json"])
        response["idempotent_replay"] = True
        return response

    cut = cut_to_dict(db, cut_row)
    srt_artifact, ass_artifact, srt_text, ass_text = _ensure_subtitles(
        db, settings, ep_row, cut_row, user, request
    )
    stamp = now_iso()
    delivery_version = (
        db.execute(
            "SELECT COALESCE(MAX(version),0) FROM delivery_receipt WHERE episode_id=?",
            (episode_id,),
        ).fetchone()[0]
        or 0
    ) + 1
    delivery_id = new_id("dlv")
    delivery_dir = (
        output_root(settings.data_root, series_id, episode_id)
        / "delivery"
        / f"v{delivery_version}"
    ).resolve()
    delivery_dir.mkdir(parents=True, exist_ok=True)
    ep_name = safe_segment(episode_id)
    full_subs_name = f"{ep_name}_full_subs.mp4"
    nosubs_name = f"{ep_name}_full_nosubs.mp4"
    srt_name = f"{ep_name}.srt"
    ass_name = f"{ep_name}.ass"
    audit_name = f"{ep_name}_audit_report.json"
    manifest_name = f"{ep_name}_delivery_manifest.json"
    checksums_name = f"{ep_name}_checksums.json"

    full_subs_path = (delivery_dir / full_subs_name).resolve()
    nosubs_path = (delivery_dir / nosubs_name).resolve()
    srt_path = (delivery_dir / srt_name).resolve()
    ass_path = (delivery_dir / ass_name).resolve()
    audit_path = (delivery_dir / audit_name).resolve()
    manifest_path = (delivery_dir / manifest_name).resolve()
    checksums_path = (delivery_dir / checksums_name).resolve()

    atomic_write_text(
        full_subs_path, _placeholder_video("full_subs", episode_id, cut_id, cut_version)
    )
    atomic_write_text(
        nosubs_path, _placeholder_video("full_nosubs", episode_id, cut_id, cut_version)
    )
    atomic_write_text(srt_path, srt_text)
    atomic_write_text(ass_path, ass_text)

    stems_dir = (delivery_dir / "stems").resolve()
    stems_dir.mkdir(parents=True, exist_ok=True)
    stems_entries: list[dict[str, Any]] = []
    for ref in tracks:
        resolved = resolve_track_path(db, settings, ep_row, ref)
        stem_base = f"{safe_segment(ref.type.value)}_{safe_segment(ref.asset_id)}_v{safe_segment(ref.version)}"
        meta_path = (stems_dir / f"{stem_base}.json").resolve()
        stem_path = (stems_dir / f"{stem_base}.wav").resolve()
        meta_payload = {
            "track_type": ref.type.value,
            "asset_id": ref.asset_id,
            "version": ref.version,
            "source_path": resolved["path"],
            "source_exists": resolved["path_exists"],
            "path_source": resolved["path_source"],
            "stem_path": str(stem_path),
            "placeholder": True,
            "note": "stem metadata only; run the assemble/mix plan to render actual WAV stems",
        }
        meta_text = json.dumps(meta_payload, ensure_ascii=False, indent=2, sort_keys=True)
        atomic_write_text(meta_path, meta_text)
        stems_entries.append(
            {
                "track_type": ref.type.value,
                "asset_id": ref.asset_id,
                "version": ref.version,
                "source_path": resolved["path"],
                "source_exists": resolved["path_exists"],
                "stem_path": str(stem_path),
                "placeholder": True,
                "metadata_path": str(meta_path),
                "metadata_sha256": sha256_text(meta_text),
                "metadata_size_bytes": len(meta_text.encode("utf8")),
            }
        )

    def checksum_entry(path: Path) -> dict[str, Any]:
        info = file_info(path)
        return {
            "path": str(path),
            "relative": relative_name(delivery_dir, path),
            "sha256": info["sha256"],
            "size_bytes": info["size_bytes"],
        }

    prelim = [
        checksum_entry(full_subs_path),
        checksum_entry(nosubs_path),
        checksum_entry(srt_path),
        checksum_entry(ass_path),
    ]
    stem_checksums = [checksum_entry(Path(entry["metadata_path"])) for entry in stems_entries]
    prelim.extend(stem_checksums)

    srt_meta = srt_artifact.get("metadata") or {}
    sub_cues = int(srt_meta.get("count", 0) or 0)
    subtitles_summary = {
        "source_version": srt_artifact["version"],
        "srt_source_artifact_id": srt_artifact["id"],
        "ass_source_artifact_id": ass_artifact["id"],
        "source_srt_sha256": srt_artifact.get("sha256"),
        "source_ass_sha256": ass_artifact.get("sha256"),
        "cues": sub_cues,
        "retime": srt_meta.get("retime"),
        "language": srt_meta.get("language"),
        "whisper": srt_meta.get("whisper"),
    }

    manifest_artifact_id = new_id("art")
    checksums_artifact_id = new_id("art")
    deliverables_plan = {
        "full_subs": {
            "path": str(full_subs_path),
            "relative": full_subs_name,
            "sha256": prelim[0]["sha256"],
            "size_bytes": prelim[0]["size_bytes"],
            "placeholder": True,
        },
        "full_nosubs": {
            "path": str(nosubs_path),
            "relative": nosubs_name,
            "sha256": prelim[1]["sha256"],
            "size_bytes": prelim[1]["size_bytes"],
            "placeholder": True,
        },
        "srt": {
            "path": str(srt_path),
            "relative": srt_name,
            "sha256": prelim[2]["sha256"],
            "size_bytes": prelim[2]["size_bytes"],
            "source_artifact_id": srt_artifact["id"],
        },
        "ass": {
            "path": str(ass_path),
            "relative": ass_name,
            "sha256": prelim[3]["sha256"],
            "size_bytes": prelim[3]["size_bytes"],
            "source_artifact_id": ass_artifact["id"],
        },
        "stems": stems_entries,
        "audit_report": {
            "path": str(audit_path),
            "relative": audit_name,
            "sha256": None,
            "size_bytes": None,
        },
        "manifest": {
            "path": str(manifest_path),
            "relative": manifest_name,
            "artifact_id": manifest_artifact_id,
        },
        "checksums": {
            "path": str(checksums_path),
            "relative": checksums_name,
            "artifact_id": checksums_artifact_id,
        },
    }

    audit_report = build_episode_audit(
        request,
        db,
        ep_row,
        cut_row=cut_row,
        review_summary=review_summary,
        license_result=license_result,
    )
    audit_report["delivery"] = {
        "id": delivery_id,
        "version": delivery_version,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "created_by": getattr(user, "agent", None),
        "created_at": stamp,
    }
    audit_report["subtitles"] = {**audit_report.get("subtitles", {}), **subtitles_summary}
    audit_report["deliverables"] = copy.deepcopy(deliverables_plan)
    audit_report["checksums"] = {
        "algorithm": "sha256",
        "files": {
            entry["relative"]: entry["sha256"]
            for entry in prelim
        },
    }
    audit_text = json.dumps(audit_report, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(audit_path, audit_text)
    audit_info = file_info(audit_path)
    deliverables_plan["audit_report"]["sha256"] = audit_info["sha256"]
    deliverables_plan["audit_report"]["size_bytes"] = audit_info["size_bytes"]

    # Record artifacts for deliverables and audit report.
    artifact_docs: dict[str, dict[str, Any]] = {}
    for kind, key, source in (
        ("deliverable_full_subs", "full_subs", full_subs_path),
        ("deliverable_full_nosubs", "full_nosubs", nosubs_path),
        ("delivery_srt", "srt", srt_path),
        ("delivery_ass", "ass", ass_path),
        ("audit_report", "audit_report", audit_path),
    ):
        info = file_info(source)
        artifact_docs[key] = insert_artifact(
            db,
            episode_id=episode_id,
            series_id=series_id,
            kind=kind,
            version=delivery_version,
            cut_id=cut_id,
            cut_version=cut_version,
            path=str(source),
            sha256=info["sha256"],
            size_bytes=info["size_bytes"],
            metadata={
                "delivery_id": delivery_id,
                "delivery_version": delivery_version,
                "relative": deliverables_plan[key]["relative"],
                "placeholder": key in ("full_subs", "full_nosubs"),
            },
            created_by=getattr(user, "agent", None),
        )
    artifact_docs.setdefault("stems", [])
    for entry in stems_entries:
        stem_path = Path(entry["metadata_path"])
        info = file_info(stem_path)
        artifact_docs["stems"].append(
            insert_artifact(
                db,
                episode_id=episode_id,
                series_id=series_id,
                kind="delivery_stem_meta",
                version=delivery_version,
                cut_id=cut_id,
                cut_version=cut_version,
                path=str(stem_path),
                sha256=info["sha256"],
                size_bytes=info["size_bytes"],
                metadata={
                    "delivery_id": delivery_id,
                    "track_type": entry["track_type"],
                    "asset_id": entry["asset_id"],
                    "version": entry["version"],
                    "stem_path": entry["stem_path"],
                    "placeholder": True,
                },
                created_by=getattr(user, "agent", None),
            )
        )

    checksum_files = {entry["relative"]: entry["sha256"] for entry in prelim}
    checksum_files[audit_name] = audit_info["sha256"]
    manifest_data = {
        "delivery_id": delivery_id,
        "episode_id": episode_id,
        "series_id": series_id,
        "version": delivery_version,
        "created_at": stamp,
        "created_by": getattr(user, "agent", None),
        "audio_policy": policy,
        "cut": cut_summary(cut),
        "gates": gates,
        "review": {
            "q3": q3,
            "reviewers": review_summary.get("reviewers"),
            "reject_count": review_summary.get("reject_count"),
            "reject_count_cut": review_summary.get("reject_count_cut"),
            "unsure_count": review_summary.get("unsure_count"),
            "total": review_summary.get("total"),
            "by_gate": review_summary.get("by_gate"),
            "source": review_summary.get("source"),
        },
        "license": license_result,
        "subtitles": subtitles_summary,
        "deliverables": copy.deepcopy(deliverables_plan),
        "checksums": {"algorithm": "sha256", "files": dict(checksum_files)},
        "manifest_artifact_id": manifest_artifact_id,
        "checksums_artifact_id": checksums_artifact_id,
    }
    manifest_text = json.dumps(manifest_data, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(manifest_path, manifest_text)
    manifest_info = file_info(manifest_path)
    checksum_files[manifest_name] = manifest_info["sha256"]
    checksums_text = json.dumps(
        {"algorithm": "sha256", "files": checksum_files},
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    atomic_write_text(checksums_path, checksums_text)
    checksums_info = file_info(checksums_path)

    manifest_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="delivery_manifest",
        version=delivery_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(manifest_path),
        sha256=manifest_info["sha256"],
        size_bytes=manifest_info["size_bytes"],
        metadata={
            "delivery_id": delivery_id,
            "delivery_version": delivery_version,
            "relative": manifest_name,
            "files": checksum_files,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=manifest_artifact_id,
    )
    checksums_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="delivery_checksums",
        version=delivery_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(checksums_path),
        sha256=checksums_info["sha256"],
        size_bytes=checksums_info["size_bytes"],
        metadata={
            "delivery_id": delivery_id,
            "delivery_version": delivery_version,
            "relative": checksums_name,
            "files": checksum_files,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=checksums_artifact_id,
    )
    artifact_docs["manifest"] = manifest_artifact
    artifact_docs["checksums"] = checksums_artifact

    # Attach artifact ids/urls to the response deliverables (file copies stay as written).
    response_deliverables = copy.deepcopy(deliverables_plan)
    for key, artifact_key in (
        ("full_subs", "full_subs"),
        ("full_nosubs", "full_nosubs"),
        ("srt", "srt"),
        ("ass", "ass"),
        ("audit_report", "audit_report"),
    ):
        doc = artifact_docs[artifact_key]
        response_deliverables[key]["artifact_id"] = doc["id"]
        response_deliverables[key]["url"] = artifact_url(episode_id, doc["id"])
    response_stems = copy.deepcopy(stems_entries)
    for entry, doc in zip(response_stems, artifact_docs["stems"]):
        entry["artifact_id"] = doc["id"]
        entry["url"] = artifact_url(episode_id, doc["id"])
    response_deliverables["stems"] = response_stems
    response_deliverables["manifest"]["artifact_id"] = manifest_artifact["id"]
    response_deliverables["manifest"]["url"] = artifact_url(episode_id, manifest_artifact["id"])
    response_deliverables["manifest"]["sha256"] = manifest_info["sha256"]
    response_deliverables["manifest"]["size_bytes"] = manifest_info["size_bytes"]
    response_deliverables["checksums"]["artifact_id"] = checksums_artifact["id"]
    response_deliverables["checksums"]["url"] = artifact_url(episode_id, checksums_artifact["id"])
    response_deliverables["checksums"]["sha256"] = checksums_info["sha256"]
    response_deliverables["checksums"]["size_bytes"] = checksums_info["size_bytes"]

    event_cursor = append_event(
        db,
        "episode.delivered",
        episode_id,
        {
            "episode_id": episode_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "delivery_id": delivery_id,
            "delivery_version": delivery_version,
            "manifest_path": str(manifest_path),
            "audit_report_path": str(audit_path),
            "checksums": checksum_files,
            "by": getattr(user, "agent", None),
            "request_id": request_id,
        },
        series_id,
    )

    all_checksums = {entry["relative"]: entry["sha256"] for entry in prelim}
    all_checksums[audit_name] = audit_info["sha256"]
    all_checksums[manifest_name] = manifest_info["sha256"]
    all_checksums[checksums_name] = checksums_info["sha256"]

    response = {
        "delivery_id": delivery_id,
        "episode_id": episode_id,
        "series_id": series_id,
        "version": delivery_version,
        "idempotent_replay": False,
        "created_at": stamp,
        "created_by": getattr(user, "agent", None),
        "audio_policy": policy,
        "cut": cut_summary(cut),
        "gates": gates,
        "review": manifest_data["review"],
        "license": license_result,
        "subtitles": subtitles_summary,
        "deliverables": response_deliverables,
        "checksums": {"algorithm": "sha256", "files": all_checksums, "path": str(checksums_path)},
        "manifest": manifest_data,
        "audit_report": audit_report,
        "events": [{"type": "episode.delivered", "cursor": event_cursor}],
    }
    db.execute(
        """INSERT INTO delivery_receipt(
               id,episode_id,cut_id,cut_version,version,manifest_path,audit_report_path,
               response_json,created_by)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            delivery_id,
            episode_id,
            cut_id,
            cut_version,
            delivery_version,
            str(manifest_path),
            str(audit_path),
            json.dumps(response, ensure_ascii=False, sort_keys=True),
            getattr(user, "agent", None),
        ),
    )
    return response
