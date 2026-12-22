"""Delivery gate, real deliverable materialisation + immutable manifest/audit.

Delivery checks (all must pass, otherwise 409 ``delivery_gate_failed`` with a
``reasons`` list):

* ``cut_frozen``   — a frozen ``episode_cut`` exists
* ``tracks_fresh`` — the cut's ``tracks[]`` still match the episode lanes
* ``q3_review``    — Q3 final review passed for *this* cut version
* ``audio_license``— every referenced audio asset is licensed and voice consent
  is valid (``audio_asset.license_status`` / ``voice_profile``)
* ``materialization`` — the delivered files are *real*: the cut is rendered
  with ffmpeg (``assemble``), subtitles are burned in when the ffmpeg build
  supports libass, stems are the real WAVs / extracted audio, and every
  checksum matches the bytes on disk.

``mode="auto"`` (default) degrades to an explicit placeholder only when the
media files exist but cannot be decoded by ffmpeg (mock/stub engine output);
the response then carries ``degraded: true``, ``video.real: false`` and the
``materialization.reasons``.  Missing files, stale tracks or an assemble
failure are always hard errors.  ``mode="strict"`` refuses even the degraded
fallback.
"""

from __future__ import annotations

import copy
import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..core.errors import Error
from .assemble import create_assemble_plan
from .audit import build_episode_audit, verify_delivered_checksums
from .ffmpeg_runner import resolve_runner
from .licensing import evaluate_license_gate, strict_audio_license_violations
from .media_ops import (
    burn_subtitles,
    extract_audio,
    media_summary,
    template_burn_subtitles,
    transform_to_template,
)
from .metadata_flow import (
    embed_artifact_metadata,
    metadata_embedding_enabled,
    metadata_payload,
)
from .models import AssembleRequest, DeliverRequest, SubtitlesRequest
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
    list_artifact_rows,
    new_id,
    series_row,
    tracks_from_row,
)
from .resolve_bridge import resolve_bridge_block
from .reviews_bridge import collect_review_summary
from .storage import (
    atomic_write_text,
    file_info,
    now_iso,
    output_root,
    relative_name,
    safe_segment,
    sha256_file,
    sha256_text,
)
from .subtitles import adapt_ass_for_template, generate_subtitles
from .templates import (
    TemplateError,
    resolve_delivery_template,
    resolve_template_fit,
)
from .timeline_build import resolve_track_path

HARD_MEDIA_CODES = {
    "clip_missing",
    "track_file_missing",
    "missing_track",
    "stale_tracks",
    "track_asset_stale",
    "invalid_timeline",
    "invalid_track_plan",
    "track_version_mismatch",
    "assembled_checksum_drift",
    "assemble_failed_verification",
    "overlay_missing",
    "overlay_not_decodable",
    "lut_missing",
    "lut_filter_unavailable",
    "stabilize_filter_unavailable",
}


def _load_text(path: str | None) -> str | None:
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        return None
    return target.read_text(encoding="utf8")


