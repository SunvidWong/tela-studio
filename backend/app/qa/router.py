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
import os
import time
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


def _qa_report_for_render(
    render: dict[str, Any] | None,
    sidecar: dict[str, Any] | None,
    qa_index: dict[str, tuple[float, str]] | None = None,
) -> Any:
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
    if qa_index:
        for lookup_key in sorted(_render_qa_lookup_keys(render, sidecar)):
            found = qa_index.get(lookup_key)
            if found is None:
                continue
            report = _read_json_file(found[1])
            if report is not None and ("checks" in report or "layers" in report):
                return report
    return None


# QA reports produced by external runners (for example the daily-english
# runner) live under ``<data_root>/projects/tela-output/qa`` instead of next
# to the render.  Index them lazily by the render path/ID recorded inside the
# report so ``GET /jobs/{id}/diagnosis`` can still recover sibling attempts.
_QA_REPORT_INDEX_CACHE: dict[str, dict[str, Any]] = {}
_QA_REPORT_INDEX_TTL_SECONDS = 15.0
_QA_REPORT_SCAN_LIMIT = 4000


def _normalized_lookup_path(value: str) -> str:
    return value.strip().replace("\\", "/").lower()


def _path_lookup_keys(raw: Any) -> set[str]:
    keys: set[str] = set()
    if not isinstance(raw, str) or not raw.strip():
        return keys
    normalized = _normalized_lookup_path(raw)
    keys.add("path:" + normalized)
    name = normalized.rsplit("/", 1)[-1]
    if "." in name:
        name = name.rsplit(".", 1)[0]
    if name:
        keys.add("name:" + name)
    return keys


def _render_qa_lookup_keys(
    render: dict[str, Any], sidecar: dict[str, Any] | None
) -> set[str]:
    keys: set[str] = set()
    render_id = render.get("id")
    if isinstance(render_id, str) and render_id.strip():
        keys.add("id:" + render_id.strip().lower())
    for raw in (
        render.get("output_path"),
        (sidecar or {}).get("output"),
    ):
        keys |= _path_lookup_keys(raw)
    if not any(key.startswith(("path:", "name:")) for key in keys) and isinstance(
        render_id, str
    ):
        keys.add("name:" + render_id.strip().lower())
    return keys


