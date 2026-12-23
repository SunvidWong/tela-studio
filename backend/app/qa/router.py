"""REST endpoints for configuration-level QA diagnosis.

- ``POST /api/v1/qa/diagnose``: diagnose a supplied QA report + render
  sidecar/preset/request/prompt/attempt history.
- ``GET  /api/v1/jobs/{job_id}/diagnosis``: diagnose a stored generation job
  using its render row, sidecar file and sibling renders/QA reports.

Both endpoints are read-only computations and require the ``read`` scope.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import Principal, require
from app.generation.store import render_dict

from .config_diagnosis import DEFAULT_STOP_AFTER_FAILURES, diagnose_config

router = APIRouter(prefix="/api/v1")

Reader = Annotated[Principal, Depends(require("read"))]


class QADiagnoseRequest(BaseModel):
    """Inputs for ``POST /api/v1/qa/diagnose`` (all optional; whatever exists)."""

    model_config = ConfigDict(extra="forbid")

    qa_report: dict[str, Any] | list[dict[str, Any]] | None = None
    sidecar: dict[str, Any] | None = None
    preset: str | dict[str, Any] | None = None
    request: dict[str, Any] | None = None
    prompt: str | None = None
    first_frame: str | dict[str, Any] | None = None
    attempts: list[Any] = Field(default_factory=list, max_length=50)
    prompt_config: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] | None = None
    config_context: dict[str, Any] = Field(default_factory=dict)
    repeat_threshold: int = Field(default=DEFAULT_STOP_AFTER_FAILURES, ge=2, le=10)


@router.post("/qa/diagnose")
def diagnose_qa(body: QADiagnoseRequest, user: Reader) -> dict[str, Any]:
    """Return structured ``config_suspicion`` + the 2-failure retry decision."""

    return diagnose_config(
        qa_report=body.qa_report,
        sidecar=body.sidecar,
        preset=body.preset,
        request=body.request,
        prompt=body.prompt,
        first_frame=body.first_frame,
        attempts=body.attempts or None,
        repeat_threshold=body.repeat_threshold,
        prompt_config=body.prompt_config or None,
        expected=body.expected,
        config_context=body.config_context or None,
    )


def _read_json_file(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        target = Path(path)
        if not target.is_file():
            return None
        parsed = json.loads(target.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _embedded_qa_report(sidecar: dict[str, Any] | None) -> dict[str, Any] | list[dict[str, Any]] | None:
    if not isinstance(sidecar, dict):
        return None
    for key in ("qa_report", "qa_result", "qa"):
        value = sidecar.get(key)
        if isinstance(value, dict) and ("checks" in value or "layers" in value):
            return value
        if isinstance(value, list):
            return value
        if isinstance(value, str) and value.strip():
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, (dict, list)):
                return parsed
    return None


def _qa_report_for_render(render: dict[str, Any] | None, sidecar: dict[str, Any] | None) -> Any:
    embedded = _embedded_qa_report(sidecar)
    if embedded is not None:
        return embedded
    if not isinstance(render, dict):
        return None
    render_id = str(render.get("id") or "")
    candidates: list[Path] = []
    output_path = render.get("output_path") or (sidecar or {}).get("output")
    if isinstance(output_path, str) and output_path:
        out = Path(output_path)
        candidates.extend(
            [
                out.with_suffix(".qa_report.json"),
                out.parent / "qa" / render_id / "qa_report.json",
                out.parent / f"{render_id}_qa" / "qa_report.json",
            ]
        )
    sidecar_path = render.get("sidecar_path")
    if isinstance(sidecar_path, str) and sidecar_path:
        side = Path(sidecar_path)
        candidates.append(side.parent / f"{render_id}.qa_report.json")
    for candidate in candidates:
        report = _read_json_file(str(candidate))
        if report is not None and ("checks" in report or "layers" in report):
            return report
    return None


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _first_nonempty(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def _canonical_lora(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return _canonical_json(value)
    out = []
    for item in items:
        if isinstance(item, dict):
            out.append(
                {
                    "name": item.get("name") or item.get("file") or item.get("path"),
                    "weight": item.get("weight", item.get("strength", 1.0)),
                }
            )
        elif isinstance(item, str):
            out.append(item)
    return sorted(out, key=lambda entry: _canonical_json(entry))


def _render_request_signature(render: dict[str, Any]) -> str:
    """Config fingerprint of the submitted render request (ignores seed/time)."""

    prompt = str(render.get("prompt") or "")
    payload = {
        "engine": render.get("engine"),
        "checkpoint": render.get("checkpoint"),
        "preset": render.get("preset"),
        "lora": _canonical_lora(render.get("lora"))
        if render.get("lora_specified") or render.get("lora")
        else [],
        "sampling": render.get("sampling") if isinstance(render.get("sampling"), dict) else {},
        "prompt_sha256": hashlib.sha256(prompt.encode("utf8")).hexdigest() if prompt else "",
        "frames": render.get("frames"),
        "fps": render.get("fps"),
        "refs": render.get("refs") if isinstance(render.get("refs"), list) else [],
        "audio_mode": render.get("audio_mode"),
        "audio_path": render.get("audio_path"),
    }
    return _canonical_json(payload)


def _observed_config(sidecar: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(sidecar, dict):
        return {}
    return {
        "preset": _first_nonempty(sidecar.get("preset"), sidecar.get("observed_preset")),
        "checkpoint": _first_nonempty(
            sidecar.get("checkpoint"), sidecar.get("observed_checkpoint")
        ),
        "lora": _canonical_lora(
            sidecar.get("observed_lora")
            if sidecar.get("observed_lora") is not None
            else sidecar.get("lora")
        ),
    }


def _same_render_config(
    current_render: dict[str, Any],
    current_sidecar: dict[str, Any] | None,
    sibling_render: dict[str, Any],
    sibling_sidecar: dict[str, Any] | None,
) -> bool:
    if _render_request_signature(current_render) != _render_request_signature(sibling_render):
        return False
    current_observed = _observed_config(current_sidecar)
    sibling_observed = _observed_config(sibling_sidecar)
    for key in ("preset", "checkpoint", "lora"):
        left = current_observed.get(key)
        right = sibling_observed.get(key)
        if left is not None and right is not None and _canonical_json(left) != _canonical_json(right):
            return False
    return True


def _request_from_render(render: dict[str, Any], sidecar: dict[str, Any] | None) -> dict[str, Any]:
    request: dict[str, Any] = {
        "engine": render.get("engine"),
        "prompt": render.get("prompt"),
        "seed": render.get("seed"),
        "frames": render.get("frames"),
        "fps": render.get("fps"),
        "checkpoint": render.get("checkpoint"),
        "preset": render.get("preset"),
        "sampling": render.get("sampling") if isinstance(render.get("sampling"), dict) else {},
        "refs": render.get("refs") if isinstance(render.get("refs"), list) else [],
        "audio": render.get("audio_mode"),
        "audio_mode": render.get("audio_mode"),
        "audio_path": render.get("audio_path"),
        "provider": render.get("provider"),
        "model": render.get("model"),
    }
    if render.get("lora_specified") or render.get("lora"):
        request["lora"] = render.get("lora")
    if sidecar:
        sampling = sidecar.get("sampling")
        if isinstance(sampling, dict) and sampling:
            request["sampling"] = {**request["sampling"], **sampling}
        for key in ("prompt", "refs", "audio_mode", "audio_present", "checkpoint", "preset"):
            if sidecar.get(key) is not None and request.get(key) in (None, "", [], {}):
                request[key] = sidecar.get(key)
    return request


def _preset_for_job(runtime, render: dict[str, Any], sidecar: dict[str, Any] | None) -> Any:
    if sidecar:
        sources = sidecar.get("attribution_source") or {}
        preset_name = sidecar.get("preset") or sidecar.get("observed_preset")
        if (
            isinstance(sources, dict)
            and sources.get("preset") in ("serve_preset", "serve_profile")
            and preset_name
        ):
            active = getattr(runtime, "tela_serve_preset", None)
            try:
                if active and Path(str(active)).is_file():
                    return str(active)
            except OSError:
                pass
        if preset_name:
            return preset_name
    return render.get("preset")


@router.get("/jobs/{job_id}/diagnosis")
def job_diagnosis(
    job_id: str,
    request: Request,
    user: Reader,
    repeat_threshold: int = Query(default=DEFAULT_STOP_AFTER_FAILURES, ge=2, le=10),
) -> dict[str, Any]:
    """Config-level diagnosis for a stored job (sidecar + sibling attempts)."""

    runtime = request.app.state.generation
    detail = runtime.service.get_job(user, job_id)
    render = detail.get("render") if isinstance(detail.get("render"), dict) else None
    sidecar_path = render.get("sidecar_path") if render else None
    sidecar = _read_json_file(str(sidecar_path)) if sidecar_path else None

    current_report = _qa_report_for_render(render, sidecar) if render else None
    attempts: list[Any] = []
    siblings: list[dict[str, Any]] = []
    if render and render.get("shot_id"):
        database = request.app.state.db
        current_series = render.get("series_id") or detail.get("series_id")
        try:
            with database.connect() as db:
                if current_series is not None:
                    rows = db.execute(
                        "SELECT * FROM gen_render WHERE shot_id=? AND deleted_at IS NULL "
                        "AND series_id=? ORDER BY rowid DESC LIMIT 8",
                        (render["shot_id"], current_series),
                    ).fetchall()
                else:
                    rows = db.execute(
                        "SELECT * FROM gen_render WHERE shot_id=? AND deleted_at IS NULL "
                        "AND series_id IS NULL ORDER BY rowid DESC LIMIT 8",
                        (render["shot_id"],),
                    ).fetchall()
        except Exception:
            rows = []
        siblings = [
            item
            for item in (render_dict(row) for row in reversed(rows))
            if isinstance(item, dict)
        ]
    # Keep only the consecutive same-configuration suffix ending at the current
    # render: changing preset/sampling/lora/prompt starts a fresh failure count.
    if siblings and render:
        sibling_ids = [sibling.get("id") for sibling in siblings]
        try:
            current_index = sibling_ids.index(render.get("id"))
        except ValueError:
            current_index = len(siblings) - 1
        matching: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        # Walk backwards from the current render (newer siblings after it do not
        # affect this job's failure count) while the configuration is identical.
        for sibling in reversed(siblings[: current_index + 1]):
            is_current = sibling.get("id") == render.get("id")
            sibling_sidecar = sidecar if is_current else _read_json_file(sibling.get("sidecar_path"))
            if not _same_render_config(render, sidecar, sibling, sibling_sidecar):
                break
            matching.append((sibling, sibling_sidecar))
        matching.reverse()
        for sibling, sibling_sidecar in matching:
            is_current = sibling.get("id") == render.get("id")
            qa_report = (
                current_report
                if is_current and current_report is not None
                else _qa_report_for_render(sibling, sibling_sidecar)
            )
            if qa_report is not None:
                attempts.append(qa_report)
            elif str(sibling.get("status") or "").lower() in ("failed", "cancelled"):
                attempts.append(
                    {
                        "ok": False,
                        "error": sibling.get("error") or str(sibling.get("status")),
                    }
                )
    elif current_report is not None:
        attempts.append(current_report)
    elif render and str(render.get("status") or "").lower() in ("failed", "cancelled"):
        attempts.append({"ok": False, "error": render.get("error") or str(render.get("status"))})
    if current_report is None and attempts:
        candidate = attempts[-1]
        if isinstance(candidate, dict) and ("checks" in candidate or "nonpass" in candidate):
            current_report = candidate

    diagnosis = diagnose_config(
        qa_report=current_report,
        sidecar=sidecar,
        preset=_preset_for_job(runtime, render or {}, sidecar),
        request=_request_from_render(render or {}, sidecar),
        prompt=(sidecar or {}).get("prompt") or (render or {}).get("prompt"),
        attempts=attempts or None,
        repeat_threshold=repeat_threshold,
    )
    diagnosis.update(
        {
            "job_id": job_id,
            "job_status": detail.get("status"),
            "render_id": (render or {}).get("id") or detail.get("render_id"),
            "sidecar_path": sidecar_path,
            "sidecar_found": sidecar is not None,
            "qa_report_found": current_report is not None,
            "reported_attempts": len(attempts),
        }
    )
    return diagnosis


__all__ = ["QADiagnoseRequest", "diagnose_qa", "job_diagnosis", "router"]
