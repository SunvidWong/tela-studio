"""Read-only MCP resources exposed by the ``tela-studio`` server.

URI scheme: ``tela://``. Every resource maps to a read-only REST endpoint via
the existing tool handlers (``list_*`` / ``get_*`` / ``studio_status``), so:

- permissions, series scoping, rate limits and audit identity are enforced by
  the backend exactly as for a REST ``GET`` (the resource layer never writes);
- responses pass through the same strict sanitizer as tools (credentials and
  ``Bearer ...`` strings are never returned);
- the per-request ``Authorization`` header of Streamable HTTP requests is
  forwarded to the backend like for tools.

Static resources are listed by ``resources/list``; parameterised resources are
listed by ``resources/templates/list`` (MCP URI templates).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from . import tools
from .client import StudioApiClient

URI_PREFIX = "tela://"
MIME_TYPE = "application/json"


@dataclass(frozen=True)
class StaticResource:
    """A concrete, parameterless ``tela://`` resource."""

    uri: str
    name: str
    title: str
    description: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def descriptor(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "mimeType": MIME_TYPE,
        }


@dataclass(frozen=True)
class ResourceTemplate:
    """A parameterised URI template (``tela://episodes/{episode_id}``)."""

    uri_template: str
    name: str
    title: str
    description: str
    tool: str
    # (uri_template_variable, tool_argument_name) pairs.
    argument_map: tuple[tuple[str, str], ...]

    def descriptor(self) -> dict[str, Any]:
        return {
            "uriTemplate": self.uri_template,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "mimeType": MIME_TYPE,
        }


STATIC_RESOURCES: tuple[StaticResource, ...] = (
    StaticResource(
        uri="tela://status",
        name="studio_status",
        title="Studio status snapshot",
        description=(
            "Read-only snapshot of /health, /system/host, /providers(+models), /jobs and "
            "/usage. Same payload as the studio_status tool."
        ),
        tool="studio_status",
    ),
    StaticResource(
        uri="tela://series",
        name="series_list",
        title="Series list",
        description="All series (GET /series). Requires the read scope.",
        tool="list_series",
    ),
    StaticResource(
        uri="tela://jobs",
        name="jobs_list",
        title="Job queue",
        description="All asynchronous jobs (GET /jobs). Requires the read scope.",
        tool="list_jobs",
    ),
    StaticResource(
        uri="tela://reviews/queue",
        name="review_queue",
        title="Review queue",
        description=(
            "Review queue (GET /reviews/queue). Backend default filters apply; use the "
            "list_reviews tool for explicit subject_type/gate/status filters."
        ),
        tool="list_reviews",
    ),
    StaticResource(
        uri="tela://voices",
        name="voices_list",
        title="Voice profiles",
        description=(
            "Voice profiles with consent validity (GET /voices). Consent hashes are "
            "metadata only; no audio content is returned."
        ),
        tool="list_voices",
    ),
    StaticResource(
        uri="tela://approvals",
        name="approvals_list",
        title="Approval requests",
        description="Approval requests (GET /approvals). Requires read/admin scope.",
        tool="list_approvals",
    ),
    StaticResource(
        uri="tela://model-routes",
        name="model_routes",
        title="Model routes",
        description="Per-task model routes and budgets (GET /model-routes).",
        tool="get_model_routes",
    ),
    StaticResource(
        uri="tela://usage",
        name="usage_ledger",
        title="Provider usage ledger",
        description="Aggregated provider_call ledger (GET /usage).",
        tool="get_usage",
    ),
    StaticResource(
        uri="tela://providers",
        name="providers_list",
        title="Providers",
        description="Registered providers (GET /providers) without credentials.",
        tool="list_providers",
    ),
    StaticResource(
        uri="tela://audio/tracks",
        name="audio_tracks",
        title="Audio tracks",
        description="Audio assets/tracks (GET /audio/tracks).",
        tool="list_audio_tracks",
    ),
    StaticResource(
        uri="tela://training/datasets",
        name="training_datasets",
        title="Training datasets",
        description="Training datasets (GET /training/datasets).",
        tool="list_datasets",
    ),
    StaticResource(
        uri="tela://training/jobs",
        name="training_jobs",
        title="Training jobs",
        description="Training jobs (GET /training/jobs).",
        tool="list_training_jobs",
    ),
    StaticResource(
        uri="tela://training/skills",
        name="training_skills",
        title="Training skills",
        description="LoRA/baked skill versions (GET /training/skills).",
        tool="list_skills",
    ),
    StaticResource(
        uri="tela://system/status",
        name="system_status",
        title="System/ops snapshot",
        description=(
            "Aggregate read-only snapshot (GET /system/status): service status, disk, GPU "
            "metrics with per-process memory, C: scan history/alerts, backups and jobs with "
            "recent renders/failures. May append one throttled GPU history sample."
        ),
        tool="get_system_status",
    ),
    StaticResource(
        uri="tela://system/disk",
        name="system_disk",
        title="Disk usage",
        description="Disk usage and low-space flag (GET /system/disk).",
        tool="get_system_disk",
    ),
    StaticResource(
        uri="tela://system/gpu",
        name="system_gpu",
        title="Live GPU metrics",
        description=(
            "Live nvidia-smi GPU utilization/memory/temperature plus per-process compute "
            "app memory (GET /system/gpu). May append one throttled history sample (>=10s)."
        ),
        tool="get_system_gpu",
    ),
    StaticResource(
        uri="tela://system/gpu/history",
        name="system_gpu_history",
        title="GPU metrics history",
        description="Stored GPU metrics time series with per-GPU/per-process summary (GET /system/gpu/history).",
        tool="get_gpu_history",
    ),
    StaticResource(
        uri="tela://system/c-scan",
        name="system_c_scan",
        title="C: scan baseline summary",
        description="Read-only C: zero-write scan baseline/allowlist summary (GET /system/c-scan).",
        tool="get_c_scan_status",
    ),
    StaticResource(
        uri="tela://system/c-scan/history",
        name="system_c_scan_history",
        title="C: scan history and alerts",
        description=(
            "Stored C: scan history entries with findings diff and alerts "
            "(GET /system/c-scan/history); finding paths omitted by default."
        ),
        tool="list_c_scan_history",
    ),
    StaticResource(
        uri="tela://system/backups",
        name="system_backups",
        title="Backup receipts",
        description="Backup receipt summary under <data_root>/logs (GET /system/backups).",
        tool="get_system_backups",
    ),
    StaticResource(
        uri="tela://openapi/summary",
        name="openapi_summary",
        title="OpenAPI summary",
        description="Path/operation counts, groups, tags and schema digest of the backend OpenAPI document (GET /system/openapi-summary).",
        tool="get_openapi_summary",
    ),
)

