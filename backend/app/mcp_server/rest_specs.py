"""Declarative REST tool table for the expanded ``tela-studio`` MCP server.

One compact specification per tool drives everything:

- the strict JSON input schema (``additionalProperties: false``),
- the mapping from MCP arguments to REST path/query/body/header values,
- the tool description advertised to MCP clients.

Every path/method pair below was verified against the routers mounted by
``backend/app/main.py`` on ``SunvidWong/w2-integration`` (pipeline, generation,
reviews, delivery, audio_api, training, admin_api). Tools whose REST endpoint
does not exist (for example ``POST /api-keys`` admin routes) are intentionally
not defined here.

Writes (``idempotency == "required"``) always take a required
``idempotency_key`` argument that is sent as the ``Idempotency-Key`` HTTP
header, never in the body. Read-only actions expressed as POST
(``script:validate``, engine probe/free, provider test, cut impact) do not take
an idempotency key.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_MISSING: Any = object()
_PATH_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

JOB_STATUSES = ("queued", "running", "succeeded", "failed", "parked", "cancelled")
RENDER_TYPES = ("first_frame", "video")
AUDIO_MODES = ("generate", "none", "path")
REVIEW_SUBJECT_TYPES = ("prompt", "render", "cut")
REVIEW_GATES = ("Q0", "Q1", "Q1a", "Q2", "Q3")
REVIEW_VERDICTS = ("pass", "fail", "unsure", "pass-flagged")
REVIEW_STATUSES = ("pending", "decided", "shadow", "superseded")
TRACK_TYPES = ("native", "dialogue", "music", "sfx")
IMPACT_CHANGE_TYPES = ("first_frame", "render", "track")
ORIENTATIONS = ("landscape", "portrait")
RESOLVE_FORMATS = ("fcpxml", "edl")
AUDIO_POLICIES = ("native", "native_music_off", "external_dub")
MUSIC_TRACK_TYPES = ("music", "sfx")
TRAINING_JOB_STATUSES = (
    "queued",
    "running",
    "checkpointing",
    "succeeded",
    "failed",
    "cancelled",
)
SKILL_STATUSES = ("draft", "evaluated", "promoted", "retired")
SKILL_KINDS = ("lora", "baked_checkpoint")
DATASET_KINDS = ("style", "character", "concept", "first_frame", "video")
ITEM_SOURCE_TYPES = ("render", "ff", "character", "asset")
SPLITS = ("train", "val")
QUANT_MODES = ("int4", "int8", "w4a4", "w4a8")
SCRIPT_SOURCES = ("manual", "generated", "imported")
TASK_TYPES = ("video", "first_frame")

_KIND_TO_JSON = {
    "string": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "object": "object",
    "array": "array",
}


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: str
    location: str  # "path" | "query" | "body" | "header"
    description: str
    required: bool = False
    nullable: bool = False
    enum: tuple[Any, ...] | None = None
    union: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    min_items: int | None = None
    max_items: int | None = None
    pattern: str | None = None
    items: str | None = None  # "string" | "object" | "any"
    item_min_length: int | None = None
    item_max_length: int | None = None
    item_enum: tuple[Any, ...] | None = None
    default: Any = _MISSING

    def schema(self) -> dict[str, Any]:
        base_types = list(self.union) if self.union else [self.kind]
        types = list(base_types)
        if self.nullable:
            types.append("null")
        result: dict[str, Any] = {
            "type": types[0] if len(types) == 1 else types,
        }
        if self.enum is not None:
            values: list[Any] = list(self.enum)
            if self.nullable and None not in values:
                values.append(None)
            result["enum"] = values
        else:
            if self.kind == "string" and self.union is None:
                if self.min_length is not None:
                    result["minLength"] = self.min_length
                if self.max_length is not None:
                    result["maxLength"] = self.max_length
                if self.pattern is not None:
                    result["pattern"] = self.pattern
            if self.minimum is not None and (
                self.kind in ("integer", "number") or (self.union or ())
            ):
                result["minimum"] = self.minimum
            if self.maximum is not None and (
                self.kind in ("integer", "number") or (self.union or ())
            ):
                result["maximum"] = self.maximum
            if self.kind == "array":
                if self.min_items is not None:
                    result["minItems"] = self.min_items
                if self.max_items is not None:
                    result["maxItems"] = self.max_items
                item_schema: dict[str, Any] = {"type": self.items or "object"}
                if self.items == "string":
                    if self.item_min_length is not None:
                        item_schema["minLength"] = self.item_min_length
                    if self.item_max_length is not None:
                        item_schema["maxLength"] = self.item_max_length
                    if self.item_enum is not None:
                        item_schema["enum"] = list(self.item_enum)
                result["items"] = item_schema
        if self.default is not _MISSING:
            result["default"] = self.default
        result["description"] = self.description
        return result


@dataclass(frozen=True)
class RestToolSpec:
    name: str
    method: str
    path: str
    description: str
    fields: tuple[FieldSpec, ...]
    idempotency: str = "none"  # "required" | "none"
    branch: tuple[str, str] | None = None  # (arg, alternate path template)

    def schema(self) -> dict[str, Any]:
        properties = {spec.name: spec.schema() for spec in self.fields}
        required = [spec.name for spec in self.fields if spec.required]
        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def path_params(self) -> tuple[str, ...]:
        names = _PATH_RE.findall(self.path)
        if self.branch is not None:
            names += _PATH_RE.findall(self.branch[1])
        return tuple(dict.fromkeys(names))

    def field(self, name: str) -> FieldSpec:
        for spec in self.fields:
            if spec.name == name:
                return spec
        raise KeyError(name)


# --------------------------------------------------------------------- builders


def F(
    name: str,
    kind: str = "string",
    loc: str = "body",
    desc: str = "",
    *,
    req: bool = False,
    nullable: bool | None = None,
    default: Any = _MISSING,
    enum: tuple[Any, ...] | None = None,
    union: tuple[str, ...] | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    min_len: int | None = None,
    max_len: int | None = None,
    min_items: int | None = None,
    max_items: int | None = None,
    pattern: str | None = None,
    items: str | None = None,
    item_min_len: int | None = None,
    item_max_len: int | None = None,
    item_enum: tuple[Any, ...] | None = None,
) -> FieldSpec:
    if loc == "path" and req and default is not _MISSING:
        raise ValueError(f"{name}: required path argument must not have a default")
    if loc == "path" and default is _MISSING and not req:
        req = True
    if not req and default is _MISSING and nullable is None:
        default = None
        nullable = True
    if nullable is None:
        nullable = False
    if not desc:
        desc = f"`{name}` argument."
    return FieldSpec(
        name=name,
        kind=kind,
        location=loc,
        description=desc,
        required=req,
        nullable=nullable,
        enum=enum,
        union=union,
        minimum=minimum,
        maximum=maximum,
        min_length=min_len,
        max_length=max_len,
        min_items=min_items,
        max_items=max_items,
        pattern=pattern,
        items=items,
        item_min_length=item_min_len,
        item_max_length=item_max_len,
        item_enum=item_enum,
        default=default,
    )


def P(name: str, desc: str = "", *, max_len: int = 200, **kw: Any) -> FieldSpec:
    return F(name, "string", "path", desc, req=True, min_len=1, max_len=max_len, **kw)


def Q(name: str, desc: str = "", kind: str = "string", **kw: Any) -> FieldSpec:
    return F(name, kind, "query", desc, **kw)


def B(name: str, desc: str = "", kind: str = "string", **kw: Any) -> FieldSpec:
    return F(name, kind, "body", desc, **kw)


def R(name: str, desc: str = "", kind: str = "string", **kw: Any) -> FieldSpec:
    return F(name, kind, "body", desc, req=True, **kw)


IDEMPOTENCY_FIELD = F(
    "idempotency_key",
    "string",
    "header",
    "Required client-generated idempotency key (UUID recommended). Sent as the "
    "Idempotency-Key HTTP header, never in the request body.",
    req=True,
    min_len=1,
    max_len=256,
)


REST_TOOLS: dict[str, RestToolSpec] = {}
EXPANSION_TOOL_NAMES: list[str] = []
EXPANSION_SCHEMAS: dict[str, dict[str, Any]] = {}
EXPANSION_DESCRIPTIONS: dict[str, str] = {}


def add(
    name: str,
    method: str,
    path: str,
    description: str,
    fields: tuple[FieldSpec, ...] | list[FieldSpec] = (),
    *,
    idempotency: str = "none",
    branch: tuple[str, str] | None = None,
) -> None:
    field_list = list(fields)
    if idempotency == "required":
        field_list.append(IDEMPOTENCY_FIELD)
    spec = RestToolSpec(
        name=name,
        method=method.upper(),
        path=path,
        description=description,
        fields=tuple(field_list),
        idempotency=idempotency,
        branch=branch,
    )
    _validate_spec(spec)
    if name in REST_TOOLS:
        raise ValueError(f"duplicate REST tool: {name}")
    REST_TOOLS[name] = spec
    EXPANSION_TOOL_NAMES.append(name)
    EXPANSION_SCHEMAS[name] = spec.schema()
    EXPANSION_DESCRIPTIONS[name] = description


def _validate_spec(spec: RestToolSpec) -> None:
    names = [f.name for f in spec.fields]
    if len(names) != len(set(names)):
        raise ValueError(f"{spec.name}: duplicate argument names")
    path_fields = {f.name for f in spec.fields if f.location == "path"}
    base_params = set(_PATH_RE.findall(spec.path))
    missing = base_params - path_fields
    if missing:
        raise ValueError(f"{spec.name}: missing path arguments {sorted(missing)}")
    for placeholder in base_params:
        if not spec.field(placeholder).required:
            raise ValueError(f"{spec.name}: path argument {placeholder} must be required")
    if spec.branch is not None:
        branch_arg, branch_path = spec.branch
        if branch_arg not in path_fields:
            raise ValueError(f"{spec.name}: branch argument {branch_arg} must be a path field")
        extra = set(_PATH_RE.findall(branch_path)) - path_fields
        if extra:
            raise ValueError(f"{spec.name}: branch path arguments {sorted(extra)} undefined")
    for item in spec.fields:
        if item.location == "header" and item.name != "idempotency_key":
            raise ValueError(f"{spec.name}: unexpected header argument {item.name}")
        if item.required and item.default is not _MISSING:
            raise ValueError(f"{spec.name}: required argument {item.name} has a default")


# Shared body field sets ------------------------------------------------------

def _render_body(*, prompt_required: bool, retake: bool = False) -> list[FieldSpec]:
    fields: list[FieldSpec] = []
    if retake:
        fields.extend(
            [
                B("base_render_id", "Render id to base the retake on.", max_len=64),
                B("type", "Render type override.", enum=RENDER_TYPES, nullable=True, default=None),
                B("engine", "Engine id override.", max_len=64, nullable=True, default=None),
            ]
        )
    else:
        fields.extend(
            [
                B("type", "Render type.", enum=RENDER_TYPES, default="video"),
                B("engine", "Engine id (default 'mock').", max_len=64, default="mock"),
            ]
        )
    if prompt_required:
        fields.append(R("prompt", "Prompt text (data only).", min_len=1, max_len=16000))
    else:
        fields.append(B("prompt", "Prompt text (data only).", max_len=16000))
    fields.extend(
        [
        B("seed", "Random seed.", kind="integer", minimum=0, maximum=2**63 - 1),
        B("frames", "Frame count.", kind="integer", minimum=1, maximum=4096),
        B("fps", "Frames per second.", kind="number", minimum=0.01, maximum=240),
        B("checkpoint", "Checkpoint / model name.", max_len=256),
        B("preset", "Tela preset name recorded for provenance (server preset switching needs a serve restart).", max_len=256),
        B("lora", "LoRA adapters array of {name, weight}.", kind="array", items="object", max_items=32),
        B("sampling", "Sampling preset object.", kind="object"),
        B("refs", "Reference asset ids / paths, or data:<mime>;base64,... URIs for HTTP tela (stored as digests; MCP body cap 256 KiB).", kind="array", items="string", max_items=16, item_min_len=1, item_max_len=512),
        B("audio", "Audio mode.", enum=AUDIO_MODES),
        B("audio_path", "External audio path when audio='path'.", max_len=1024),
        B("provider", "Prompt provenance provider.", max_len=128),
        B("model", "Prompt provenance model.", max_len=256),
        B("priority", "Queue priority.", kind="integer", minimum=-100, maximum=1000, default=0),
        B("gpu", "GPU lease declaration object.", kind="object"),
        ]
    )
    return fields


# ============================================================================
# Query / series / episodes / script / prompt tasks
# ============================================================================

add(
    "list_series",
    "GET",
    "/series",
    "List all series visible to the calling token.",
)

add(
    "list_episodes",
    "GET",
    "/series/{series_id}/episodes",
    "List episodes (summaries) for one series.",
    [P("series_id", "Series id.")],
)

add(
    "get_episode",
    "GET",
    "/episodes/{episode_id}",
    "Fetch one episode including its shots and current script status.",
    [P("episode_id", "Episode id.")],
)

add(
    "get_script",
    "GET",
    "/episodes/{episode_id}/script",
    "Fetch the current script/storyboard version for an episode.",
    [P("episode_id", "Episode id.")],
)

add(
    "write_script",
    "PUT",
    "/episodes/{episode_id}/script",
    "Write a new script/storyboard version with optimistic expected_version; "
    "the backend validates rules and returns 409 on version conflict or 422 on invalid script.",
    [
        P("episode_id", "Episode id."),
        R("expected_version", "Optimistic lock version (current script version).", kind="integer", minimum=0),
        R("script", "Storyboard object ({target_sentences, segments}).", kind="object"),
        B("source", "Script provenance source.", enum=SCRIPT_SOURCES, default="manual"),
    ],
    idempotency="required",
)

add(
    "validate_script",
    "POST",
    "/episodes/{episode_id}/script:validate",
    "Run synchronous rule validation on a candidate script without saving it.",
    [
        P("episode_id", "Episode id."),
        R("script", "Candidate storyboard object.", kind="object"),
        B("rule_set_version", "Optional rule set version override.", max_len=64),
    ],
)

add(
    "generate_script",
    "POST",
    "/episodes/{episode_id}/script:generate",
    "Generate a storyboard locally from outline/target sentences (deterministic "
    "generator unless a model-backed generator is configured).",
    [
        P("episode_id", "Episode id."),
        R("expected_version", "Optimistic lock version (current script version).", kind="integer", minimum=0),
        R(
            "target_sentences",
            "Target sentences the episode must contain.",
            kind="array",
            items="string",
            min_items=1,
            max_items=32,
            item_min_len=1,
            item_max_len=400,
        ),
        B("outline", "Optional outline / scene notes.", max_len=4000, default="", nullable=False),
        B("characters", "Character names.", kind="array", items="string", max_items=64, item_min_len=1, item_max_len=120),
        B("scenes", "Scene descriptions.", kind="array", items="string", max_items=16, item_min_len=1, item_max_len=400),
    ],
    idempotency="required",
)

add(
    "create_prompt_tasks",
    "POST",
    "/episodes/{episode_id}/prompt-tasks",
    "Create prompt-writing tasks for an episode's shots from the current script version.",
    [
        P("episode_id", "Episode id."),
        B("type", "Task type.", enum=TASK_TYPES, default="video", nullable=False),
        B("shot_ids", "Optional subset of shot ids.", kind="array", items="string", max_items=256, item_min_len=1, item_max_len=120),
        B("expected_script_version", "Expected current script version.", kind="integer", minimum=0),
    ],
    idempotency="required",
)

add(
    "produce_episode",
    "POST",
    "/episodes/{episode_id}/produce",
    "Run the staged one-click episode production flow (202): validate script, "
    "ensure prompt tasks (auto_prompt=true writes/submits H3 prompts through "
    "the prompt-task claim/submit contract), render Q0-passing shots, create/"
    "reuse automatic Q0/Q1/Q1a/Q2 reviews (optional shadow-only "
    "auto_vlm_shadow), create a draft episode_cut, then call delivery "
    "assemble/subtitles/dialogue-check and stop at awaiting_human_review "
    "(Q2/Q3 verdicts, cut approve/freeze and deliver remain human). "
    "Use dry_run=true to validate and plan without side effects, until=<stage> "
    "to stop early, and strict=true to turn failed/degraded stages into 409/422.",
    [
        P("episode_id", "Episode id."),
        B(
            "until",
            "Optional early-stop stage: validate/prompts/prompt_tasks/renders/"
            "reviews/cut_draft/assemble/subtitles/dialogue_check/full "
            "(delivered/full are aliases that still stop before delivery).",
            max_len=40,
        ),
        B("review", "Optional review mode (<=40 chars).", max_len=40),
        B("priority", "Optional queue priority.", kind="integer", minimum=-100, maximum=1000, default=0, nullable=False),
        B("expected_script_version", "Optional expected script version.", kind="integer", minimum=0),
        B("dry_run", "Validate and plan without side effects.", kind="boolean", default=False, nullable=False),
        B("auto_prompt", "Automatically write and submit H3 prompts for open/pending prompt tasks.", kind="boolean", default=False, nullable=False),
        B("auto_vlm_shadow", "Request a shadow-only VLM suggestion for renders (never changes Q2).", kind="boolean", default=False, nullable=False),
        B("strict", "Return 409/422 when a downstream stage fails or degrades.", kind="boolean", default=False, nullable=False),
        B("assemble_execute", "Request real delivery assemble execution (requires a frozen cut and real media/ffmpeg).", kind="boolean", default=False, nullable=False),
        B("subtitles_retime", "Retime subtitle cues against a transcript when available.", kind="boolean", default=True, nullable=False),
    ],
    idempotency="required",
)

add(
    "get_production",
    "GET",
    "/productions/{production_id}",
    "Get a production job document: status, full stage list/results, prompt "
    "writing summary, render/review summaries, draft cut, assemble/subtitles/"
    "dialogue-check results and the human handoff (pending Q2 review ids, "
    "artifacts and delivery audit links).",
    [P("production_id", "Production job id (prod_...).")],
)

# ============================================================================
# Generation / engines / jobs / providers / routes / usage
# ============================================================================

add("list_engines", "GET", "/engines", "List registered render engines and capabilities.")

add(
    "probe_engine",
    "POST",
    "/engines/{engine_id}/probe",
    "Probe one engine's capability/health (POST action, no body).",
    [P("engine_id", "Engine id.")],
)

add(
    "free_engine",
    "POST",
    "/engines/{engine_id}/free",
    "Release GPU memory held by one engine (POST action, no body).",
    [P("engine_id", "Engine id.")],
)

add(
    "render_shot",
    "POST",
    "/shots/{shot_id}/render",
    "Submit a shot render job (202 Accepted with a job id).",
    [P("shot_id", "Shot id."), *_render_body(prompt_required=False)],
    idempotency="required",
)

add(
    "retake_shot",
    "POST",
    "/shots/{shot_id}/retake",
    "Submit a retake render job for a shot (202 Accepted).",
    [P("shot_id", "Shot id."), *_render_body(prompt_required=False, retake=True)],
    idempotency="required",
)

add(
    "produce_render",
    "POST",
    "/renders",
    "Submit a free-form render (POST /renders, 202 Accepted).",
    _render_body(prompt_required=True),
    idempotency="required",
)

add(
    "list_jobs",
    "GET",
    "/jobs",
    "List asynchronous jobs, optionally filtered by status.",
    [Q("status", "Optional job status filter.", enum=JOB_STATUSES)],
)

add(
    "cancel_job",
    "POST",
    "/jobs/{job_id}/cancel",
    "Request cancellation of a queued/running job with optional expected_version.",
    [
        P("job_id", "Job id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
    ],
    idempotency="required",
)

add(
    "set_job_priority",
    "PATCH",
    "/jobs/{job_id}",
    "Change job priority (PATCH /jobs/{id}).",
    [
        P("job_id", "Job id."),
        R("priority", "New queue priority.", kind="integer", minimum=-100, maximum=1000),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
    ],
    idempotency="required",
)

add("list_providers", "GET", "/providers", "List configured model providers (credentials redacted).")

add(
    "list_provider_models",
    "GET",
    "/providers/{provider_id}/models",
    "List models offered by one provider.",
    [P("provider_id", "Provider id.")],
)

add(
    "test_provider",
    "POST",
    "/providers/{provider_id}/test",
    "Run a provider connectivity/health test (POST action, requires models/admin scope).",
    [P("provider_id", "Provider id.")],
)

add(
    "get_model_routes",
    "GET",
    "/model-routes",
    "List task model routes; pass task to fetch a single route instead.",
    [
        F(
            "task",
            "string",
            "path",
            "Optional task route name; when omitted all routes are listed.",
            nullable=True,
            default=None,
            min_len=1,
            max_len=64,
            pattern=r"^[a-z][a-z0-9_.-]{0,63}$",
        )
    ],
    branch=("task", "/model-routes/{task}"),
)

add(
    "patch_model_routes",
    "PATCH",
    "/model-routes",
    "Update a model route (requires admin scope; expected_version guards concurrency).",
    [
        R(
            "task",
            "Task name (e.g. script.generate, review.vlm).",
            max_len=128,
            pattern=r"^[a-z][a-z0-9_.-]{0,63}$",
        ),
        R(
            "targets",
            "Ordered route targets [{provider, model, snapshot?, price?}].",
            kind="array",
            items="object",
            min_items=1,
            max_items=16,
        ),
        B("local_only", "Restrict to local providers.", kind="boolean", default=False, nullable=False),
        B("budget", "Budget object {per_episode, per_day, per_call}.", kind="object"),
        B("timeout", "Per-call timeout seconds.", kind="number", minimum=0.01, maximum=3600),
        B("expected_version", "Optimistic lock version.", kind="integer", minimum=0),
    ],
    idempotency="required",
)

add(
    "get_usage",
    "GET",
    "/usage",
    "Query the provider usage ledger with optional filters.",
    [
        Q("provider", "Filter by provider id."),
        Q("task", "Filter by task name."),
        Q("episode", "Filter by episode id."),
        Q("status", "Filter by call status."),
    ],
)

# ============================================================================
# Reviews
# ============================================================================

add(
    "list_reviews",
    "GET",
    "/reviews/queue",
    "List the review queue with optional subject_type/gate/status filters.",
    [
        Q("subject_type", "Filter by subject type.", enum=REVIEW_SUBJECT_TYPES),
        Q("gate", "Filter by review gate.", enum=REVIEW_GATES),
        Q("status", "Filter by review status.", enum=REVIEW_STATUSES),
    ],
)

add(
    "get_review",
    "GET",
    "/reviews/{review_id}",
    "Fetch one review record (includes contact sheet URLs when present).",
    [P("review_id", "Review id.")],
)

add(
    "create_review",
    "POST",
    "/reviews",
    "Open a pending manual review row for one prompt/render/cut version "
    "(verdicts still require submit_verdict).",
    [
        R("subject_type", "Review subject type.", enum=REVIEW_SUBJECT_TYPES),
        R("subject_id", "Subject id.", min_len=1, max_len=200),
        R("expected_version", "Optimistic lock version (subject current version).", kind="integer", minimum=1),
        R("gate", "Review gate.", enum=REVIEW_GATES),
        B("reason_code", "Optional structured reason code.", max_len=120),
        B("tags", "Optional review tags.", kind="array", items="string", max_items=50, item_min_len=1, item_max_len=64),
        B("notes", "Optional reviewer notes.", max_len=4000),
        B("confidence", "Optional confidence 0..1.", kind="number", minimum=0, maximum=1),
        B("evidence", "Optional evidence object.", kind="object"),
        B("reviewer", "Optional reviewer identity.", max_len=200),
        B("agent_name", "Optional agent name for provenance.", max_len=200),
        B("model_name", "Optional model name for provenance.", max_len=200),
        B("contact_sheet_url", "Optional contact sheet URL.", max_len=1024),
    ],
    idempotency="required",
)

add(
    "submit_verdict",
    "POST",
    "/reviews/{review_id}/verdict",
    "Submit a human/reviewer verdict with expected_version; 409 conflict is preserved.",
    [
        P("review_id", "Review id."),
        R("expected_version", "Optimistic lock version.", kind="integer", minimum=1),
        R("verdict", "Verdict.", enum=REVIEW_VERDICTS),
        R("reviewer", "Reviewer identity.", min_len=1, max_len=200),
        B("subject_type", "Optional double-check of subject type.", enum=REVIEW_SUBJECT_TYPES),
        B("subject_id", "Optional double-check of subject id.", max_len=200),
        B("gate", "Optional double-check of gate.", enum=REVIEW_GATES),
        B("reason_code", "Structured reason code.", max_len=120),
        B("tags", "Review tags.", kind="array", items="string", max_items=50, item_min_len=1, item_max_len=64),
        B("notes", "Free-form reviewer notes.", max_len=4000),
        B("confidence", "Confidence 0..1.", kind="number", minimum=0, maximum=1),
        B("evidence", "Evidence object.", kind="object"),
        B("agent_name", "Agent name for provenance.", max_len=200),
        B("model_name", "Model name for provenance.", max_len=200),
    ],
    idempotency="required",
)

add(
    "vlm_review",
    "POST",
    "/renders/{render_id}/vlm-review",
    "Trigger a shadow-only VLM pre-review for a render (never authoritative).",
    [
        P("render_id", "Render id."),
        B("provider", "Optional provider override.", max_len=100),
        B("model", "Optional model override.", max_len=200),
        B("checklist", "Optional checklist items.", kind="array", items="string", max_items=50, item_min_len=1, item_max_len=400),
        B("frames", "Optional frame paths/urls.", kind="array", items="string", max_items=100, item_min_len=1, item_max_len=1024),
        B("context", "Free-form context object.", kind="object"),
    ],
    idempotency="required",
)

# ============================================================================
# Delivery: cuts / tracks / assemble / subtitles / dialogue / deliver / export
# ============================================================================

add(
    "list_cuts",
    "GET",
    "/episodes/{episode_id}/cuts",
    "List cut versions for an episode (latest and latest frozen ids included).",
    [P("episode_id", "Episode id.")],
)

_CUT_OPTIONAL_FIELDS = [
    B("render_ids", "Ordered render ids.", kind="array", items="string", max_items=256, item_min_len=1, item_max_len=120),
    B("tracks", "Tracks array [{type, asset_id, version, ...}].", kind="array", items="object", max_items=64),
    B("clips", "Clip edits array (trim/fade/volume).", kind="array", items="object", max_items=256),
    B("trim", "Legacy alias for clip edits.", kind="array", items="object", max_items=256),
    B("intro", "Intro bookend object.", kind="object"),
    B("outro", "Outro bookend object.", kind="object"),
    B("note", "Optional note.", max_len=500),
]

add(
    "create_cut",
    "POST",
    "/episodes/{episode_id}/cuts",
    "Create a cut version for an episode from renders/tracks/edits.",
    [P("episode_id", "Episode id."), *_CUT_OPTIONAL_FIELDS],
    idempotency="required",
)

add(
    "patch_cut",
    "PATCH",
    "/cuts/{cut_id}",
    "Patch a cut with optimistic expected_version (409 when stale).",
    [
        P("cut_id", "Cut id."),
        R("expected_version", "Optimistic lock version.", kind="integer", minimum=1),
        *_CUT_OPTIONAL_FIELDS,
    ],
    idempotency="required",
)

add(
    "approve_cut",
    "POST",
    "/cuts/{cut_id}/approve",
    "Approve/freeze a cut with optimistic expected_version.",
    [
        P("cut_id", "Cut id."),
        R("expected_version", "Optimistic lock version.", kind="integer", minimum=1),
        B("note", "Optional approval note.", max_len=500),
    ],
    idempotency="required",
)

add(
    "impact_cut",
    "POST",
    "/cuts/{cut_id}/impact",
    "Preview the downstream impact of changing a first frame, render or track.",
    [
        P("cut_id", "Cut id."),
        R("change_type", "Kind of change to evaluate.", enum=IMPACT_CHANGE_TYPES),
        B("id", "Generic target id.", max_len=200),
        B("target_id", "Alternative target id.", max_len=200),
        B("render_id", "Render id for render changes.", max_len=120),
        B("shot_id", "Shot id for first_frame changes.", max_len=120),
        B("asset_id", "Asset id for track changes.", max_len=120),
        B("track_type", "Track type.", enum=TRACK_TYPES),
        B("version", "Asset version (int or string).", union=("integer", "string")),
    ],
)

add(
    "get_tracks",
    "GET",
    "/episodes/{episode_id}/tracks",
    "Fetch episode track metadata (native/dialogue/music/sfx).",
    [P("episode_id", "Episode id.")],
)

add(
    "patch_tracks",
    "PATCH",
    "/episodes/{episode_id}/tracks",
    "Replace episode tracks with expected_version; track changes may return 409 stale.",
    [
        P("episode_id", "Episode id."),
        R("expected_version", "Optimistic lock version.", kind="integer", minimum=1),
        R("tracks", "Tracks array [{type, asset_id, version, ...}].", kind="array", items="object", max_items=64),
        B("note", "Optional note.", max_len=500),
    ],
    idempotency="required",
)

add(
    "assemble_episode",
    "POST",
    "/episodes/{episode_id}/assemble",
    "Create (or execute) the assembly plan for an episode cut.",
    [
        P("episode_id", "Episode id."),
        B("cut_id", "Cut id (defaults to latest frozen cut).", max_len=120),
        B("execute", "Execute the plan instead of plan-only.", kind="boolean", default=False, nullable=False),
        B("retry_job_id", "Existing assembly job id to retry.", max_len=120),
        B(
            "required_tracks",
            "Track types required before assembly.",
            kind="array",
            items="string",
            max_items=8,
            item_min_len=1,
            item_max_len=20,
            item_enum=TRACK_TYPES,
        ),
        B("priority", "Job priority.", kind="integer", default=0, nullable=False),
    ],
    idempotency="required",
)

add(
    "subtitles_episode",
    "POST",
    "/episodes/{episode_id}/subtitles",
    "Generate subtitles (SRT/ASS artifacts) for an episode cut.",
    [
        P("episode_id", "Episode id."),
        B("cut_id", "Cut id (defaults to latest frozen cut).", max_len=120),
        B("retime", "Retime subtitles against the final mix.", kind="boolean", default=True, nullable=False),
        B("beats", "Optional explicit beats.", kind="array", items="object", max_items=512),
        B("lines", "Optional explicit subtitle lines.", kind="array", items="object", max_items=512),
        B("script", "Script/storyboard object or line array.", union=("object", "array")),
        B("transcript", "Transcript list or object.", union=("array", "object")),
        B("language", "Subtitle language.", max_len=20, default="en", nullable=False),
        B("fps", "Optional fps override.", kind="number", minimum=0.01, maximum=240),
        B("burn_in", "Burn-in options object or boolean.", union=("object", "boolean")),
        B("orientation", "Subtitle layout orientation.", enum=ORIENTATIONS, default="landscape", nullable=False),
        B("safe_area", "Safe area margins object.", kind="object"),
        B("font_family", "Font family.", max_len=200, default="Arial", nullable=False),
        B("font_size", "Font size.", kind="integer", minimum=8, maximum=200),
        B("highlight_color", "Highlight color.", max_len=32, default="#FFFF00", nullable=False),
        B("target_sentences", "Target sentences for matching.", kind="array", items="string", max_items=64, item_min_len=1, item_max_len=400),
        B("match_threshold", "Match threshold 0..1.", kind="number", minimum=0, maximum=1, default=0.5, nullable=False),
        B("snap_to_frame", "Snap subtitle boundaries to frames.", kind="boolean", default=False, nullable=False),
        B("audio_path", "Optional audio path for re-timing.", max_len=1024),
    ],
    idempotency="required",
)

add(
    "dialogue_check",
    "POST",
    "/episodes/{episode_id}/dialogue-check",
    "Match expected dialogue against the transcript/final mix and report drift.",
    [
        P("episode_id", "Episode id."),
        B("cut_id", "Cut id (defaults to latest frozen cut).", max_len=120),
        B("retime", "Retime against the final mix.", kind="boolean", default=True, nullable=False),
        B("beats", "Expected dialogue beats.", kind="array", items="object", max_items=512),
        B("lines", "Expected dialogue lines.", kind="array", items="object", max_items=512),
        B("script", "Script/storyboard object or line array.", union=("object", "array")),
        B("transcript", "Transcript list or object.", union=("array", "object")),
        B("audio_path", "Optional audio path.", max_len=1024),
        B("match_threshold", "Match threshold 0..1.", kind="number", minimum=0, maximum=1, default=0.6, nullable=False),
        B("lookahead", "Line lookahead window.", kind="integer", minimum=1, maximum=50, default=5, nullable=False),
        B("record", "Record a review/check record.", kind="boolean", default=True, nullable=False),
        B("language", "Dialogue language.", max_len=20, default="en", nullable=False),
    ],
    idempotency="required",
)

add(
    "deliver_episode",
    "POST",
    "/episodes/{episode_id}/deliver",
    "Run the delivery gate and deliver an episode (blocked when audio/licensing gates fail).",
    [
        P("episode_id", "Episode id."),
        B("cut_id", "Cut id (defaults to latest frozen cut).", max_len=120),
        B("note", "Optional delivery note.", max_len=500),
    ],
    idempotency="required",
)

add(
    "resolve_export",
    "GET",
    "/episodes/{episode_id}/resolve-export",
    "Export the frozen cut as FCPXML or EDL for DaVinci Resolve.",
    [
        P("episode_id", "Episode id."),
        Q("format", "Export format.", enum=RESOLVE_FORMATS, default="fcpxml", nullable=False),
        Q("force", "Force regeneration of the export.", kind="boolean", default=False, nullable=False),
        Q("cut_id", "Optional cut id.", max_len=120),
    ],
)

add(
    "get_audit_report",
    "GET",
    "/episodes/{episode_id}/audit-report",
    "Build the audit report for an episode (provenance, reviews, artifacts).",
    [P("episode_id", "Episode id.")],
)

add(
    "list_artifacts",
    "GET",
    "/episodes/{episode_id}/artifacts",
    "List produced artifacts for an episode.",
    [
        P("episode_id", "Episode id."),
        Q("kind", "Optional artifact kind filter.", max_len=64),
    ],
)

add(
    "get_artifact",
    "GET",
    "/episodes/{episode_id}/artifacts/{artifact_id}",
    "Fetch one artifact's metadata and download URL.",
    [
        P("episode_id", "Episode id."),
        P("artifact_id", "Artifact id."),
    ],
)

# ============================================================================
# Audio: voices / music / sfx / tracks / dubbing / gate / audio policy
# ============================================================================

add(
    "list_voices",
    "GET",
    "/voices",
    "List voice cards with optional status/language/role filters.",
    [
        Q("status", "Filter by voice status.", max_len=40),
        Q("language", "Filter by language.", max_len=20),
        Q("role", "Filter by role.", max_len=120),
    ],
)

add(
    "create_voice",
    "POST",
    "/voices",
    "Create a voice card; consent_hash requires consent_scope and expires_at.",
    [
        R("name", "Voice name.", min_len=1, max_len=120),
        B("role", "Character/role name.", max_len=120),
        B("language", "Language code.", min_len=2, max_len=20, default="en", nullable=False),
        B("description", "Voice description.", max_len=2000),
        B("style", "Style hint.", max_len=300),
        B("ref_audio_path", "Reference audio path (inside data root).", max_len=1024),
        B(
            "consent_hash",
            "Signed consent document hash.",
            min_len=8,
            max_len=256,
            pattern=r"^[A-Za-z0-9+/=_-]{8,256}$",
        ),
        B("consent_scope", "Consent scopes (e.g. clone, tts).", kind="array", items="string", max_items=20, item_min_len=1, item_max_len=40),
        B("consent_signed_at", "ISO consent signing date/time.", max_len=64),
        B("expires_at", "ISO consent expiry date/time.", max_len=64),
        B("provider", "Preferred provider id.", max_len=100),
        B("metadata", "Free-form metadata object.", kind="object"),
    ],
    idempotency="required",
)

add(
    "design_voice",
    "POST",
    "/voices:design",
    "Design a synthetic voice via the configured voice designer provider.",
    [
        R("name", "Voice name.", min_len=1, max_len=120),
        R("description", "Voice description.", min_len=1, max_len=2000),
        B("language", "Language code.", min_len=2, max_len=20, default="en", nullable=False),
        B("role", "Character/role name.", max_len=120),
        B("style", "Style hint.", max_len=300),
        B("provider", "Preferred provider id.", max_len=100),
        B("metadata", "Free-form metadata object.", kind="object"),
    ],
    idempotency="required",
)

add(
    "clone_voice",
    "POST",
    "/voices/{voice_id}/clone",
    "Request voice cloning. Returns 202 pending_approval; consent and approval are enforced.",
    [
        P("voice_id", "Voice id."),
        B("ref_audio_path", "Reference audio path.", max_len=1024),
        B("description", "Description override.", max_len=2000),
        B("style", "Style override.", max_len=300),
        B("ref_text", "Reference transcript for ICL clone mode.", max_len=2000),
        B("provider", "Preferred provider id.", max_len=100),
        B("metadata", "Free-form metadata object.", kind="object"),
    ],
    idempotency="required",
)

add(
    "revoke_voice",
    "POST",
    "/voices/{voice_id}/revoke",
    "Revoke voice consent and cascade stale dubbing jobs/assets, rejecting pending clone approvals.",
    [
        P("voice_id", "Voice id."),
        B("reason", "Revocation reason.", max_len=500),
    ],
    idempotency="required",
)

add(
    "generate_music",
    "POST",
    "/audio/music:generate",
    "Generate a music candidate via the configured music provider.",
    [
        R("prompt", "Music prompt.", min_len=1, max_len=4000),
        B("style", "Style hint.", max_len=500),
        B("lyrics", "Optional lyrics.", max_len=4000),
        B("bpm", "Beats per minute.", kind="integer", minimum=20, maximum=300),
        B("duration_sec", "Duration in seconds.", kind="number", minimum=0.01, maximum=600, default=12.25, nullable=False),
        B("instrumental", "Instrumental only.", kind="boolean", default=True, nullable=False),
        B("provider", "Preferred provider id.", max_len=100),
        B("route", "Task route override.", max_len=120),
        B("language", "Language code.", max_len=20),
        B("episode_id", "Optional episode id for series checks.", max_len=100),
        B("title", "Optional title.", max_len=200),
    ],
    idempotency="required",
)

add(
    "generate_sfx",
    "POST",
    "/audio/sfx:generate",
    "Generate a sound-effect candidate via the configured audio provider.",
    [
        R("prompt", "SFX prompt.", min_len=1, max_len=4000),
        B("style", "Style hint.", max_len=500),
        B("lyrics", "Optional lyrics (rarely used for SFX).", max_len=4000),
        B("bpm", "Beats per minute.", kind="integer", minimum=20, maximum=300),
        B("duration_sec", "Duration in seconds.", kind="number", minimum=0.01, maximum=120, default=2.0, nullable=False),
        B("instrumental", "Instrumental only.", kind="boolean", default=True, nullable=False),
        B("provider", "Preferred provider id.", max_len=100),
        B("route", "Task route override.", max_len=120),
        B("language", "Language code.", max_len=20),
        B("episode_id", "Optional episode id for series checks.", max_len=100),
        B("title", "Optional title.", max_len=200),
    ],
    idempotency="required",
)

add(
    "get_audio_generation",
    "GET",
    "/audio/generations/{generation_id}",
    "Fetch the status/result of a music or SFX generation.",
    [P("generation_id", "Audio generation id.")],
)

add(
    "list_audio_tracks",
    "GET",
    "/audio/tracks",
    "List audio assets/tracks with optional type/episode/license_status filters.",
    [
        Q("type", "Filter by asset type (music/sfx/voice/dubbing/lipsync).", max_len=40),
        Q("episode", "Filter by episode id.", max_len=100),
        Q("license_status", "Filter by license status.", max_len=40),
    ],
)

_DUBBING_FIELDS = [
    R("episode_id", "Episode id to dub.", min_len=1, max_len=100),
    R("script_version", "Script version to dub.", kind="integer", minimum=1),
    R("target_language", "Target language code.", min_len=2, max_len=20),
    R(
        "voice_map",
        "Speaker -> voice id mapping (non-empty object).",
        kind="object",
    ),
    B("lines", "Optional explicit dialogue lines.", kind="array", items="object", max_items=200),
    B("lip_sync", "Request lip-sync metadata.", kind="boolean", default=False, nullable=False),
]

add(
    "dubbing_start",
    "POST",
    "/dubbing/jobs",
    "Create a dubbing job (sentence windows, TTS, consent gates).",
    _DUBBING_FIELDS,
    idempotency="required",
)

add(
    "get_dubbing_job",
    "GET",
    "/dubbing/jobs/{job_id}",
    "Fetch a dubbing job by id.",
    [P("job_id", "Dubbing job id.")],
)

add(
    "cancel_dubbing_job",
    "POST",
    "/dubbing/jobs/{job_id}/cancel",
    "Cancel a queued/started dubbing job with optional expected_version.",
    [
        P("job_id", "Dubbing job id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("reason", "Optional cancellation reason.", max_len=500),
    ],
    idempotency="required",
)

add(
    "get_audio_delivery_gate",
    "GET",
    "/audio/delivery-gate",
    "Check whether audio assets block delivery (409 delivery_blocked unless informative=true).",
    [
        Q("episode_id", "Episode id scope.", max_len=100),
        Q("asset_id", "Optional asset id filter (repeatable).", kind="array", items="string", max_items=100, item_min_len=1, item_max_len=120),
        Q("informative", "Return the gate report instead of raising 409.", kind="boolean", default=False, nullable=False),
    ],
)

add(
    "set_audio_policy",
    "PUT",
    "/series/{series_id}/audio-policy",
    "Set a series audio policy (native / native_music_off / external_dub) with expected_version.",
    [
        P("series_id", "Series id."),
        R("expected_version", "Optimistic lock version.", kind="integer", minimum=1),
        R("audio_policy", "Audio policy.", enum=AUDIO_POLICIES),
    ],
    idempotency="required",
)

add(
    "select_music",
    "POST",
    "/episodes/{episode_id}/music:select",
    "Select a music/SFX asset into the episode's latest cut tracks.",
    [
        P("episode_id", "Episode id."),
        R("asset_id", "Audio asset id.", min_len=1, max_len=120),
        B("track_type", "Target track type.", enum=MUSIC_TRACK_TYPES, default="music", nullable=False),
        B("meta", "Extra track metadata object.", kind="object"),
    ],
    idempotency="required",
)

# ============================================================================
# Training Skill workshop
# ============================================================================

add("list_datasets", "GET", "/training/datasets", "List training datasets.")

add(
    "create_dataset",
    "POST",
    "/training/datasets",
    "Create a training dataset definition.",
    [
        R("name", "Dataset name.", min_len=1, max_len=160),
        R("kind", "Dataset kind.", enum=DATASET_KINDS),
        B("series_id", "Optional series scope.", max_len=80),
        B("description", "Dataset description.", max_len=2000, default="", nullable=False),
        B("license", "Dataset license id.", max_len=160),
        B("consent", "Consent metadata object/value.", kind="object"),
    ],
    idempotency="required",
)

add(
    "get_dataset",
    "GET",
    "/training/datasets/{dataset_id}",
    "Fetch a training dataset and its items.",
    [P("dataset_id", "Dataset id.")],
)

add(
    "add_dataset_item",
    "POST",
    "/training/datasets/{dataset_id}/items",
    "Add one source item to a training dataset.",
    [
        P("dataset_id", "Dataset id."),
        R("source_type", "Item source type.", enum=ITEM_SOURCE_TYPES),
        R("source_id", "Source render/ff/character/asset id.", min_len=1, max_len=200),
        B("source_review_id", "Source review id for provenance.", max_len=120),
        B("split", "Dataset split.", enum=SPLITS),
        B("negative", "Mark as negative sample.", kind="boolean", default=False, nullable=False),
        B("caption", "Caption / annotation.", max_len=4000),
        B("tags", "Tags.", kind="array", items="string", max_items=50, item_min_len=1, item_max_len=64),
        B("path", "Optional explicit file path.", max_len=500),
    ],
    idempotency="required",
)

add(
    "create_dataset_snapshot",
    "POST",
    "/training/datasets/{dataset_id}/snapshot",
    "Freeze an immutable dataset snapshot (dedupe/sha256/split).",
    [
        P("dataset_id", "Dataset id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("note", "Optional snapshot note.", max_len=500),
    ],
    idempotency="required",
)

add(
    "get_dataset_manifest",
    "GET",
    "/training/datasets/{dataset_id}/manifest",
    "Fetch the dataset manifest (export-manifest view).",
    [P("dataset_id", "Dataset id.")],
)

add(
    "start_training",
    "POST",
    "/training/jobs",
    "Submit a training job for a dataset snapshot (requires train scope; may require approval).",
    [
        R("dataset_id", "Dataset id.", min_len=1, max_len=120),
        B("skill_type", "Skill type label.", min_len=2, max_len=40),
        B("skill_name", "Optional skill name.", min_len=1, max_len=160),
        B("base_model", "Base model id.", max_len=200),
        B("base_checkpoint", "Base checkpoint path/id.", max_len=300),
        B("trainer_adapter", "Trainer adapter id.", max_len=80, default="fake-trainer", nullable=False),
        B("trainer_version", "Trainer version.", max_len=80),
        B("env_lock", "Environment lock object or string.", union=("object", "string")),
        B("config", "Trainer config object (rank/alpha/steps/lr/...).", kind="object"),
        B("priority", "Job priority.", kind="integer", minimum=-100, maximum=100, default=0, nullable=False),
        B("budget", "Budget object or number.", union=("object", "number")),
        B("gpu", "GPU lease declaration object.", kind="object"),
        B("approval_request_id", "Approval request id when approval is required.", max_len=120),
        B("require_approval", "Require approval before starting.", kind="boolean", default=False, nullable=False),
        B("auto_start", "Start immediately after admission.", kind="boolean", default=True, nullable=False),
    ],
    idempotency="required",
)

add(
    "list_training_jobs",
    "GET",
    "/training/jobs",
    "List training jobs with optional filters.",
    [
        Q("status", "Filter by job status.", enum=TRAINING_JOB_STATUSES),
        Q("dataset_id", "Filter by dataset id.", max_len=120),
        Q("skill_type", "Filter by skill type.", max_len=40),
        Q("limit", "Maximum rows (1-500).", kind="integer", minimum=1, maximum=500),
    ],
)

add(
    "get_training_job",
    "GET",
    "/training/jobs/{job_id}",
    "Fetch a training job including checkpoints.",
    [P("job_id", "Training job id.")],
)

add(
    "cancel_training_job",
    "POST",
    "/training/jobs/{job_id}/cancel",
    "Cancel a training job with optional expected_version.",
    [
        P("job_id", "Training job id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("reason", "Optional cancellation reason.", max_len=300),
    ],
    idempotency="required",
)

add(
    "evaluate_training_job",
    "POST",
    "/training/jobs/{job_id}/eval",
    "Run holdout evaluation for a training job (eval_set must contain 10-20 prompts).",
    [
        P("job_id", "Training job id."),
        B("eval_set", "Holdout prompts (10-20).", kind="array", items="string", min_items=10, max_items=20, item_min_len=1, item_max_len=4000),
        B("seed", "Evaluation seed.", kind="integer", minimum=0, maximum=2147483647),
        B("skill_id", "Optional skill id to evaluate.", max_len=120),
        B("baseline_metrics", "Baseline metrics object.", kind="object"),
        B("reviewer", "Reviewer identity.", max_len=120),
        B("blind_review", "Use blind A/B review.", kind="boolean", default=True, nullable=False),
    ],
    idempotency="required",
)

add(
    "list_skills",
    "GET",
    "/training/skills",
    "List registered training skills with optional filters.",
    [
        Q("status", "Filter by skill status.", enum=SKILL_STATUSES),
        Q("kind", "Filter by skill kind.", enum=SKILL_KINDS),
        Q("trigger_word", "Filter by trigger word.", max_len=64),
    ],
)

add(
    "get_skill",
    "GET",
    "/training/skills/{skill_id}",
    "Fetch a training skill record/model card.",
    [P("skill_id", "Skill id.")],
)

add(
    "create_skill",
    "POST",
    "/training/skills",
    "Register a training skill version (semver + trigger word required).",
    [
        R("name", "Skill name.", min_len=1, max_len=160),
        B("kind", "Skill kind.", enum=SKILL_KINDS, default="lora", nullable=False),
        B("base_model", "Base model id.", max_len=200),
        B("training_job_id", "Source training job id.", max_len=120),
        B("dataset_id", "Source dataset id.", max_len=120),
        B("config_hash", "Training config hash.", min_len=8, max_len=128),
        B("model_sha256", "Model/LoRA sha256.", min_len=8, max_len=128),
        R(
            "semver",
            "Semantic version (x.y.z with optional -prerelease/+build).",
            min_len=5,
            max_len=64,
            pattern=(
                r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
            ),
        ),
        R(
            "trigger_word",
            "Trigger word (must be unique among promoted skills).",
            min_len=1,
            max_len=64,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        ),
        B("recommended_strength", "Recommended LoRA strength 0..2.", kind="number", minimum=0, maximum=2, default=0.8, nullable=False),
        B("compatible_engine_versions", "Compatible engine versions (list or comma string).", union=("array", "string")),
        B("known_failures", "Known failure notes (list or comma string).", union=("array", "string")),
        B("prohibited_uses", "Prohibited uses (list or comma string).", union=("array", "string")),
        B("license", "License id.", max_len=160),
        B("status", "Creation status.", enum=("draft", "evaluated"), default="draft", nullable=False),
        B("eval_id", "Evaluation record id.", max_len=120),
        B("notes", "Notes.", max_len=2000),
    ],
    idempotency="required",
)

add(
    "promote_skill",
    "POST",
    "/training/skills/{skill_id}/promote",
    "Promote a training skill to active use (may require an approval_request_id).",
    [
        P("skill_id", "Skill id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("approval_request_id", "Approval request id.", max_len=120),
        B("reason", "Promotion reason.", max_len=500),
    ],
    idempotency="required",
)

add(
    "bake_skill",
    "POST",
    "/training/skills/{skill_id}/bake",
    "Bake a LoRA into a quantized checkpoint (tela quantize --lora).",
    [
        P("skill_id", "Skill id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("base_checkpoint", "Base checkpoint override.", max_len=300),
        B("quant", "Quantization mode.", enum=QUANT_MODES, default="int4", nullable=False),
    ],
    idempotency="required",
)

add(
    "retire_skill",
    "POST",
    "/training/skills/{skill_id}/retire",
    "Retire a promoted skill.",
    [
        P("skill_id", "Skill id."),
        B("expected_version", "Optional optimistic lock version.", kind="integer", minimum=1),
        B("reason", "Retirement reason.", max_len=500),
    ],
    idempotency="required",
)

add(
    "export_skill",
    "GET",
    "/training/skills/{skill_id}/export",
    "Export a skill package (requires train scope and an approval_request_id when enforced).",
    [
        P("skill_id", "Skill id."),
        Q("approval_request_id", "Approval request id.", max_len=120),
    ],
)

# ============================================================================
# Approvals
# ============================================================================

add(
    "list_approvals",
    "GET",
    "/approvals",
    "List approval requests with optional status/type filters.",
    [
        Q("status", "Filter by status (pending/approved/rejected).", max_len=60),
        Q("type", "Filter by approval type.", max_len=60),
    ],
)

add(
    "get_approval",
    "GET",
    "/approvals/{approval_id}",
    "Fetch one approval request.",
    [P("approval_id", "Approval request id.")],
)

add(
    "create_approval",
    "POST",
    "/approvals",
    "Request a human approval for a high-risk operation (voice clone, export, training).",
    [
        R("type", "Approval type.", min_len=2, max_len=40, pattern=r"^[a-z][a-z0-9_.-]{1,39}$"),
        R("target", "Target resource id.", min_len=1, max_len=200),
        B("payload", "Free-form payload object.", kind="object"),
    ],
    idempotency="required",
)

add(
    "approve_approval",
    "POST",
    "/approvals/{approval_id}/approve",
    "Approve a pending approval request (requires admin scope; not for remote MCP clients).",
    [
        P("approval_id", "Approval request id."),
        B("reason", "Optional decision reason.", max_len=500),
    ],
    idempotency="required",
)

add(
    "reject_approval",
    "POST",
    "/approvals/{approval_id}/reject",
    "Reject a pending approval request (requires admin scope; not for remote MCP clients).",
    [
        P("approval_id", "Approval request id."),
        B("reason", "Optional decision reason.", max_len=500),
    ],
    idempotency="required",
)

# ============================================================================
# System status / observability (read-only, scope read|admin)
# ============================================================================

add(
    "get_system_status",
    "GET",
    "/system/status",
    "Aggregate read-only system snapshot: service status, disk, live GPU metrics with "
    "per-process memory and history summary, C: scan baseline/history/alerts, backups, and "
    "the job queue with recent renders and recent failures. A successful GPU probe may also "
    "append one throttled sample to the local GPU metrics history file.",
    [
        Q(
            "recent_limit",
            "How many recent renders/failures to include (0-50, default 5).",
            kind="integer",
            minimum=0,
            maximum=50,
        ),
    ],
)

add(
    "get_system_disk",
    "GET",
    "/system/disk",
    "Read-only disk usage for the data root with the low-space threshold flag.",
)

add(
    "get_system_gpu",
    "GET",
    "/system/gpu",
    "Read-only live GPU utilization/memory/temperature (nvidia-smi) with per-process "
    "compute-app memory; returns status=unknown instead of fabricating readings. A successful "
    "probe may append one throttled sample (default >=10s apart) to the local GPU metrics "
    "history file.",
)

add(
    "get_gpu_history",
    "GET",
    "/system/gpu/history",
    "Read the stored GPU metrics time series (bounded retention window) with per-GPU and "
    "per-process summaries.",
    [
        Q("hours", "Window in hours (0.05-720, default retention window).", kind="number", minimum=0.05, maximum=720),
        Q("limit", "Most recent N samples to return (1-5000, default 200).", kind="integer", minimum=1, maximum=5000),
        Q("gpu_index", "Only include samples for this GPU index (0-64).", kind="integer", minimum=0, maximum=64),
    ],
)

add(
    "get_c_scan_status",
    "GET",
    "/system/c-scan",
    "Read-only C: zero-write scan baseline/allowlist summary (never executes a scan).",
)

add(
    "list_c_scan_history",
    "GET",
    "/system/c-scan/history",
    "Stored C: scan history entries (newest first) with findings diff vs the previous scan "
    "and alert evaluation (threshold / new findings / scan failure / missing finding count). "
    "By default (include_findings=false) finding paths are omitted from findings, diff lists "
    "and alert samples; counts and diffs are still returned.",
    [
        Q("limit", "Entries to return (1-100, default 20).", kind="integer", minimum=1, maximum=100),
        Q("include_findings", "Include the stored findings list in each entry.", kind="boolean"),
        Q("alerts_only", "Only return entries that triggered an alert.", kind="boolean"),
    ],
)

add(
    "get_system_backups",
    "GET",
    "/system/backups",
    "Read-only summary of backup receipts found under <data_root>/logs.",
)

add(
    "get_openapi_summary",
    "GET",
    "/system/openapi-summary",
    "Summary of the backend OpenAPI document: path/operation counts, groups, tags, schema "
    "count, security schemes and a stable schema digest.",
)