def _cut_subtitle_artifacts(db, cut_id: str, cut_version: int):
    rows = db.execute(
        """SELECT * FROM delivery_artifact
           WHERE kind IN ('srt','ass') AND deleted_at IS NULL
           ORDER BY version DESC, rowid DESC"""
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
    srt_artifact, ass_artifact = _cut_subtitle_artifacts(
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
        srt_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], document["srt"]["artifact_id"])
        )
        ass_artifact = artifact_row_to_dict(
            get_artifact_row(db, ep_row["id"], document["ass"]["artifact_id"])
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


def _placeholder_video(
    kind: str,
    episode_id: str,
    cut_id: str,
    cut_version: int,
    reasons: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps(
        {
            "placeholder": True,
            "degraded": True,
            "playable": False,
            "kind": kind,
            "episode_id": episode_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "reasons": reasons or [],
            "note": (
                "Placeholder metadata: real MP4 bytes could not be produced "
                "(ffmpeg or decodable media unavailable). Run assemble with "
                "execute=true on real render clips, or deliver with mode=strict "
                "to make this an error."
            ),
        },
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def _is_hard_reason(reason: dict[str, Any]) -> bool:
    """Missing/corrupt *registered* media blocks delivery; unregistered
    placeholder lanes degrade explicitly instead (mock engines, plan-only cuts)."""

    if reason.get("code") not in HARD_MEDIA_CODES:
        return False
    if reason.get("phase") not in (None, "assemble", "materialize", "reuse", "stems"):
        return False
    return not (reason.get("placeholder") or reason.get("placeholder_path"))


def _gate(gates: list, name: str, passed: bool, detail: dict[str, Any] | None = None) -> None:
    gates.append({"gate": name, "passed": bool(passed), "detail": detail or {}})


def _check(checks: list, name: str, passed: bool, detail: dict[str, Any] | None = None) -> None:
    checks.append({"check": name, "passed": bool(passed), "detail": detail or {}})


def _request_params(body, template_id: str | None) -> dict[str, Any]:
    """Delivery request options that affect the receipt/deliverables."""

    return {
        "mode": body.mode,
        "burn_in": bool(body.burn_in),
        "include_stems": bool(body.include_stems),
        "force_reassemble": bool(body.force_reassemble),
        "note": body.note,
        "template": template_id,
        "fps": body.fps,
        "fit": body.fit,
    }


def _stored_request_params(response: dict[str, Any]) -> dict[str, Any]:
    """Read request options from a receipt (new explicit block or legacy fields)."""

    stored = response.get("request_params")
    if isinstance(stored, Mapping):
        return dict(stored)
    derived: dict[str, Any] = {}
    if "mode" in response:
        derived["mode"] = response.get("mode")
    materialization = response.get("materialization")
    if isinstance(materialization, Mapping):
        burn = materialization.get("burn_in")
        if isinstance(burn, Mapping) and "requested" in burn:
            derived["burn_in"] = bool(burn.get("requested"))
    if "include_stems" in response:
        derived["include_stems"] = response.get("include_stems")
    if "note" in response:
        derived["note"] = response.get("note")
    return derived


def _latest_assembled_artifact(db, cut_id: str, cut_version: int) -> dict[str, Any] | None:
    rows = list_artifact_rows(
        db,
        db.execute(
            "SELECT episode_id FROM episode_cut WHERE id=?", (cut_id,)
        ).fetchone()["episode_id"],
        kinds=("assembled_video",),
    )
    for row in rows:
        item = artifact_row_to_dict(row)
        meta = item.get("metadata") or {}
        if meta.get("cut_id") != cut_id or int(meta.get("cut_version") or 0) != cut_version:
            continue
        if not item.get("path") or not Path(item["path"]).is_file():
            continue
        return item
    return None


def _materialize(
    db,
    settings,
    ep_row,
    cut_row,
    user,
    request,
    body,
    runner,
) -> dict[str, Any]:
    """Ensure a real rendered cut exists, then burn-in subtitles + stems."""

    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    result: dict[str, Any] = {
        "status": "pending",
        "degraded": False,
        "reasons": [],
        "assemble": None,
        "assembled_path": None,
        "assembled_sha256": None,
        "video": {},
        "burn_in": {},
        "stems": [],
        "expected_duration_sec": None,
        "expected_frames": None,
        "job_id": None,
    }
    issues: list[dict[str, Any]] = []
    artifact = None
    if not body.force_reassemble:
        artifact = _latest_assembled_artifact(db, cut_id, cut_version)
    assemble_response = None
    if artifact is not None:
        recorded = artifact.get("sha256")
        actual = sha256_file(artifact["path"])
        if recorded and actual and recorded != actual:
            issues.append(
                {
                    "code": "assembled_checksum_drift",
                    "phase": "reuse",
                    "artifact_id": artifact["id"],
                    "expected_sha256": recorded,
                    "actual_sha256": actual,
                    "path": artifact["path"],
                    "message": "cached assembled video does not match its recorded sha256",
                }
            )
            artifact = None
        else:
            meta = artifact.get("metadata") or {}
            result["assemble"] = {
                "reused": True,
                "artifact_id": artifact["id"],
                "version": artifact["version"],
                "job_id": meta.get("job_id"),
                "sha256": actual,
                "real": True,
            }
            result["job_id"] = meta.get("job_id")
            result["expected_frames"] = meta.get("expected_frames")
            result["expected_duration_sec"] = meta.get("expected_duration_sec")
    if artifact is None and not issues:
        try:
            assemble_response = create_assemble_plan(
                db,
                settings,
                ep_row,
                user,
                AssembleRequest(
                    cut_id=cut_id,
                    execute=True,
                    strict=False,
                ),
                request=request,
                idem_key=None,
            )
        except Error as exc:
            issues.append(
                {
                    "code": exc.code,
                    "phase": "assemble",
                    "status": exc.status,
                    "message": exc.code.replace("_", " "),
                    "details": exc.details,
                }
            )
            assemble_response = None
        if assemble_response is not None:
            result["assemble"] = {
                "reused": False,
                "job_id": assemble_response.get("job_id"),
                "job_status": assemble_response.get("status"),
                "executed": assemble_response.get("executed"),
                "execution_status": (assemble_response.get("execution") or {}).get("status"),
                "reasons": (assemble_response.get("execution") or {}).get("reasons") or [],
                "artifact_id": (assemble_response.get("artifact") or {}).get("artifact_id"),
                "expected_frames": (assemble_response.get("plan") or {}).get("expected_frames"),
                "expected_duration_sec": (assemble_response.get("plan") or {}).get(
                    "expected_duration_sec"
                ),
            }
            result["job_id"] = assemble_response.get("job_id")
            result["expected_frames"] = (assemble_response.get("plan") or {}).get(
                "expected_frames"
            )
            result["expected_duration_sec"] = (assemble_response.get("plan") or {}).get(
                "expected_duration_sec"
            )
            if assemble_response.get("executed"):
                result["assembled_path"] = (assemble_response.get("output") or {}).get("path")
                result["assembled_sha256"] = (assemble_response.get("artifact") or {}).get(
                    "sha256"
                )
                result["stems"] = assemble_response.get("stems") or []
            else:
                for reason in (assemble_response.get("execution") or {}).get("reasons") or []:
                    issues.append({**reason, "phase": "assemble"})

    if result["assembled_path"] is None and artifact is not None:
        result["assembled_path"] = artifact["path"]
        result["assembled_sha256"] = sha256_file(artifact["path"])
        meta = artifact.get("metadata") or {}
        result["stems"] = meta.get("stems") or []

    if result["assembled_path"] is None:
        result["reasons"] = issues
        result["status"] = "degraded"
        result["degraded"] = True
        return result

    assembled_path = Path(result["assembled_path"])
    if not assembled_path.is_file():
        issues.append(
            {
                "code": "clip_missing",
                "phase": "materialize",
                "path": str(assembled_path),
                "message": "assembled video file disappeared",
            }
        )
    else:
        summary = media_summary(runner, assembled_path) if runner is not None else {}
        expected_duration = result.get("expected_duration_sec")
        expected_frames = result.get("expected_frames")
        video_ok = bool(summary.get("decodable")) and summary.get("has_video") and summary.get(
            "has_audio"
        )
        if not video_ok:
            issues.append(
                {
                    "code": "assembled_not_decodable",
                    "phase": "materialize",
                    "path": str(assembled_path),
                    "message": "ffprobe could not decode the assembled video",
                }
            )
        result["video"] = {
            "path": str(assembled_path),
            "sha256": summary.get("sha256") or result.get("assembled_sha256"),
            "size_bytes": summary.get("size_bytes"),
            "duration_sec": summary.get("duration_sec"),
            "frame_count": summary.get("frame_count"),
            "has_video": summary.get("has_video"),
            "has_audio": summary.get("has_audio"),
            "decodable": summary.get("decodable"),
            "expected_duration_sec": expected_duration,
            "expected_frames": expected_frames,
        }

    # -- stems -----------------------------------------------------------
    stems: list[dict[str, Any]] = []
    lane_issues: list[dict[str, Any]] = []
    tracks = tracks_from_row(cut_row["tracks_json"])
    include_stems = bool(getattr(body, "include_stems", True))
    stem_sources = {
        str(item.get("track_type")): item
        for item in (result.get("stems") or [])
        if item.get("exists") and item.get("path") and Path(item["path"]).is_file()
    }
    if tracks:
        for ref in tracks:
            source = stem_sources.get(ref.type.value)
            if source is None:
                lane_issues.append(
                    {
                        "code": "stems_unavailable",
                        "phase": "stems",
                        "track_type": ref.type.value,
                        "asset_id": ref.asset_id,
                        "message": "no rendered stem for this audio lane",
                    }
                )
                continue
            if include_stems:
                stems.append(
                    {
                        "track_type": ref.type.value,
                        "asset_id": ref.asset_id,
                        "version": ref.version,
                        "source_path": source["path"],
                        "sha256": source.get("sha256"),
                        "size_bytes": source.get("size_bytes"),
                        "duration_sec": source.get("duration_sec"),
                        "placeholder": False,
                        "real": True,
                    }
                )
    elif include_stems and runner is not None and assembled_path.is_file() and result["video"].get("decodable"):
        stems.append(
            {
                "track_type": "native",
                "asset_id": f"native:{cut_id}:v{cut_version}",
                "version": cut_version,
                "source_path": str(assembled_path),
                "extract": True,
                "placeholder": False,
                "real": True,
            }
        )
    if include_stems:
        issues.extend(lane_issues)

    # -- subtitle burn-in -------------------------------------------------
    burn: dict[str, Any] = {"requested": bool(body.burn_in), "burned_in": False}
    if body.burn_in:
        _srt, ass_artifact = _cut_subtitle_artifacts(db, cut_id, cut_version)
        if ass_artifact is None:
            burn["reason"] = "no_ass_subtitles_for_cut"
            burn["message"] = "no ASS subtitle artifact found for this cut version"
        elif runner is None:
            burn["reason"] = "ffmpeg_unavailable"
        elif not assembled_path.is_file():
            burn["reason"] = "assembled_missing"
        else:
            burn["ass_path"] = ass_artifact["path"]
            burn["ass_artifact_id"] = ass_artifact["id"]
    result["burn_in"] = burn
    result["stems"] = stems
    result["lane_stem_issues"] = lane_issues
    result["reasons"] = issues
    if issues:
        result["status"] = "degraded"
        result["degraded"] = True
    else:
        result["status"] = "materialized"
    return result




def _latest_export_sha(
    db, episode_id: str, cut_id: str, cut_version: int, fmt: str = "fcpxml"
) -> str | None:
    """Latest exported artifact sha for this cut/version (for bridge receipt binding)."""

    rows = list_artifact_rows(db, episode_id, kinds=(fmt,))
    for row in rows:
        item = artifact_row_to_dict(row)
        metadata = item.get("metadata") or {}
        if metadata.get("cut_id") != cut_id:
            continue
        if int(metadata.get("cut_version") or 0) != int(cut_version):
            continue
        if item.get("sha256"):
            return item["sha256"]
    return None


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
    configured_template = getattr(settings, "delivery_template", None)
    template_name = body.template if body.template is not None else configured_template
    if (body.fps is not None or body.fit is not None) and template_name is None:
        raise Error(
            "invalid_input",
            422,
            fields=["template"],
            message="template is required when fps or fit is specified",
        )
    try:
        template = resolve_delivery_template(
            template_name, fps=body.fps, fit=body.fit
        )
    except TemplateError as exc:
        raise Error(
            "invalid_input", 422, fields=["template"], message=str(exc)
        ) from exc
    request_params = _request_params(body, template.id if template else None)
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    series = series_row(db, series_id)
    policy = col(series, "audio_policy", "native") or "native"
    source_width = int(col(series, "width", 1376) or 1376)
    source_height = int(col(series, "height", 768) or 768)
    effective_fit = (
        resolve_template_fit(template, source_width, source_height)
        if template is not None
        else None
    )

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
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
        )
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

    license_result = evaluate_license_gate(
        db, tracks, episode_id=episode_id, policy=policy
    )
    if body.mode == "strict" and license_result.get("passed"):
        strict_violations = strict_audio_license_violations(license_result)
        if strict_violations:
            license_result["passed"] = False
            license_result["violations"] = list(strict_violations)
            license_result["strict_blocked"] = True
    if not license_result.get("passed"):
        _gate(gates, "audio_license", False, license_result)
        for violation in license_result.get("violations") or []:
            reason = {
                "gate": "audio_license",
                "code": violation.get("code", "license_unverified"),
                "message": violation.get("message"),
                "asset_id": violation.get("asset_id"),
                "license_status": violation.get("license_status"),
            }
            if violation.get("track_type"):
                reason["track_type"] = violation["track_type"]
            if violation.get("audio_expected_reason"):
                reason["audio_expected_reason"] = violation["audio_expected_reason"]
            reasons.append(reason)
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
            mode=body.mode,
        )

    existing = db.execute(
        "SELECT * FROM delivery_receipt WHERE episode_id=? AND cut_id=? AND cut_version=?",
        (episode_id, cut_id, cut_version),
    ).fetchone()
    if existing is not None:
        response = json.loads(existing["response_json"])
        if body.mode == "strict" and response.get("degraded"):
            materialization = response.get("materialization") or {}
            replay_reasons = [
                {
                    "gate": "materialization",
                    "code": reason.get("code", "materialization_failed"),
                    "message": reason.get("message") or reason.get("code"),
                    "phase": reason.get("phase"),
                    "replayed_delivery_id": response.get("delivery_id"),
                }
                for reason in (materialization.get("reasons") or [])
            ] or [
                {
                    "gate": "materialization",
                    "code": "degraded_receipt",
                    "message": (
                        "an existing degraded delivery receipt exists for this cut "
                        "version; strict mode refuses degraded placeholders"
                    ),
                    "replayed_delivery_id": response.get("delivery_id"),
                }
            ]
            raise Error(
                "delivery_gate_failed",
                409,
                gates=response.get("gates") or gates,
                checks=response.get("checks") or [],
                reasons=replay_reasons,
                cut_id=cut_id,
                cut_version=cut_version,
                mode=body.mode,
                existing_delivery_id=response.get("delivery_id"),
            )
        stored_params = _stored_request_params(response)
        # ``request_params.template`` stores the *effective* template (request
        # value or ``Settings.delivery_template`` default).  Changing the
        # server default therefore intentionally makes an older receipt report
        # ``delivery_params_mismatch`` on replay; pass an explicit ``template``
        # or use a new cut version to avoid relying on the mutable default.
        mismatches: dict[str, dict[str, Any]] = {}
        for key, requested in request_params.items():
            if key not in stored_params:
                # Legacy receipts predate template/fps/fit; only treat a new
                # non-null request value as a mismatch against a missing key.
                if key in ("template", "fps", "fit") and requested is not None:
                    mismatches[key] = {"receipt": None, "requested": requested}
                continue
            receipt_value = stored_params[key]
            if receipt_value is not None and receipt_value != requested:
                mismatches[key] = {"receipt": receipt_value, "requested": requested}
            elif receipt_value is None and requested is not None and key in (
                "template",
                "fps",
                "fit",
            ):
                mismatches[key] = {"receipt": receipt_value, "requested": requested}
        if mismatches:
            raise Error(
                "delivery_params_mismatch",
                409,
                cut_id=cut_id,
                cut_version=cut_version,
                mismatches=mismatches,
                requested_params=request_params,
                receipt_params=stored_params,
                receipt_delivery_id=response.get("delivery_id"),
                message=(
                    "a delivery receipt already exists for this cut version with "
                    "different request parameters"
                ),
            )
        response["idempotent_replay"] = True
        response["resolve_bridge"] = resolve_bridge_block(
            settings,
            db,
            episode_id,
            cut_id=cut_id,
            cut_version=cut_version,
            fmt="fcpxml",
            export_sha256=_latest_export_sha(db, episode_id, cut_id, cut_version),
            require_export_sha=True,
        )
        return response

    strict = body.mode == "strict"
    runner = resolve_runner(settings, request)
    runner_available = bool(getattr(runner, "available", False))
    if not runner_available:
        runner = None

    # Subtitles first: the burn-in step needs the ASS file for this cut version.
    cut = cut_to_dict(db, cut_row)
    try:
        srt_artifact, ass_artifact, srt_text, ass_text = _ensure_subtitles(
            db, settings, ep_row, cut_row, user, request
        )
    except Error as exc:
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=[
                {
                    "check": "subtitles",
                    "passed": False,
                    "detail": {"code": exc.code, "details": exc.details},
                }
            ],
            reasons=[
                {
                    "gate": "subtitles",
                    "code": exc.code,
                    "message": "cannot generate subtitles for this cut",
                    "details": exc.details,
                }
            ],
            cut_id=cut_id,
            cut_version=cut_version,
        ) from exc

    checks: list[dict[str, Any]] = []
    materialization = _materialize(
        db, settings, ep_row, cut_row, user, request, body, runner
    )
    material_reasons = materialization.get("reasons") or []
    hard = [r for r in material_reasons if _is_hard_reason(r)]
    if strict and material_reasons:
        blocking = material_reasons
    else:
        blocking = hard
    if blocking:
        _check(checks, "materialization", False, {"reasons": blocking})
        for reason in blocking:
            reasons.append(
                {
                    "gate": "materialization",
                    "code": reason.get("code", "materialization_failed"),
                    "message": reason.get("message") or reason.get("code"),
                    "phase": reason.get("phase"),
                    "details": reason,
                }
            )
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=checks,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
            mode=body.mode,
        )
    degraded = bool(materialization.get("degraded"))
    _check(
        checks,
        "materialization",
        not degraded,
        {
            "status": materialization.get("status"),
            "degraded": degraded,
            "reasons": material_reasons,
            "assemble": materialization.get("assemble"),
        },
    )
    lane_stem_issues = materialization.get("lane_stem_issues") or []
    if strict and not body.include_stems and lane_stem_issues:
        _check(
            checks,
            "stems",
            False,
            {
                "count": 0,
                "requested": False,
                "lane_issues": lane_stem_issues,
            },
        )
        for issue in lane_stem_issues:
            reasons.append(
                {
                    "gate": "materialization",
                    "code": issue.get("code", "stems_unavailable"),
                    "message": issue.get("message") or issue.get("code"),
                    "phase": issue.get("phase", "stems"),
                    "details": issue,
                }
            )
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=checks,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
            mode=body.mode,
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

    video_info: dict[str, Any] = {
        "real": False,
        "degraded": degraded,
        "burned_in": False,
        "degraded_reasons": material_reasons if degraded else [],
    }
    template_info: dict[str, Any] = {
        "requested": template.id if template is not None else None,
        "applied": False,
        "fps": template.fps if template is not None else None,
        "fit": template.fit if template is not None else None,
        "effective_fit": effective_fit,
        "width": template.width if template is not None else None,
        "height": template.height if template is not None else None,
        "audio": "copy" if template is not None else None,
    }
    template_failure: dict[str, Any] | None = None
    video_info["template"] = template_info
    delivery_warnings: list[str] = []
    burn_info: dict[str, Any] = dict(materialization.get("burn_in") or {})
    assembled_path = materialization.get("assembled_path")
    if degraded or not assembled_path or not Path(assembled_path).is_file():
        placeholder_reasons = material_reasons
        atomic_write_text(
            full_subs_path,
            _placeholder_video(
                "full_subs", episode_id, cut_id, cut_version, placeholder_reasons
            ),
        )
        atomic_write_text(
            nosubs_path,
            _placeholder_video(
                "full_nosubs", episode_id, cut_id, cut_version, placeholder_reasons
            ),
        )
        video_info["note"] = (
            "degraded placeholder: real MP4 bytes could not be produced"
        )
        if template is not None:
            template_info["reason"] = "degraded_placeholder"
        video_info["embedded_metadata"] = {
            "full_subs": {
                "enabled": metadata_embedding_enabled(),
                "attempted": False,
                "ok": False,
                "status": "skipped",
                "reason": "placeholder_not_media",
                "media_type": None,
                "schema": None,
            },
            "full_nosubs": {
                "enabled": metadata_embedding_enabled(),
                "attempted": False,
                "ok": False,
                "status": "skipped",
                "reason": "placeholder_not_media",
                "media_type": None,
                "schema": None,
            },
        }
    else:
        assembled = Path(assembled_path)
        allowed_roots = (str(Path(settings.data_root).resolve()),)

        def _produce_variant(source: Path, target: Path) -> dict[str, Any]:
            if template is None:
                shutil.copyfile(source, target)
                return {"ok": True, "applied": False}
            if runner is None:
                return {
                    "ok": False,
                    "applied": False,
                    "reason": "ffmpeg_unavailable",
                    "message": "ffmpeg runner is unavailable",
                    "command": None,
                    "result": None,
                }
            result = transform_to_template(
                runner,
                source,
                target,
                template,
                source_width=source_width,
                source_height=source_height,
                fit=effective_fit,
                allowed_roots=allowed_roots,
            )
            ok = bool(result.get("ok")) and target.is_file()
            return {
                "ok": ok,
                "applied": ok,
                "reason": None if ok else (result.get("reason") or "template_transform_failed"),
                "message": result.get("message"),
                "command": result.get("command"),
                "result": result.get("result"),
            }

        burned = False
        adapted_ass_path = (delivery_dir / f".{ep_name}_template.ass").resolve()
        burn_result: dict[str, Any] | None = None
        if template is None and body.burn_in and burn_info.get("ass_path") and runner is not None:
            burn_target = full_subs_path
            burn_result = burn_subtitles(
                runner, assembled, burn_info["ass_path"], burn_target
            )
            burn_info.update(
                {
                    "executed": burn_result.get("executed"),
                    "ok": burn_result.get("ok"),
                    "reason": burn_result.get("reason"),
                    "message": burn_result.get("message"),
                }
            )
            if burn_result.get("ok") and burn_target.is_file():
                burned = True
                burn_info["burned_in"] = True
            else:
                burn_info["burned_in"] = False
                burn_info.setdefault(
                    "reason",
                    burn_result.get("reason") or "burn_in_failed",
                )
        if template is None:
            if not burned:
                shutil.copyfile(assembled, full_subs_path)
                burn_info["burned_in"] = False
                if body.burn_in and not burn_info.get("reason"):
                    burn_info["reason"] = "burn_in_skipped"
            shutil.copyfile(assembled, nosubs_path)
        else:
            # Subtitles are burned AFTER the template scale/crop in one ffmpeg
            # pass, with the ASS PlayRes/styles adapted to the target frame.
            if body.burn_in and burn_info.get("ass_path") and runner is not None:
                adapted_text = adapt_ass_for_template(
                    ass_text,
                    source_width=source_width,
                    source_height=source_height,
                    target_width=template.width,
                    target_height=template.height,
                    fit=effective_fit or "pad",
                )
                atomic_write_text(adapted_ass_path, adapted_text)
                burn_info["template_adapted_ass"] = {
                    "enabled": True,
                    "source_play_res": {"width": source_width, "height": source_height},
                    "target_play_res": {
                        "width": template.width,
                        "height": template.height,
                    },
                    "fit": effective_fit,
                    "sha256": sha256_text(adapted_text),
                    "size_bytes": len(adapted_text.encode("utf8")),
                    "single_pass_with_template": True,
                }
                burn_result = template_burn_subtitles(
                    runner,
                    assembled,
                    adapted_ass_path,
                    full_subs_path,
                    template,
                    fps=template.fps,
                    source_width=source_width,
                    source_height=source_height,
                    fit=effective_fit,
                    allowed_roots=allowed_roots,
                )
                burn_info.update(
                    {
                        "executed": burn_result.get("executed"),
                        "ok": burn_result.get("ok"),
                        "reason": burn_result.get("reason"),
                        "message": burn_result.get("message"),
                    }
                )
                if burn_result.get("ok") and full_subs_path.is_file():
                    burned = True
                    burn_info["burned_in"] = True
                else:
                    burn_info["burned_in"] = False
                    burn_info.setdefault(
                        "reason",
                        burn_result.get("reason") or "template_burn_in_failed",
                    )
                if adapted_ass_path.is_file():
                    adapted_ass_path.unlink()
            if burned:
                subs_result = {
                    "ok": True,
                    "applied": True,
                    "burned_in": True,
                    "single_pass": True,
                    "command": (burn_result or {}).get("command"),
                }
            else:
                if full_subs_path.is_file():
                    full_subs_path.unlink()
                subs_result = _produce_variant(assembled, full_subs_path)
                if body.burn_in and burn_info.get("reason"):
                    subs_result["burn_in_reason"] = burn_info.get("reason")
            nosubs_result = _produce_variant(assembled, nosubs_path)
            template_info["variants"] = {
                "full_subs": {
                    key: value
                    for key, value in subs_result.items()
                    if key not in ("command", "result")
                },
                "full_nosubs": {
                    key: value
                    for key, value in nosubs_result.items()
                    if key not in ("command", "result")
                },
            }
            template_info["commands"] = {
                "full_subs": subs_result.get("command"),
                "full_nosubs": nosubs_result.get("command"),
            }
            if not subs_result.get("ok") or not nosubs_result.get("ok"):
                failed_variant = (
                    "full_subs" if not subs_result.get("ok") else "full_nosubs"
                )
                failed = (
                    subs_result if not subs_result.get("ok") else nosubs_result
                )
                template_failure = {
                    "variant": failed_variant,
                    "reason": failed.get("reason") or "template_transform_failed",
                    "message": failed.get("message"),
                    "result": failed.get("result"),
                }
            else:
                template_info["applied"] = True
            if adapted_ass_path.is_file():
                adapted_ass_path.unlink()
            if template_failure is not None:
                for partial in (full_subs_path, nosubs_path):
                    if partial.is_file():
                        partial.unlink()
        if not burned:
            burn_info["burned_in"] = False
            if body.burn_in and not burn_info.get("reason"):
                burn_info["reason"] = "burn_in_skipped"
        video_info.update(
            {
                "real": True,
                "burned_in": burned,
                "source_path": str(assembled),
                "source_sha256": materialization.get("assembled_sha256"),
                "duration_sec": (materialization.get("video") or {}).get("duration_sec"),
                "frame_count": (materialization.get("video") or {}).get("frame_count"),
                "has_video": (materialization.get("video") or {}).get("has_video"),
                "has_audio": (materialization.get("video") or {}).get("has_audio"),
                "decodable": (materialization.get("video") or {}).get("decodable"),
                "expected_duration_sec": (materialization.get("video") or {}).get(
                    "expected_duration_sec"
                ),
                "expected_frames": (materialization.get("video") or {}).get(
                    "expected_frames"
                ),
                "note": None
                if burned
                else "full_subs is the unsubtitled cut; see subtitles sidecars",
            }
        )
        embedded_results: dict[str, Any] = {}
        expected_frames = (materialization.get("video") or {}).get("expected_frames")
        expected_duration = (materialization.get("video") or {}).get(
            "expected_duration_sec"
        )
        for deliverable_key, target_path in (
            ("full_subs", full_subs_path),
            ("full_nosubs", nosubs_path),
        ):
            payload = metadata_payload(
                schema_version=1,
                artifact_kind="delivery_video",
                deliverable=deliverable_key,
                delivery_id=delivery_id,
                delivery_version=delivery_version,
                episode_id=episode_id,
                series_id=series_id,
                cut_id=cut_id,
                cut_version=cut_version,
                audio_policy=policy,
                expected_frames=expected_frames,
                expected_duration_sec=expected_duration,
                burned_in=bool(video_info.get("burned_in"))
                if deliverable_key == "full_subs"
                else False,
                embedded_at=now_iso(),
            )
            embedded = embed_artifact_metadata(
                target_path, payload, runner=runner
            )
            embedded_results[deliverable_key] = embedded
            if embedded.get("status") == "failed":
                delivery_warnings.append(
                    f"embedded_metadata_failed:{deliverable_key}:"
                    f"{embedded.get('reason') or 'unknown'}"
                )
        video_info["embedded_metadata"] = embedded_results
        if runner is not None:
            probed_outputs: dict[str, dict[str, Any]] = {}
            for output_key, output_path in (
                ("full_subs", full_subs_path),
                ("full_nosubs", nosubs_path),
            ):
                if not output_path.is_file():
                    continue
                summary = media_summary(runner, output_path)
                probed_video = summary.get("video") or {}
                probed_outputs[output_key] = {
                    "path": str(output_path),
                    "decodable": summary.get("decodable"),
                    "duration_sec": summary.get("duration_sec"),
                    "frame_count": summary.get("frame_count"),
                    "has_video": summary.get("has_video"),
                    "has_audio": summary.get("has_audio"),
                    "width": probed_video.get("width"),
                    "height": probed_video.get("height"),
                    "fps": probed_video.get("fps"),
                }
                if output_key == "full_subs":
                    video_info["full_subs"] = {
                        key: summary.get(key)
                        for key in (
                            "decodable",
                            "duration_sec",
                            "frame_count",
                            "has_video",
                            "has_audio",
                        )
                    }
            if template is not None and probed_outputs:
                output_checks: dict[str, Any] = {}
                for output_key, item in probed_outputs.items():
                    width = item.get("width")
                    height = item.get("height")
                    verified = (
                        None
                        if width is None or height is None
                        else (
                            int(width) == template.width
                            and int(height) == template.height
                        )
                    )
                    output_checks[output_key] = {
                        "width": width,
                        "height": height,
                        "fps": item.get("fps"),
                        "verified": verified,
                    }
                template_info["outputs"] = output_checks
                primary = output_checks.get("full_subs") or next(
                    iter(output_checks.values())
                )
                template_info["actual"] = {
                    "width": primary.get("width"),
                    "height": primary.get("height"),
                    "fps": primary.get("fps"),
                }
                known = [
                    bool(item["verified"])
                    for item in output_checks.values()
                    if item["verified"] is not None
                ]
                template_info["verified"] = (
                    all(known) if known else None
                )
                if template_info["verified"] is False:
                    mismatches = [
                        f"{key}:{item['width']}x{item['height']}"
                        for key, item in output_checks.items()
                        if item["verified"] is False
                    ]
                    delivery_warnings.append(
                        "template_output_dimensions_mismatch:"
                        + ",".join(mismatches)
                        + f"!={template.width}x{template.height}"
                    )
    if template_failure is not None and template is not None:
        _check(checks, "template", False, template_failure)
        reasons.append(
            {
                "gate": "materialization",
                "code": "template_transform_failed",
                "message": template_failure.get("message")
                or (
                    f"delivery template {template.id!r} conversion failed "
                    f"({template_failure.get('reason')})"
                ),
                "phase": "template",
                "template": template.id,
                "variant": template_failure.get("variant"),
                "details": template_failure.get("result"),
            }
        )
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=checks,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
            mode=body.mode,
        )
    if (
        template is not None
        and template_info.get("verified") is False
        and strict
    ):
        _check(
            checks,
            "template",
            False,
            {
                "template": template.id,
                "verified": False,
                "outputs": template_info.get("outputs"),
            },
        )
        reasons.append(
            {
                "gate": "materialization",
                "code": "template_output_dimensions_mismatch",
                "message": (
                    f"delivery template {template.id!r} output dimensions do not "
                    f"match {template.width}x{template.height}"
                ),
                "phase": "template",
                "template": template.id,
                "outputs": template_info.get("outputs"),
            }
        )
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=checks,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
            mode=body.mode,
        )
    if template is not None:
        _check(
            checks,
            "template",
            (bool(template_info.get("applied")) or degraded)
            and template_info.get("verified") is not False,
            {
                "template": template.id,
                "applied": bool(template_info.get("applied")),
                "verified": template_info.get("verified"),
                "width": template.width,
                "height": template.height,
                "fps": template.fps,
                "fit": template.fit,
                "effective_fit": effective_fit,
                "audio": "copy",
            },
        )
    burn_failed = bool(body.burn_in and not video_info["burned_in"])
    burn_blocking = bool(strict and burn_failed)
    _check(
        checks,
        "video_deliverables",
        (video_info["real"] or degraded) and not burn_blocking,
        {
            "real": video_info["real"],
            "burned_in": video_info["burned_in"],
            "burn_in_requested": bool(body.burn_in),
            "burn_in_reason": burn_info.get("reason") if burn_failed else None,
        },
    )
    if burn_blocking:
        burn_code = burn_info.get("reason") or "burn_in_failed"
        reasons.append(
            {
                "gate": "materialization",
                "code": burn_code,
                "message": burn_info.get("message")
                or f"subtitle burn-in failed ({burn_code})",
                "phase": "burn_in",
                "requested_burn_in": True,
                "burn_in": copy.deepcopy(burn_info),
            }
        )
        raise Error(
            "delivery_gate_failed",
            409,
            gates=gates,
            checks=checks,
            reasons=reasons,
            cut_id=cut_id,
            cut_version=cut_version,
            mode=body.mode,
        )

    atomic_write_text(srt_path, srt_text)
    atomic_write_text(ass_path, ass_text)

    stems_dir = (delivery_dir / "stems").resolve()
    stems_entries: list[dict[str, Any]] = []
    stem_specs: list[dict[str, Any]] = []
    if body.include_stems:
        stems_dir.mkdir(parents=True, exist_ok=True)
        stem_specs = list(materialization.get("stems") or [])
        if not stem_specs:
            # Degraded delivery: keep per-track stem metadata (never fake WAV bytes).
            for ref in tracks:
                resolved = resolve_track_path(db, settings, ep_row, ref)
                stem_specs.append(
                    {
                        "track_type": ref.type.value,
                        "asset_id": ref.asset_id,
                        "version": ref.version,
                        "source_path": resolved["path"],
                        "path_source": resolved["path_source"],
                        "source_exists": resolved["path_exists"],
                        "placeholder": True,
                        "real": False,
                    }
                )
    for entry in stem_specs:
        stem_base = (
            f"{safe_segment(entry['track_type'])}_"
            f"{safe_segment(str(entry['asset_id']))}_v{safe_segment(str(entry['version']))}"
        )
        stem_path = (stems_dir / f"{stem_base}.wav").resolve()
        meta_path = (stems_dir / f"{stem_base}.json").resolve()
        real = False
        extract_note = None
        if entry.get("placeholder"):
            extract_note = "degraded_placeholder"
        elif entry.get("extract") and runner is not None:
            extracted = extract_audio(runner, entry["source_path"], stem_path)
            real = bool(extracted.get("ok")) and stem_path.is_file()
            extract_note = None if real else extracted.get("reason")
        elif entry.get("source_path") and Path(entry["source_path"]).is_file():
            shutil.copyfile(entry["source_path"], stem_path)
            real = stem_path.is_file()
            extract_note = None
        else:
            extract_note = "stem_source_missing"
        meta_payload = {
            "track_type": entry["track_type"],
            "asset_id": entry["asset_id"],
            "version": entry["version"],
            "source_path": entry.get("source_path"),
            "source_exists": bool(
                entry.get("source_path") and Path(entry["source_path"]).is_file()
            ),
            "stem_path": str(stem_path),
            "path": str(stem_path),
            "relative": relative_name(delivery_dir, stem_path),
            "real": real,
            "placeholder": not real,
            "extract_note": extract_note,
            "sha256": sha256_file(stem_path) if real else None,
            "size_bytes": stem_path.stat().st_size if real else None,
            "note": (
                "rendered stem copied from the assemble mix"
                if real
                else "stem metadata only; run assemble with execute=true to render WAV stems"
            ),
        }
        meta_text = json.dumps(meta_payload, ensure_ascii=False, indent=2, sort_keys=True)
        atomic_write_text(meta_path, meta_text)
        stems_entries.append(
            {
                **meta_payload,
                "metadata_path": str(meta_path),
                "metadata_sha256": sha256_text(meta_text),
                "metadata_size_bytes": len(meta_text.encode("utf8")),
            }
        )
    stems_check_passed = (
        all(not stem["placeholder"] for stem in stems_entries) or not stems_entries
    ) and not lane_stem_issues
    _check(
        checks,
        "stems",
        stems_check_passed,
        {
            "count": len(stems_entries),
            "requested": bool(body.include_stems),
            "lane_issues": lane_stem_issues,
        },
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
    for entry in stems_entries:
        if not entry["placeholder"]:
            prelim.append(checksum_entry(Path(entry["path"])))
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
        "alignment": srt_meta.get("alignment"),
        "gloss_count": srt_meta.get("gloss_count"),
        "burned_in": video_info["burned_in"],
    }

    manifest_artifact_id = new_id("art")
    checksums_artifact_id = new_id("art")

    def video_deliverable(path: Path, entry: dict[str, Any], key: str) -> dict[str, Any]:
        return {
            "path": str(path),
            "relative": entry["relative"],
            "sha256": entry["sha256"],
            "size_bytes": entry["size_bytes"],
            "placeholder": not video_info["real"],
            "real": video_info["real"],
            "degraded": degraded,
            "duration_sec": video_info.get("duration_sec"),
            "frame_count": video_info.get("frame_count"),
            "burned_in": video_info["burned_in"] if key == "full_subs" else False,
            "container": "mp4" if video_info["real"] else "json_placeholder",
        }

    deliverables_plan = {
        "full_subs": video_deliverable(full_subs_path, prelim[0], "full_subs"),
        "full_nosubs": video_deliverable(nosubs_path, prelim[1], "full_nosubs"),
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
        "mode": body.mode,
        "degraded": degraded,
        "include_stems": bool(body.include_stems),
        "note": body.note,
        "request_params": copy.deepcopy(request_params),
        "template": copy.deepcopy(template_info),
    }
    audit_report["materialization"] = {
        key: materialization.get(key)
        for key in ("status", "degraded", "assemble", "expected_frames", "expected_duration_sec")
    }
    audit_report["materialization"]["burn_in"] = copy.deepcopy(burn_info)
    audit_report["materialization"]["reasons"] = material_reasons
    audit_report["video"] = video_info
    audit_report["delivery_template"] = copy.deepcopy(template_info)
    audit_report["embedded_metadata"] = video_info.get("embedded_metadata")
    audit_report["warnings"] = list(delivery_warnings)
    audit_report["renders"] = audit_report.get("renders") or []
    audit_report["subtitles"] = {**audit_report.get("subtitles", {}), **subtitles_summary}
    audit_report["deliverables"] = copy.deepcopy(deliverables_plan)
    audit_report["checksums"] = {
        "algorithm": "sha256",
        "files": {entry["relative"]: entry["sha256"] for entry in prelim},
    }
    pre_verification = verify_delivered_checksums(
        {
            key: value
            for key, value in deliverables_plan.items()
            if key not in ("audit_report", "manifest", "checksums")
        }
    )
    _check(
        checks,
        "checksums",
        pre_verification["ok"],
        {"checked": pre_verification["checked"], "drifted": pre_verification["drifted"]},
    )
    audit_report["gates"] = copy.deepcopy(gates)
    audit_report["checks"] = copy.deepcopy(checks)
    audit_report["audit_scope"] = {
        "cut": True,
        "reviews": review_summary.get("source"),
        "delivery_receipt": False,
        "subtitles": True,
        "dialogue_check": bool(audit_report.get("dialogue_check", {}).get("available")),
        "provider_models": bool(audit_report.get("provider_models", {}).get("prompts")),
        "costs": bool(audit_report.get("costs", {}).get("available")),
    }
    audit_report["sources"] = {
        "review_center": "GET /api/v1/episodes/{ep}/audit-report (owned by app.reviews)",
        "delivery_audit": "GET /api/v1/episodes/{ep}/delivery-audit",
        "review_summary": review_summary.get("source"),
        "license_gate": "audio_asset.license_status + voice_profile consent",
        "media": "delivery_artifact (sha256/size) + ffprobe facts recorded by assemble",
    }
    audit_report["schema"] = "tela.delivery.delivery_audit.v1"
    audit_text = json.dumps(audit_report, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(audit_path, audit_text)
    audit_info = file_info(audit_path)
    deliverables_plan["audit_report"]["sha256"] = audit_info["sha256"]
    deliverables_plan["audit_report"]["size_bytes"] = audit_info["size_bytes"]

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
                "placeholder": bool(deliverables_plan[key].get("placeholder")),
                "real": bool(deliverables_plan[key].get("real", not deliverables_plan[key].get("placeholder"))),
                "has_video": video_info.get("has_video"),
                "duration_sec": video_info.get("duration_sec"),
                "frame_count": video_info.get("frame_count"),
                "burned_in": deliverables_plan[key].get("burned_in"),
            },
            created_by=getattr(user, "agent", None),
        )
    artifact_docs.setdefault("stems", [])
    for entry in stems_entries:
        target_path = Path(entry["metadata_path"] if entry["placeholder"] else entry["path"])
        info = file_info(target_path)
        artifact_docs["stems"].append(
            insert_artifact(
                db,
                episode_id=episode_id,
                series_id=series_id,
                kind="delivery_stem" if not entry["placeholder"] else "delivery_stem_meta",
                version=delivery_version,
                cut_id=cut_id,
                cut_version=cut_version,
                path=str(target_path),
                sha256=info["sha256"],
                size_bytes=info["size_bytes"],
                metadata={
                    "delivery_id": delivery_id,
                    "track_type": entry["track_type"],
                    "asset_id": entry["asset_id"],
                    "version": entry["version"],
                    "stem_path": entry["stem_path"],
                    "placeholder": entry["placeholder"],
                    "real": not entry["placeholder"],
                    "metadata_path": entry["metadata_path"],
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
        "mode": body.mode,
        "degraded": degraded,
        "include_stems": bool(body.include_stems),
        "note": body.note,
        "request_params": copy.deepcopy(request_params),
        "delivery_template": copy.deepcopy(template_info),
        "cut": cut_summary(cut),
        "gates": gates,
        "checks": checks,
        "materialization": {
            "status": materialization.get("status"),
            "assemble": materialization.get("assemble"),
            "burn_in": burn_info,
            "reasons": material_reasons,
        },
        "video": video_info,
        "warnings": list(delivery_warnings),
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
    deliverables_plan["manifest"]["sha256"] = manifest_info["sha256"]
    deliverables_plan["manifest"]["size_bytes"] = manifest_info["size_bytes"]
    checksum_files[manifest_name] = manifest_info["sha256"]
    checksums_text = json.dumps(
        {"algorithm": "sha256", "files": checksum_files},
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    atomic_write_text(checksums_path, checksums_text)
    checksums_info = file_info(checksums_path)
    deliverables_plan["checksums"]["sha256"] = checksums_info["sha256"]
    deliverables_plan["checksums"]["size_bytes"] = checksums_info["size_bytes"]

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
            "degraded": degraded,
            "real": video_info["real"],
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
    for entry, doc in zip(response_stems, artifact_docs["stems"], strict=False):
        entry["artifact_id"] = doc["id"]
        entry["url"] = artifact_url(episode_id, doc["id"])
    response_deliverables["stems"] = response_stems
    response_deliverables["manifest"]["artifact_id"] = manifest_artifact["id"]
    response_deliverables["manifest"]["url"] = artifact_url(episode_id, manifest_artifact["id"])
    response_deliverables["manifest"]["sha256"] = manifest_info["sha256"]
    response_deliverables["manifest"]["size_bytes"] = manifest_info["size_bytes"]
    response_deliverables["checksums"]["artifact_id"] = checksums_artifact["id"]
    response_deliverables["checksums"]["url"] = artifact_url(
        episode_id, checksums_artifact["id"]
    )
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
            "degraded": degraded,
            "real_video": video_info["real"],
            "burned_in": video_info["burned_in"],
            "include_stems": bool(body.include_stems),
            "note": body.note,
            "template": template.id if template is not None else None,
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

    verification = verify_delivered_checksums(deliverables_plan)

    response = {
        "delivery_id": delivery_id,
        "episode_id": episode_id,
        "series_id": series_id,
        "version": delivery_version,
        "idempotent_replay": False,
        "created_at": stamp,
        "created_by": getattr(user, "agent", None),
        "audio_policy": policy,
        "mode": body.mode,
        "degraded": degraded,
        "include_stems": bool(body.include_stems),
        "note": body.note,
        "request_params": copy.deepcopy(request_params),
        "delivery_template": copy.deepcopy(template_info),
        "cut": cut_summary(cut),
        "gates": gates,
        "checks": checks,
        "materialization": {
            "status": materialization.get("status"),
            "degraded": degraded,
            "assemble": materialization.get("assemble"),
            "burn_in": burn_info,
            "reasons": material_reasons,
            "expected_frames": materialization.get("expected_frames"),
            "expected_duration_sec": materialization.get("expected_duration_sec"),
            "job_id": materialization.get("job_id"),
        },
        "video": video_info,
        "warnings": list(delivery_warnings),
        "review": manifest_data["review"],
        "license": license_result,
        "subtitles": subtitles_summary,
        "deliverables": response_deliverables,
        "checksums": {
            "algorithm": "sha256",
            "files": all_checksums,
            "path": str(checksums_path),
            "verification": {
                "checked": verification["checked"],
                "drifted": verification["drifted"],
                "unverifiable_count": verification.get("unverifiable_count", 0),
                "ok": verification["ok"],
            },
        },
        "manifest": manifest_data,
        "audit_report": audit_report,
        "resolve_bridge": resolve_bridge_block(
            settings,
            db,
            episode_id,
            cut_id=cut_id,
            cut_version=cut_version,
            fmt="fcpxml",
            export_sha256=_latest_export_sha(db, episode_id, cut_id, cut_version),
            require_export_sha=True,
        ),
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