RESOURCE_TEMPLATES: tuple[ResourceTemplate, ...] = (
    ResourceTemplate(
        uri_template="tela://series/{series_id}/episodes",
        name="series_episodes",
        title="Episodes of a series",
        description="Episode summaries for one series (GET /series/{series_id}/episodes).",
        tool="list_episodes",
        argument_map=(("series_id", "series_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://episodes/{episode_id}",
        name="episode",
        title="Episode detail",
        description="Episode detail with shots (GET /episodes/{episode_id}).",
        tool="get_episode",
        argument_map=(("episode_id", "episode_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://episodes/{episode_id}/script",
        name="episode_script",
        title="Episode script",
        description="Current script version of an episode (GET /episodes/{episode_id}/script).",
        tool="get_script",
        argument_map=(("episode_id", "episode_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://episodes/{episode_id}/audit-report",
        name="episode_audit_report",
        title="Episode audit report",
        description="Aggregated review/audit report (GET /episodes/{episode_id}/audit-report).",
        tool="get_audit_report",
        argument_map=(("episode_id", "episode_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://episodes/{episode_id}/artifacts",
        name="episode_artifacts",
        title="Episode artifacts",
        description="Artifact metadata list (GET /episodes/{episode_id}/artifacts).",
        tool="list_artifacts",
        argument_map=(("episode_id", "episode_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://episodes/{episode_id}/audio-delivery-gate",
        name="episode_audio_delivery_gate",
        title="Episode audio delivery gate",
        description=(
            "Informative audio delivery gate report (GET /audio/delivery-gate?episode_id=...)."
        ),
        tool="get_audio_delivery_gate",
        argument_map=(("episode_id", "episode_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://reviews/{review_id}",
        name="review",
        title="Review detail",
        description="One review record (GET /reviews/{review_id}).",
        tool="get_review",
        argument_map=(("review_id", "review_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://jobs/{job_id}",
        name="job",
        title="Job detail",
        description="One job record with events (GET /jobs/{job_id}).",
        tool="get_job",
        argument_map=(("job_id", "job_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://providers/{provider_id}/models",
        name="provider_models",
        title="Provider models",
        description="Models reported by one provider (GET /providers/{provider_id}/models).",
        tool="list_provider_models",
        argument_map=(("provider_id", "provider_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://training/datasets/{dataset_id}",
        name="training_dataset",
        title="Training dataset detail",
        description="One training dataset with items (GET /training/datasets/{dataset_id}).",
        tool="get_dataset",
        argument_map=(("dataset_id", "dataset_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://training/jobs/{job_id}",
        name="training_job",
        title="Training job detail",
        description="One training job (GET /training/jobs/{job_id}).",
        tool="get_training_job",
        argument_map=(("job_id", "job_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://training/skills/{skill_id}",
        name="training_skill",
        title="Training skill detail",
        description="One skill version (GET /training/skills/{skill_id}).",
        tool="get_skill",
        argument_map=(("skill_id", "skill_id"),),
    ),
    ResourceTemplate(
        uri_template="tela://approvals/{approval_id}",
        name="approval",
        title="Approval request detail",
        description="One approval request (GET /approvals/{approval_id}).",
        tool="get_approval",
        argument_map=(("approval_id", "approval_id"),),
    ),
)

_STATIC_BY_URI: dict[str, StaticResource] = {item.uri: item for item in STATIC_RESOURCES}
_TEMPLATE_REGEXES: tuple[tuple[ResourceTemplate, re.Pattern[str]], ...] = tuple(
    (
        template,
        re.compile(
            "^"
            + "".join(
                f"(?P<{match.group(1)}>[^/]+)"
                if (match := re.fullmatch(r"\{([a-z_]+)\}", piece))
                else re.escape(piece)
                for piece in re.split(r"(\{[a-z_]+\})", template.uri_template)
            )
            + "$"
        ),
    )
    for template in RESOURCE_TEMPLATES
)


class UnknownResourceError(Exception):
    """Raised when a URI does not match any exposed ``tela://`` resource."""

    def __init__(self, uri: str) -> None:
        self.uri = uri
        super().__init__(f"unknown resource: {uri}")


class ResourceAccessError(Exception):
    """Raised when the backend rejects or fails a resource read.

    Carries the sanitized unified envelope so callers can surface a protocol
    error (or JSON-RPC error in the SDK-free fallback) without leaking secrets.
    """

    def __init__(self, uri: str, result: dict[str, Any]) -> None:
        self.uri = uri
        self.result = result
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        self.code = str(error.get("code") or "resource_error")
        self.message = str(error.get("message") or self.code)
        self.http_status = result.get("http_status")
        self.details = error.get("details") if isinstance(error.get("details"), dict) else {}
        super().__init__(f"{self.code}: {self.message}")


def is_tela_resource_uri(uri: str) -> bool:
    return isinstance(uri, str) and uri.startswith(URI_PREFIX)


def list_resources() -> list[dict[str, Any]]:
    """Descriptors for ``resources/list`` (``mimeType`` camelCase)."""
    return [item.descriptor() for item in STATIC_RESOURCES]


def list_resource_templates() -> list[dict[str, Any]]:
    """Descriptors for ``resources/templates/list``."""
    return [item.descriptor() for item in RESOURCE_TEMPLATES]


def _safe_param(value: str) -> str | None:
    decoded = unquote(value).strip()
    if not decoded or decoded in {".", ".."}:
        return None
    if any(token in decoded for token in ("/", "\\", "\x00")):
        return None
    if len(decoded) > 200:
        return None
    return decoded


def resolve_resource_uri(uri: str) -> tuple[str, dict[str, Any]]:
    """Return ``(tool_name, arguments)`` for a URI or raise :class:`UnknownResourceError`."""
    if not isinstance(uri, str) or not is_tela_resource_uri(uri):
        raise UnknownResourceError(str(uri))
    static = _STATIC_BY_URI.get(uri)
    if static is not None:
        return static.tool, dict(static.arguments)
    for template, regex in _TEMPLATE_REGEXES:
        match = regex.match(uri)
        if match is None:
            continue
        args: dict[str, Any] = {}
        for uri_var, arg_name in template.argument_map:
            raw = match.group(uri_var)
            safe = _safe_param(raw)
            if safe is None:
                raise UnknownResourceError(uri)
            args[arg_name] = safe
        return template.tool, args
    raise UnknownResourceError(uri)


async def read_resource_envelope(
    client: StudioApiClient, uri: str
) -> dict[str, Any]:
    """Read one resource and return a sanitized JSON envelope (never raises for backend errors)."""
    tool_name, arguments = resolve_resource_uri(uri)
    result = await tools.call_tool_by_name(client, tool_name, arguments)
    payload: dict[str, Any] = {
        "uri": uri,
        "mime_type": MIME_TYPE,
        "tool": tool_name,
        "ok": bool(result.get("ok")),
        "status": result.get("status"),
        "data": result.get("data"),
        "error": result.get("error"),
    }
    if result.get("http_status") is not None:
        payload["http_status"] = result["http_status"]
    return payload


async def read_resource_text(client: StudioApiClient, uri: str) -> str:
    """Read one resource as JSON text; raise on unknown URI or backend failure."""
    envelope = await read_resource_envelope(client, uri)
    if not envelope["ok"]:
        raise ResourceAccessError(uri, envelope)
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