def _qa_report_lookup_keys(report: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    render_id = report.get("render_id")
    if isinstance(render_id, str) and render_id.strip():
        keys.add("id:" + render_id.strip().lower())
    video = report.get("video")
    paths: list[Any] = [report.get("video_path")]
    if isinstance(video, dict):
        paths.append(video.get("path"))
        media = video.get("media")
        if isinstance(media, dict):
            paths.append(media.get("path"))
    elif isinstance(video, str):
        paths.append(video)
    for raw in paths:
        keys |= _path_lookup_keys(raw)
    return keys


def _qa_report_roots(runtime: Any) -> list[Path]:
    roots: list[Path] = []
    env_value = os.getenv("TELA_QA_REPORT_DIRS") or ""
    for part in env_value.split(os.pathsep):
        text = part.strip()
        if text:
            roots.append(Path(text).expanduser())
    data_root = getattr(getattr(runtime, "settings", None), "data_root", None)
    output_dir = getattr(runtime, "output_dir", None)
    candidates: list[Path] = []
    if data_root is not None and str(data_root):
        candidates.append(Path(data_root) / "projects" / "tela-output" / "qa")
    if output_dir is not None and str(output_dir):
        output = Path(output_dir)
        candidates.append(output / "qa")
        candidates.append(output.parent / "projects" / "tela-output" / "qa")
    for candidate in candidates:
        try:
            if candidate.is_dir():
                roots.append(candidate)
        except OSError:
            continue
    deduped: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            key = str(root.resolve()).lower()
        except OSError:
            key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(root)
    return deduped


def _scan_qa_reports(
    root: Path, previous: dict[str, dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], dict[str, tuple[float, str]]]:
    files: dict[str, dict[str, Any]] = {}
    entries: dict[str, tuple[float, str]] = {}
    scanned = 0
    try:
        walker = os.walk(root)
    except OSError:
        return files, entries
    for dirpath, _dirnames, filenames in walker:
        if "qa_report.json" not in filenames:
            continue
        scanned += 1
        if scanned > _QA_REPORT_SCAN_LIMIT:
            break
        path = Path(dirpath) / "qa_report.json"
        try:
            stat = path.stat()
        except OSError:
            continue
        fingerprint = [stat.st_mtime, stat.st_size]
        cached = previous.get(str(path))
        if cached is not None and cached.get("fingerprint") == fingerprint:
            lookup_keys = list(cached.get("keys") or [])
            mtime = float(cached.get("mtime", stat.st_mtime))
        else:
            try:
                report = json.loads(path.read_text(encoding="utf8"))
            except (OSError, ValueError):
                continue
            if not isinstance(report, dict) or not (
                "checks" in report or "layers" in report
            ):
                continue
            lookup_keys = sorted(_qa_report_lookup_keys(report))
            mtime = stat.st_mtime
        files[str(path)] = {
            "fingerprint": fingerprint,
            "keys": lookup_keys,
            "mtime": mtime,
        }
        for lookup_key in lookup_keys:
            current = entries.get(lookup_key)
            if current is None or mtime > current[0]:
                entries[lookup_key] = (mtime, str(path))
    return files, entries


def _qa_report_index(runtime: Any) -> dict[str, tuple[float, str]]:
    index: dict[str, tuple[float, str]] = {}
    now = time.monotonic()
    for root in _qa_report_roots(runtime):
        cache_key = str(root)
        cached = _QA_REPORT_INDEX_CACHE.get(cache_key)
        if (
            cached is None
            or now - float(cached.get("scanned_at", 0.0)) > _QA_REPORT_INDEX_TTL_SECONDS
        ):
            files, entries = _scan_qa_reports(
                root, cached.get("files", {}) if cached else {}
            )
            cached = {"scanned_at": now, "files": files, "entries": entries}
            _QA_REPORT_INDEX_CACHE[cache_key] = cached
        for lookup_key, found in cached.get("entries", {}).items():
            current = index.get(lookup_key)
            if current is None or found[0] > current[0]:
                index[lookup_key] = found
    return index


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


def _normalized_prompt_text(value: Any) -> str:
    text = str(value or "")
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _first_frame_identity(render: dict[str, Any]) -> str:
    sampling = render.get("sampling")
    if not isinstance(sampling, dict):
        return ""
    first_frame = sampling.get("first_frame")
    if isinstance(first_frame, dict):
        sha = first_frame.get("sha256")
        if isinstance(sha, str) and sha.strip():
            return sha.strip().lower()
        return _canonical_json(first_frame)
    if isinstance(first_frame, str) and first_frame.strip():
        return "sha256:" + hashlib.sha256(
            first_frame.strip().encode("utf8")
        ).hexdigest()
    return ""


def _segment_identity(render: dict[str, Any]) -> str | None:
    """Content identity of one shot/segment, ignoring generation config.

    Free renders (``shot_id/series_id`` NULL) have no shot row to group by, so
    repeated attempts at the same segment are matched on what was asked for:
    the prompt text plus the first-frame/ref image identities.  Different
    prompts or different first frames/refs never share an identity.
    """

    prompt = _normalized_prompt_text(render.get("prompt"))
    first_frame = _first_frame_identity(render)
    refs = render.get("refs")
    refs_blob = _canonical_json(refs) if isinstance(refs, list) and refs else ""
    if not prompt and not first_frame and not refs_blob:
        return None
    return _canonical_json(
        {
            "type": render.get("type") or "video",
            "prompt_sha256": hashlib.sha256(prompt.encode("utf8")).hexdigest()
            if prompt
            else "",
            "first_frame": first_frame,
            "refs_sha256": hashlib.sha256(refs_blob.encode("utf8")).hexdigest()
            if refs_blob
            else "",
        }
    )


def _free_render_siblings(
    database, render: dict[str, Any]
) -> list[dict[str, Any]]:
    """Recent renders for the same free-render segment (NULL shot/series)."""

    render_id = render.get("id")
    if not isinstance(render_id, str) or not render_id:
        return []
    current_identity = _segment_identity(render)
    if current_identity is None:
        return []
    render_type = render.get("type") or "video"
    current_series = render.get("series_id")
    if current_series is not None:
        sql = (
            "SELECT * FROM gen_render WHERE shot_id IS NULL AND deleted_at IS NULL "
            "AND type=? AND series_id=? AND rowid <= COALESCE("
            "(SELECT rowid FROM gen_render WHERE id=?), 9223372036854775807) "
            "ORDER BY rowid DESC LIMIT 200"
        )
        params: tuple[Any, ...] = (render_type, current_series, render_id)
    else:
        sql = (
            "SELECT * FROM gen_render WHERE shot_id IS NULL AND deleted_at IS NULL "
            "AND type=? AND series_id IS NULL AND rowid <= COALESCE("
            "(SELECT rowid FROM gen_render WHERE id=?), 9223372036854775807) "
            "ORDER BY rowid DESC LIMIT 200"
        )
        params = (render_type, render_id)
    try:
        with database.connect() as db:
            rows = db.execute(sql, params).fetchall()
    except Exception:
        rows = []
    matches: list[dict[str, Any]] = []
    for row in rows:
        item = render_dict(row)
        if not isinstance(item, dict) or item.get("shot_id") is not None:
            continue
        if _segment_identity(item) != current_identity:
            continue
        matches.append(item)
        if len(matches) >= 8:
            break
    matches.reverse()
    return matches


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


_JOB_PRESET_ATTRIBUTION_SOURCES = frozenset(
    {"engine", "serve_preset", "serve_profile", "request"}
)


def _preset_label(value: Any) -> str | None:
    """Display name for a preset path/name/mapping (never preset text)."""

    if isinstance(value, dict):
        name = value.get("name")
        return str(name) if isinstance(name, str) and name.strip() else None
    if isinstance(value, str):
        text = value.strip()
        if not text or "=" in text or "\n" in text:
            return None
        return Path(text.replace("\\", "/")).name or text
    return None


def _resolve_recorded_preset(value: Any, data_root: Any) -> Any:
    """Resolve a recorded preset path/name to a readable preset file.

    Only the recorded value (or a same-named file under the data root) is
    considered; a different preset configured in the current process must
    never substitute for it.
    """

    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return None
    if "=" in text or "\n" in text:
        return text
    try:
        if Path(text).expanduser().is_file():
            return str(Path(text).expanduser())
    except OSError:
        pass
    if data_root is not None and "/" not in text and "\\" not in text:
        root = Path(str(data_root))
        for candidate in (
            root / "config" / "tela-presets" / text,
            root / "tools" / "tela" / "presets" / text,
            root / text,
        ):
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    return text


def _job_preset_record(
    render: dict[str, Any],
    sidecar: dict[str, Any] | None,
    detail: dict[str, Any] | None = None,
) -> tuple[Any, str] | None:
    """Preset recorded by the job itself, with its provenance label."""

    sidecar_map = sidecar if isinstance(sidecar, dict) else {}
    sources = sidecar_map.get("attribution_source")
    attr_source = sources.get("preset") if isinstance(sources, dict) else None
    if (
        isinstance(attr_source, str)
        and attr_source.strip().lower() in _JOB_PRESET_ATTRIBUTION_SOURCES
    ):
        attr_source = attr_source.strip().lower()
        recorded = sidecar_map.get("preset")
        if recorded is None:
            recorded = sidecar_map.get("observed_preset")
        if recorded is None:
            recorded = sidecar_map.get("requested_preset")
        # Explicit attribution is authoritative even when no preset name was
        # recorded (e.g. a checkpoint-only serve_profile).
        return recorded, f"sidecar:{attr_source}"
    for key in ("preset", "observed_preset", "requested_preset"):
        recorded = sidecar_map.get(key)
        if isinstance(recorded, dict) and recorded:
            return recorded, f"sidecar:{key}"
        if isinstance(recorded, str) and recorded.strip():
            return recorded, f"sidecar:{key}"
    for key in ("observed_preset", "requested_preset", "preset"):
        recorded = render.get(key)
        if isinstance(recorded, dict) and recorded:
            return recorded, f"render:{key}"
        if isinstance(recorded, str) and recorded.strip():
            return recorded, f"render:{key}"
    result = detail.get("result") if isinstance(detail, dict) else None
    attribution = result.get("attribution") if isinstance(result, dict) else None
    if isinstance(attribution, dict):
        recorded = attribution.get("preset")
        if isinstance(recorded, str) and recorded.strip():
            source = attribution.get("source")
            attr = source.get("preset") if isinstance(source, dict) else None
            return recorded, f"job_result:{attr or 'attribution'}"
    return None


def _preset_for_job(
    runtime,
    render: dict[str, Any],
    sidecar: dict[str, Any] | None,
    detail: dict[str, Any] | None = None,
) -> tuple[Any, str]:
    """Resolve the preset to diagnose a stored job with its provenance.

    The job's own sidecar / render row / job result is authoritative so a
    historical render is never diagnosed with a preset that the current
    process happens to serve.  ``runtime.tela_serve_preset`` (active serve
    profile or ``TELA_SERVE_PRESET``/config/env) is used only when the job
    recorded nothing at all.
    """

    settings = getattr(runtime, "settings", None)
    data_root = getattr(settings, "data_root", None)
    record = _job_preset_record(render, sidecar, detail)
    if record is not None:
        recorded, source = record
        if recorded is None:
            return None, source
        resolved = _resolve_recorded_preset(recorded, data_root)
        if (
            isinstance(recorded, str)
            and isinstance(resolved, str)
            and resolved.strip() == recorded.strip()
            and "=" not in recorded
            and "\n" not in recorded
        ):
            # The recorded preset file is not present under the data root.
            # Reuse the active path only when it is the same preset name.
            active = getattr(runtime, "tela_serve_preset", None)
            if (
                isinstance(active, str)
                and active.strip()
                and _preset_label(active) == _preset_label(recorded)
            ):
                try:
                    if Path(active).is_file():
                        resolved = active
                except OSError:
                    pass
        return resolved, source
    active = getattr(runtime, "tela_serve_preset", None)
    if isinstance(active, str) and active.strip():
        manager = getattr(runtime, "tela_serve", None)
        profile = (
            getattr(manager, "active_profile", None) if manager is not None else None
        )
        if profile is not None and getattr(profile, "preset", None):
            source = "runtime_serve_profile"
        else:
            source = "runtime_env"
        return _resolve_recorded_preset(active, data_root), source
    return None, "default"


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

    qa_index: dict[str, tuple[float, str]] | None = None

    def qa_report_for(
        item: dict[str, Any] | None, item_sidecar: dict[str, Any] | None
    ) -> Any:
        nonlocal qa_index
        found = _qa_report_for_render(item, item_sidecar)
        if found is not None:
            return found
        if qa_index is None:
            qa_index = _qa_report_index(runtime)
        return _qa_report_for_render(item, item_sidecar, qa_index)

    current_report = qa_report_for(render, sidecar) if render else None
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
    elif render:
        # Free renders (daily-english runner etc.) have NULL shot_id/series_id:
        # group repeated attempts by segment identity (prompt + first frame +
        # refs) instead of a shot row.
        siblings = _free_render_siblings(request.app.state.db, render)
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
                else qa_report_for(sibling, sibling_sidecar)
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

    preset_value, preset_source = _preset_for_job(
        runtime, render or {}, sidecar, detail
    )
    diagnosis = diagnose_config(
        qa_report=current_report,
        sidecar=sidecar,
        preset=preset_value,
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
            "preset": _preset_label(preset_value),
            "preset_source": preset_source,
        }
    )
    return diagnosis


__all__ = ["QADiagnoseRequest", "diagnose_qa", "job_diagnosis", "router"]
