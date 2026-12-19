"""Music / SFX generation, library, selection and delivery gate routes."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from ..audio.contracts import AudioContractError, EpisodeTracks, TrackRef
from ..audio.dubbing import DubbingError, external_audio_arg, should_replace_audio
from ..core import events
from ..core.auth import Principal, require
from ..core.errors import Error
from ..providers.base import Usage
from .adapters import MusicRequest
from .audio_probe import extension_for_format
from .common import (
    OptionalKey,
    atomic_write_bytes,
    check_series,
    dumps,
    ensure_ready,
    get_episode,
    now_iso,
    run_write,
    safe_component,
)
from .errors import AdapterError
from .gate import verify_assets_for_delivery
from .serializers import serialize_asset, serialize_generation, voices_map
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require("read"))]
Producer = Annotated[Principal, Depends(require("produce"))]

ALLOWED_ASSET_TYPES = frozenset(
    {"music", "sfx", "voice", "dubbing", "dub", "lipsync"}
)
ALLOWED_LICENSE_STATUSES = frozenset({"unverified", "verified", "rejected", "pending"})


class MusicGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    lyrics: Annotated[str, StringConstraints(max_length=4000)] | None = None
    bpm: int | None = Field(default=None, ge=20, le=300)
    duration_sec: float = Field(
        default=12.25,
        gt=0,
        le=600,
        validation_alias=AliasChoices("duration_sec", "duration"),
    )
    instrumental: bool = True
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    route: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    language: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class SfxGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    lyrics: Annotated[str, StringConstraints(max_length=4000)] | None = None
    bpm: int | None = Field(default=None, ge=20, le=300)
    duration_sec: float = Field(
        default=2.0,
        gt=0,
        le=120,
        validation_alias=AliasChoices("duration_sec", "duration"),
    )
    instrumental: bool = True
    provider: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    route: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    language: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class MusicSelectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    track_type: Literal["music", "sfx"] = "music"
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_validator("meta")
    @classmethod
    def _meta(cls, value):
        try:
            encoded = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"meta must be JSON-serializable: {exc}") from exc
        if len(encoded) > 8192:
            raise ValueError("meta is too large")
        return value


class DialogueStrategyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    audio_policy: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None
    whisper_issues: Any = None
    retries: int = Field(default=0, ge=0, le=100)
    external_audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None


def _generate(request: Request, user: Principal, key: str | None, kind: str, body) -> JSONResponse:
    payload = body.model_dump(mode="json")
    path = f"/api/v1/audio/{kind}:generate"
    content = ["POST", path, payload]
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: _generate_action(request, db, user, kind, body, payload),
    )


def _generate_action(request: Request, db, user: Principal, kind: str, body, payload: dict):
    episode_id = body.episode_id
    series_id = None
    if episode_id:
        episode = get_episode(db, episode_id, user)
        series_id = episode["series_id"]
    prefix = "music" if kind == "music" else "sfx"
    adapters = request.app.state.audio_adapters
    adapter = (
        adapters.sfx
        if kind == "sfx" and getattr(adapters, "sfx", None) is not None
        else adapters.music
    )
    gen_id = f"{prefix}gen_" + uuid4().hex
    now = now_iso()
    route = body.route or (
        "music.generate" if kind == "music" else "sfx.generate"
    )
    db.execute(
        "INSERT INTO audio_generation(id,kind,status,episode_id,series_id,route,"
        "request_json,created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            gen_id,
            kind,
            "queued",
            episode_id,
            series_id,
            route,
            dumps(payload),
            user.agent,
            now,
            now,
        ),
    )
    events.append(
        db,
        f"{prefix}.queued",
        gen_id,
        {
            "generation_id": gen_id,
            "kind": kind,
            "episode_id": episode_id,
            "route": route,
            "requested_by": user.agent,
        },
        series_id,
    )
    db.execute(
        "UPDATE audio_generation SET status='started', started_at=?, updated_at=? WHERE id=?",
        (now, now, gen_id),
    )
    events.append(
        db,
        f"{prefix}.started",
        gen_id,
        {
            "generation_id": gen_id,
            "kind": kind,
            "episode_id": episode_id,
            "provider": getattr(adapter, "provider_id", None),
            "model": getattr(adapter, "model", None),
        },
        series_id,
    )
    adapter_request = MusicRequest(
        kind=kind,
        prompt=body.prompt,
        style=body.style,
        lyrics=body.lyrics,
        bpm=body.bpm,
        duration_sec=float(body.duration_sec),
        instrumental=bool(body.instrumental),
        language=body.language,
        provider_hint=body.provider,
        route=body.route,
        episode_id=episode_id,
    )
    provider_name = getattr(adapter, "provider_id", body.provider or "fake")
    model_name = getattr(adapter, "model", "fake")
    h = content_hash([kind, payload])
    try:
        result = run_provider_call(
            adapters,
            task=route,
            episode_id=episode_id,
            series_id=series_id,
            provider=provider_name,
            model=model_name,
            estimate_usage=Usage(seconds=max(1, math.ceil(body.duration_sec)), calls=1),
            data_types=("audio",),
            content_hash_value=h,
            call=lambda: adapter.generate(adapter_request),
        )
    except Exception as exc:
        if isinstance(exc, AdapterError) and exc.fatal:
            raise Error(
                exc.code,
                exc.status,
                adapter=provider_name,
                detail=exc.detail[:300],
            ) from exc
        error = f"{type(exc).__name__}: {exc}"[:500]
        db.execute(
            "UPDATE audio_generation SET status='failed', error=?, updated_at=?, finished_at=? "
            "WHERE id=?",
            (error, now_iso(), now_iso(), gen_id),
        )
        events.append(
            db,
            f"{prefix}.failed",
            gen_id,
            {
                "generation_id": gen_id,
                "kind": kind,
                "episode_id": episode_id,
                "error": error,
                "provider": provider_name,
                "model": model_name,
            },
            series_id,
        )
        row = db.execute(
            "SELECT * FROM audio_generation WHERE id=?", (gen_id,)
        ).fetchone()
        return serialize_generation(db, row), 201

    asset_id = f"{kind}_" + uuid4().hex
    result_metadata = dict(getattr(result, "metadata", {}) or {})
    is_placeholder = bool(result_metadata.get("placeholder"))
    raw = result.audio if isinstance(result.audio, (bytes, bytearray)) else b""
    if is_placeholder and (not raw or len(raw) > 262_144):
        raw = json.dumps(
            {
                "placeholder": True,
                "kind": kind,
                "provider": result.provider,
                "model": result.model,
                "duration_sec": result.duration_sec,
            },
            sort_keys=True,
        ).encode("utf8")
    if not raw:
        raise Error(
            "adapter_invalid_output",
            502,
            adapter=provider_name,
            detail="adapter returned empty audio",
        )
    payload_bytes = bytes(raw)
    sha256 = hashlib.sha256(payload_bytes).hexdigest()
    root = request.app.state.settings.data_root
    if is_placeholder:
        extension = ".json"
    else:
        extension = extension_for_format(
            str(result_metadata.get("audio_format") or "bin")
        )
    path = root / "library" / "music" / f"{safe_component(asset_id, 'asset_id')}{extension}"
    atomic_write_bytes(root, path, payload_bytes)
    duration_sec = float(getattr(result, "duration_sec", None) or body.duration_sec)
    metadata = {
        "kind": kind,
        "style": body.style,
        "bpm": body.bpm,
        "instrumental": body.instrumental,
        "route": route,
        "title": body.title,
        "language": body.language,
        "placeholder": is_placeholder,
        "adapter_mode": result_metadata.get("adapter_mode")
        or ("mock" if is_placeholder else "unknown"),
        "real": bool(result_metadata.get("real", not is_placeholder)),
        "generation_id": gen_id,
        "local": bool(getattr(adapter, "local", True)),
        "adapter_metadata": result_metadata,
    }
    db.execute(
        "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
        "series_id,episode_id,shot_id,provider,model,model_snapshot,source_request_id,"
        "prompt,lyrics,language,duration_sec,lufs,true_peak_db,sha256,metadata_json,"
        "created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,NULL,'unverified','ready',?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id,
            kind,
            1,
            str(path),
            series_id,
            episode_id,
            result.provider,
            result.model,
            result.model_snapshot,
            result.request_id,
            body.prompt,
            body.lyrics,
            body.language,
            duration_sec,
            getattr(result, "lufs", None),
            getattr(result, "true_peak_db", None),
            sha256,
            dumps(metadata),
            user.agent,
            now,
            now,
        ),
    )
    record_provider_call(
        db,
        task=route,
        provider=result.provider,
        model=result.model,
        model_snapshot=result.model_snapshot,
        request_id=result.request_id,
        series_id=series_id,
        episode_id=episode_id,
        content_hash_value=h,
        data_types=("audio",),
        usage=result.usage,
        cost_microcredits=result.cost_microcredits,
        status="ok",
    )
    done_at = now_iso()
    result_payload = {
        "asset_id": asset_id,
        "duration_sec": duration_sec,
        "provider": result.provider,
        "model": result.model,
        "model_snapshot": result.model_snapshot,
        "request_id": result.request_id,
        "license_status": "unverified",
    }
    db.execute(
        "UPDATE audio_generation SET status='succeeded', provider=?, model=?, "
        "model_snapshot=?, request_id=?, result_json=?, asset_id=?, updated_at=?, "
        "finished_at=? WHERE id=?",
        (
            result.provider,
            result.model,
            result.model_snapshot,
            result.request_id,
            dumps(result_payload),
            asset_id,
            done_at,
            done_at,
            gen_id,
        ),
    )
    events.append(
        db,
        f"{prefix}.done",
        gen_id,
        {
            "generation_id": gen_id,
            "asset_id": asset_id,
            "kind": kind,
            "episode_id": episode_id,
            "duration_sec": duration_sec,
            "provider": result.provider,
            "model": result.model,
            "license_status": "unverified",
        },
        series_id,
    )
    row = db.execute("SELECT * FROM audio_generation WHERE id=?", (gen_id,)).fetchone()
    return serialize_generation(db, row), 201


@router.post("/audio/music:generate")
def generate_music(
    request: Request,
    user: Producer,
    body: MusicGenerateRequest,
    key: OptionalKey = None,
):
    return _generate(request, user, key, "music", body)


@router.post("/audio/sfx:generate")
def generate_sfx(
    request: Request,
    user: Producer,
    body: SfxGenerateRequest,
    key: OptionalKey = None,
):
    return _generate(request, user, key, "sfx", body)


@router.get("/audio/generations/{generation_id}")
def get_generation(request: Request, generation_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        row = db.execute(
            "SELECT * FROM audio_generation WHERE id=?", (generation_id,)
        ).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="audio_generation", id=generation_id)
        check_series(user, row["series_id"])
        return serialize_generation(db, row)


def _tracks_query(
    request: Request,
    user: Principal,
    *,
    type: str | None,
    episode: str | None,
    license_status: str | None,
):
    asset_type = type.strip().lower() if type else None
    if asset_type == "dub":
        asset_type = "dubbing"
    if asset_type is not None and asset_type not in ALLOWED_ASSET_TYPES:
        raise Error("invalid_input", 422, fields=["type"])
    license_value = license_status.strip().lower() if license_status else None
    if license_value is not None and license_value not in ALLOWED_LICENSE_STATUSES:
        raise Error("invalid_input", 422, fields=["license_status"])
    episode_id = episode.strip() if episode else None
    if episode_id is not None and (
        not episode_id
        or len(episode_id) > 100
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in episode_id)
    ):
        raise Error("invalid_input", 422, fields=["episode"])
    with request.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM audio_asset WHERE (? IS NULL OR lower(type)=?) "
            "AND (? IS NULL OR episode_id=?) "
            "AND (? IS NULL OR lower(COALESCE(license_status,'unverified'))=?) "
            "AND (? IS NULL OR series_id IS NULL OR series_id IN (SELECT value FROM json_each(?))) "
            "ORDER BY created_at DESC, id",
            (
                asset_type,
                asset_type,
                episode_id,
                episode_id,
                license_value,
                license_value,
                user.series,
                user.series,
            ),
        ).fetchall()
        voices = voices_map(db)
        return [serialize_asset(db, row, voices=voices) for row in rows]


@router.get("/audio/tracks")
def list_tracks(
    request: Request,
    user: Reader,
    type: str | None = None,
    episode: str | None = None,
    episode_id: str | None = None,
    license_status: str | None = None,
):
    if episode and episode_id and episode != episode_id:
        raise Error("invalid_input", 422, fields=["episode", "episode_id"])
    return _tracks_query(
        request,
        user,
        type=type,
        episode=episode or episode_id,
        license_status=license_status,
    )


@router.get("/library/music")
def library_music(request: Request, user: Reader, episode: str | None = None, license_status: str | None = None):
    return _tracks_query(
        request,
        user,
        type="music",
        episode=episode,
        license_status=license_status,
    )


@router.post("/episodes/{episode_id}/music:select")
def select_music(
    request: Request,
    episode_id: str,
    user: Producer,
    body: MusicSelectRequest,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json")
    content = ["POST", f"/api/v1/episodes/{episode_id}/music:select", payload]

    def action(db):
        episode = get_episode(db, episode_id, user)
        asset_row = db.execute(
            "SELECT * FROM audio_asset WHERE id=?", (body.asset_id,)
        ).fetchone()
        if asset_row is None:
            raise Error("not_found", 404, resource="audio_asset", id=body.asset_id)
        check_series(user, asset_row["series_id"])
        asset = dict(asset_row)
        if asset.get("type") != body.track_type:
            raise Error(
                "invalid_asset_type",
                422,
                asset_id=asset["id"],
                asset_type=asset.get("type"),
                track_type=body.track_type,
            )
        if asset.get("status") == "stale" or asset.get("stale_at"):
            raise Error("asset_stale", 409, asset_id=asset["id"])
        track_meta = dict(body.meta)
        for key_name, value in {
            "license_status": asset.get("license_status") or "unverified",
            "provider": asset.get("provider"),
            "model": asset.get("model"),
            "model_snapshot": asset.get("model_snapshot"),
            "sha256": asset.get("sha256"),
            "duration_sec": asset.get("duration_sec"),
        }.items():
            if value is not None:
                track_meta.setdefault(key_name, value)
        ref = TrackRef(
            type=body.track_type,
            asset_id=asset["id"],
            version=asset.get("version") or 1,
            path=asset.get("path"),
            meta=track_meta,
        )
        now = now_iso()
        cut = db.execute(
            "SELECT * FROM episode_cut WHERE episode_id=? "
            "ORDER BY version DESC, created_at DESC, rowid DESC LIMIT 1",
            (episode_id,),
        ).fetchone()
        try:
            if cut is None:
                existing_tracks = EpisodeTracks.from_json("[]")
                previous_tracks_json = existing_tracks.to_json()
                new_tracks = existing_tracks.with_track(ref)
                tracks_json = new_tracks.to_json()
                cut_id = "cut_" + uuid4().hex
                cut_version = 1
                db.execute(
                    "INSERT INTO episode_cut(id,episode_id,render_ids_json,tracks_json,"
                    "version,status,approved_by,created_at) VALUES(?,?,?,?,?,'draft',NULL,?)",
                    (cut_id, episode_id, "[]", tracks_json, cut_version, now),
                )
            else:
                existing_tracks = EpisodeTracks.from_json(cut["tracks_json"] or "[]")
                previous_tracks_json = existing_tracks.to_json()
                new_tracks = existing_tracks.with_track(ref)
                tracks_json = new_tracks.to_json()
                base_version = int(cut["version"] or 1)
                if (cut["status"] or "draft") == "draft":
                    cut_id = cut["id"]
                    cut_version = base_version + 1
                    db.execute(
                        "UPDATE episode_cut SET tracks_json=?, version=? WHERE id=?",
                        (tracks_json, cut_version, cut_id),
                    )
                else:
                    cut_id = "cut_" + uuid4().hex
                    cut_version = base_version + 1
                    db.execute(
                        "INSERT INTO episode_cut(id,episode_id,render_ids_json,tracks_json,"
                        "version,status,approved_by,created_at) VALUES(?,?,?,?,?,'draft',NULL,?)",
                        (
                            cut_id,
                            episode_id,
                            cut["render_ids_json"] or "[]",
                            tracks_json,
                            cut_version,
                            now,
                        ),
                    )
        except AudioContractError as exc:
            raise Error("invalid_tracks", 409, detail=str(exc)[:300]) from exc
        selection_id = "sel_" + uuid4().hex
        db.execute(
            "INSERT INTO music_selection(id,episode_id,asset_id,track_type,cut_id,"
            "cut_version,previous_tracks_json,tracks_json,created_by,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                selection_id,
                episode_id,
                asset["id"],
                body.track_type,
                cut_id,
                cut_version,
                previous_tracks_json,
                tracks_json,
                user.agent,
                now,
            ),
        )
        asset_view = serialize_asset(db, asset_row)
        license_status = asset_view["license_status"]
        events.append(
            db,
            "music.selected",
            episode_id,
            {
                "selection_id": selection_id,
                "episode_id": episode_id,
                "asset_id": asset["id"],
                "track_type": body.track_type,
                "cut_id": cut_id,
                "cut_version": cut_version,
                "license_status": license_status,
                "deliverable": asset_view["deliverable"],
                "selected_by": user.agent,
            },
            episode["series_id"],
        )
        warnings = []
        if not asset_view["deliverable"]:
            warnings.extend(asset_view["delivery_reasons"])
        return (
            {
                "id": selection_id,
                "episode_id": episode_id,
                "asset_id": asset["id"],
                "track_type": body.track_type,
                "cut_id": cut_id,
                "cut_version": cut_version,
                "cut_status": "draft",
                "tracks": new_tracks.to_list(),
                "previous_tracks": existing_tracks.to_list(),
                "license_status": license_status,
                "deliverable": asset_view["deliverable"],
                "delivery_reasons": asset_view["delivery_reasons"],
                "warnings": warnings,
                "created_by": user.agent,
                "created_at": now,
            },
            201,
        )

    return run_write(request, user, key, content, action)


@router.get("/audio/delivery-gate")
def delivery_gate(
    request: Request,
    user: Reader,
    episode_id: str | None = None,
    asset_id: list[str] | None = Query(default=None),
    informative: bool = False,
):
    if episode_id is None and not asset_id:
        raise Error("missing_scope", 422, fields=["episode_id", "asset_id"])
    with request.app.state.db.connect() as db:
        if episode_id is not None:
            get_episode(db, episode_id, user)
        report = verify_assets_for_delivery(
            db, episode_id=episode_id, asset_ids=list(asset_id or [])
        )
    if not report["ok"] and not informative:
        raise Error("delivery_blocked", 409, **report)
    return report


@router.post("/audio/dialogue-strategy")
def dialogue_strategy(request: Request, user: Reader, body: DialogueStrategyRequest):
    from ..audio.contracts import AudioPolicy

    try:
        if body.audio_policy:
            policy = AudioPolicy.parse(body.audio_policy)
        elif body.episode_id:
            with request.app.state.db.connect() as db:
                episode = get_episode(db, body.episode_id, user)
            policy = AudioPolicy.parse(episode["audio_policy"])
        else:
            policy = AudioPolicy.NATIVE
        replace = should_replace_audio(body.whisper_issues, body.retries)
        args = external_audio_arg(policy, body.external_audio_path)
    except DubbingError as exc:
        raise Error("invalid_input", 422, detail=str(exc)) from exc
    except AudioContractError as exc:
        raise Error("invalid_input", 422, fields=["audio_policy"], detail=str(exc)) from exc
    return {
        "audio_policy": policy.value,
        "default_policy": "native",
        "retries": body.retries,
        "min_retries_before_replace": 2,
        "should_replace": replace,
        "recommended_action": (
            "replace_with_tts_or_external_dub" if replace else "keep_native_audio"
        ),
        "tela_audio_args": args,
        "reason": (
            "native audio preferred; replacement only after >=2 retries and a "
            "Whisper dialogue-check failure"
        ),
    }
