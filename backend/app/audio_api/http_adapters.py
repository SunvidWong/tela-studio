"""Configurable HTTP audio backends (music/SFX/TTS/voice design/clone).

Everything is opt-in through ``TELA_AUDIO_ADAPTER_MODE=http`` (or a
per-capability override).  The adapters use ``httpx`` with an injectable
``transport``/client for tests, never log credentials, resolve API keys via
``providers.secrets.SecretRef`` and refuse public URLs unless
``TELA_AUDIO_ALLOW_ONLINE=1`` is set explicitly.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from ..core.config import (
    Settings,
    adapter_flag,
    adapter_float,
    adapter_int,
    adapter_setting,
)
from ..providers.base import ProviderNotConfigured, Usage
from ..providers.ledger import Price
from ..providers.secrets import SecretRef
from .adapters import (
    MusicRequest,
    MusicResult,
    TTSRequest,
    TTSResult,
    VoiceCloneRequest,
    VoiceCloneResult,
    VoiceDesignRequest,
    VoiceDesignResult,
)
from .audio_probe import (
    extension_for_format,
    extract_number,
    sniff_audio_format,
    validate_audio_bytes,
)
from .errors import (
    AdapterBadOutput,
    AdapterEgressBlocked,
    AdapterError,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
)

_CAP_DEFAULTS: dict[str, dict[str, Any]] = {
    "music": {
        "prefix": "MUSIC",
        "provider": "http-ace-step",
        "model": "ace-step-1.5",
        "style": "json",
    },
    "sfx": {
        "prefix": "SFX",
        "provider": "http-ace-step-sfx",
        "model": "ace-step-1.5",
        "style": "json",
    },
    "tts": {
        "prefix": "TTS",
        "provider": "http-qwen3-tts",
        "model": "qwen3-tts",
        "style": "openai",
    },
    "voice_design": {
        "prefix": "VOICE_DESIGN",
        "provider": "http-qwen3-tts-design",
        "model": "qwen3-tts-voice-design",
        "style": "json",
    },
    "voice_clone": {
        "prefix": "VOICE_CLONE",
        "provider": "http-qwen3-tts-clone",
        "model": "qwen3-tts-clone",
        "style": "json",
    },
}
_SECRET_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "credential",
    "authorization",
)
_SAFE_FORMAT = re.compile(r"^[a-z0-9_.-]{1,16}$")
_SAFE_HEADER = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_SAFE_BEARER = re.compile(r"^[A-Za-z0-9._~+/=-]{0,32}$")
_DEFAULT_MAX_BYTES = 50 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


@dataclass(frozen=True)
class HttpAdapterConfig:
    capability: str
    provider_id: str
    model: str
    model_snapshot: str
    endpoint: str | None
    api_style: str
    timeout: float
    max_bytes: int
    allow_online: bool
    data_root: Path
    secret_root: Path
    secret: SecretRef | None = field(default=None, repr=False)
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    price: Price = field(default_factory=Price)
    field_aliases: dict[str, str] = field(default_factory=dict)
    extra_payload: dict[str, Any] = field(default_factory=dict)
    speed: float | None = None
    audio_format: str = "wav"
    clone_inline_ref: bool = False


def _parse_json_setting(
    settings: Settings | None,
    env_name: str,
    *,
    expect_list: bool = False,
) -> Any:
    raw = adapter_setting(settings, env_name)
    if raw is None:
        return None
    if len(raw) > 65536:
        raise AdapterNotConfigured(
            detail=f"{env_name} is too large",
        )
    try:
        value = json.loads(raw)
    except ValueError:
        raise AdapterNotConfigured(
            detail=f"{env_name} must be valid JSON",
        ) from None
    if expect_list:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise AdapterNotConfigured(detail=f"{env_name} must be a JSON string array")
        return value
    if not isinstance(value, Mapping):
        raise AdapterNotConfigured(detail=f"{env_name} must be a JSON object")
    return dict(value)


def load_http_config(
    settings: Settings | None,
    capability: str,
    *,
    data_root: str | os.PathLike[str] | None = None,
    secret_root: str | os.PathLike[str] | None = None,
) -> HttpAdapterConfig:
    defaults = _CAP_DEFAULTS.get(capability)
    if defaults is None:
        raise ValueError(f"unknown audio capability {capability!r}")
    prefix = defaults["prefix"]
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    secrets_root = Path(secret_root) if secret_root is not None else root / "secrets"
    endpoint = (
        adapter_setting(settings, f"TELA_{prefix}_API_URL")
        or adapter_setting(settings, f"TELA_{prefix}_URL")
        or adapter_setting(settings, f"TELA_{prefix}_ENDPOINT")
    )
    style = (
        adapter_setting(settings, f"TELA_{prefix}_API_STYLE")
        or adapter_setting(settings, f"TELA_{prefix}_HTTP_STYLE")
        or defaults["style"]
    ).lower()
    if style not in ("json", "openai"):
        raise AdapterNotConfigured(
            detail=f"TELA_{prefix}_API_STYLE must be 'json' or 'openai'",
        )
    timeout = adapter_float(
        settings,
        f"TELA_{prefix}_TIMEOUT",
        adapter_float(settings, "TELA_AUDIO_HTTP_TIMEOUT", 120.0, minimum=0.1, maximum=3600.0),
        minimum=0.1,
        maximum=3600.0,
    )
    max_bytes = adapter_int(
        settings,
        f"TELA_{prefix}_MAX_AUDIO_BYTES",
        adapter_int(
            settings,
            "TELA_AUDIO_MAX_AUDIO_BYTES",
            _DEFAULT_MAX_BYTES,
            minimum=64,
            maximum=1024 * 1024 * 1024,
        ),
        minimum=64,
        maximum=1024 * 1024 * 1024,
    )
    allow_online = adapter_flag(settings, "TELA_AUDIO_ALLOW_ONLINE", False)
    secret_name = (
        adapter_setting(settings, f"TELA_{prefix}_API_KEY_SECRET")
        or adapter_setting(settings, f"TELA_{prefix}_SECRET")
        or adapter_setting(settings, "TELA_AUDIO_API_KEY_SECRET")
    )
    if secret_name is None:
        # Backwards-friendly shorthand: if TELA_<CAP>_API_KEY is present,
        # resolve it through SecretRef by env name (value is never stored here).
        direct_env = f"TELA_{prefix}_API_KEY"
        config = getattr(settings, "adapter_config", None) if settings is not None else None
        if os.getenv(direct_env) or (isinstance(config, Mapping) and direct_env in config):
            secret_name = direct_env
    secret = (
        SecretRef(name=secret_name, root=secrets_root) if secret_name else None
    )
    auth_header = adapter_setting(settings, "TELA_AUDIO_AUTH_HEADER", "Authorization") or "Authorization"
    if not _SAFE_HEADER.match(auth_header):
        raise AdapterNotConfigured(detail="TELA_AUDIO_AUTH_HEADER is invalid")
    if "TELA_AUDIO_AUTH_SCHEME" in os.environ:
        auth_scheme = os.getenv("TELA_AUDIO_AUTH_SCHEME", "").strip()
    else:
        auth_scheme = adapter_setting(settings, "TELA_AUDIO_AUTH_SCHEME", "Bearer")
        if auth_scheme is None:
            auth_scheme = "Bearer"
    if auth_scheme.lower() in ("none", "raw"):
        auth_scheme = ""
    if auth_scheme and not _SAFE_BEARER.match(auth_scheme):
        raise AdapterNotConfigured(detail="TELA_AUDIO_AUTH_SCHEME is invalid")
    aliases_raw = _parse_json_setting(
        settings, f"TELA_{prefix}_HTTP_FIELD_MAP"
    ) or _parse_json_setting(settings, f"TELA_{prefix}_HTTP_FIELDS")
    aliases: dict[str, str] = {}
    if isinstance(aliases_raw, Mapping):
        for key, value in aliases_raw.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value:
                raise AdapterNotConfigured(
                    detail=f"TELA_{prefix}_HTTP_FIELD_MAP values must be strings",
                )
            aliases[key] = value
    extra_raw = _parse_json_setting(settings, f"TELA_{prefix}_HTTP_EXTRA_JSON")
    extra: dict[str, Any] = {}
    if isinstance(extra_raw, Mapping):
        encoded = json.dumps(dict(extra_raw), ensure_ascii=False)
        if len(encoded) > 8192:
            raise AdapterNotConfigured(detail=f"TELA_{prefix}_HTTP_EXTRA_JSON is too large")
        for key in extra_raw:
            lowered = str(key).lower()
            if any(marker in lowered for marker in _SECRET_KEY_MARKERS):
                raise AdapterNotConfigured(
                    detail=f"TELA_{prefix}_HTTP_EXTRA_JSON must not contain secret fields",
                )
        extra = dict(extra_raw)
    price = Price(
        second=adapter_int(
            settings,
            f"TELA_{prefix}_PRICE_PER_SECOND",
            adapter_int(settings, "TELA_AUDIO_PRICE_PER_SECOND", 0, minimum=0),
            minimum=0,
        ),
        call=adapter_int(
            settings,
            f"TELA_{prefix}_PRICE_PER_CALL",
            adapter_int(settings, "TELA_AUDIO_PRICE_PER_CALL", 0, minimum=0),
            minimum=0,
        ),
    )
    speed = None
    if capability == "tts":
        speed_raw = adapter_setting(settings, "TELA_TTS_SPEED")
        if speed_raw is not None:
            try:
                speed = float(speed_raw)
            except ValueError:
                raise AdapterNotConfigured(detail="TELA_TTS_SPEED must be a number") from None
            if not 0.25 <= speed <= 4.0:
                raise AdapterNotConfigured(detail="TELA_TTS_SPEED must be within 0.25-4.0")
    audio_format = (
        adapter_setting(settings, f"TELA_{prefix}_AUDIO_FORMAT")
        or adapter_setting(settings, "TELA_TTS_AUDIO_FORMAT", "wav")
        or "wav"
    ).lower()
    if not _SAFE_FORMAT.match(audio_format):
        raise AdapterNotConfigured(detail=f"TELA_{prefix}_AUDIO_FORMAT is invalid")
    clone_inline_ref = adapter_flag(settings, "TELA_VOICE_CLONE_INLINE_REF", False)
    return HttpAdapterConfig(
        capability=capability,
        provider_id=adapter_setting(settings, f"TELA_{prefix}_PROVIDER", defaults["provider"])
        or defaults["provider"],
        model=adapter_setting(settings, f"TELA_{prefix}_MODEL", defaults["model"])
        or defaults["model"],
        model_snapshot=adapter_setting(
            settings, f"TELA_{prefix}_MODEL_SNAPSHOT", defaults["model"]
        )
        or defaults["model"],
        endpoint=endpoint,
        api_style=style,
        timeout=timeout,
        max_bytes=max_bytes,
        allow_online=allow_online,
        data_root=root,
        secret_root=secrets_root,
        secret=secret,
        auth_header=auth_header,
        auth_scheme=auth_scheme,
        price=price,
        field_aliases=aliases,
        extra_payload=extra,
        speed=speed,
        audio_format=audio_format,
        clone_inline_ref=clone_inline_ref,
    )


def is_local_endpoint(url: httpx.URL) -> bool:
    host = (url.host or "").strip("[]").lower()
    if not host:
        return False
    if host in _LOOPBACK_HOSTS or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_unspecified
    )


def _parse_endpoint(raw: str | None, capability: str, prefix: str) -> httpx.URL:
    if not raw:
        raise AdapterNotConfigured(
            detail=f"{capability} HTTP endpoint is not configured (set TELA_{prefix}_API_URL)",
        )
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL:
        raise AdapterNotConfigured(detail=f"{capability} HTTP endpoint is invalid") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise AdapterNotConfigured(
            detail=(
                f"{capability} HTTP endpoint must be http(s) without credentials, "
                "query or fragment"
            ),
        )
    return url


def _resolve_under_root(root: Path, raw: str | os.PathLike[str], *, field_name: str) -> Path:
    root_path = Path(root).expanduser().resolve()
    candidate = Path(raw).expanduser()
    target = candidate.resolve() if candidate.is_absolute() else (root_path / candidate).resolve()
    if target.drive.upper() == "C:" or not target.is_relative_to(root_path):
        raise AdapterError(
            "invalid_path",
            detail=f"{field_name} must stay inside data_root",
            status=422,
        )
    return target


def _apply_field_mapping(payload: dict[str, Any], config: HttpAdapterConfig) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for key, value in payload.items():
        if value is None:
            continue
        destination = config.field_aliases.get(key, key)
        mapped[destination] = value
    for key, value in config.extra_payload.items():
        mapped[key] = value
    return mapped


def _parse_usage(raw: Any, duration: float | None) -> Usage:
    data = dict(raw) if isinstance(raw, Mapping) else {}

    def _nonneg(name: str, default: int) -> int:
        value = data.get(name)
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, (float, str)):
            try:
                parsed = int(float(value))
            except (TypeError, ValueError):
                return default
            return parsed if parsed >= 0 else default
        return default

    seconds = _nonneg("seconds", max(1, math.ceil(duration)) if duration and duration > 0 else 0)
    calls = _nonneg("calls", 1)
    return Usage(
        input_tokens=_nonneg("input_tokens", 0),
        output_tokens=_nonneg("output_tokens", 0),
        seconds=seconds,
        calls=calls,
    )


def _json_metadata_source(data: Mapping[str, Any]) -> dict[str, Any]:
    nested = data.get("metadata")
    return dict(nested) if isinstance(nested, Mapping) else {}


class _HttpAudioBase:
    capability: str
    prefix: str

    def __init__(
        self,
        config: HttpAdapterConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ):
        self.config = config
        self.capability = config.capability
        self.prefix = _CAP_DEFAULTS[config.capability]["prefix"]
        self.provider_id = config.provider_id
        self.model = config.model
        self.model_snapshot = config.model_snapshot
        self._transport = transport
        self._client = client
        self.local = True
        if config.endpoint:
            try:
                url = httpx.URL(config.endpoint)
                self.local = is_local_endpoint(url)
            except httpx.InvalidURL:
                self.local = True

    # -- transport / security -------------------------------------------
    def _endpoint(self) -> httpx.URL:
        url = _parse_endpoint(self.config.endpoint, self.capability, self.prefix)
        self._check_egress(url)
        return url

    def _check_egress(self, url: httpx.URL) -> None:
        if is_local_endpoint(url):
            return
        if not self.config.allow_online:
            raise AdapterEgressBlocked(
                detail=(
                    f"remote endpoint host {url.host!r} blocked; set "
                    "TELA_AUDIO_ALLOW_ONLINE=1 to allow data egress"
                ),
            )

    def _auth_headers(self) -> dict[str, str]:
        secret_ref = self.config.secret
        if secret_ref is None:
            return {}
        try:
            secret = secret_ref.resolve()
        except ProviderNotConfigured:
            raise AdapterNotConfigured(
                detail=f"missing credential for {self.capability} HTTP adapter",
            ) from None
        value = (
            f"{self.config.auth_scheme} {secret}".strip()
            if self.config.auth_scheme
            else secret
        )
        return {self.config.auth_header: value}

    def _request(
        self,
        method: str,
        url: httpx.URL,
        *,
        json_body: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        request_headers = {
            "Accept": "application/json, audio/*;q=0.9, */*;q=0.1",
        }
        request_headers.update(self._auth_headers())
        if headers:
            request_headers.update(dict(headers))
        if json_body is not None:
            request_headers.setdefault("Content-Type", "application/json")
        try:
            if self._client is not None:
                return self._client.request(
                    method,
                    str(url),
                    headers=request_headers,
                    json=json_body,
                    timeout=self.config.timeout,
                )
            with httpx.Client(
                transport=self._transport,
                timeout=self.config.timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                return client.request(
                    method,
                    str(url),
                    headers=request_headers,
                    json=json_body,
                    timeout=self.config.timeout,
                )
        except (httpx.TimeoutException, TimeoutError):
            raise AdapterTimeout(
                detail=f"{self.capability} HTTP request timed out after {self.config.timeout:.1f}s",
            ) from None
        except httpx.HTTPError as exc:
            raise AdapterError(
                "provider_request_failed",
                detail=f"{self.capability} HTTP request failed ({type(exc).__name__})",
            ) from None

    def _post_json(self, payload: dict[str, Any]) -> httpx.Response:
        url = self._endpoint()
        body = _apply_field_mapping(payload, self.config)
        return self._request("POST", url, json_body=body)

    def _download(self, raw_url: str) -> bytes:
        try:
            url = httpx.URL(raw_url)
        except httpx.InvalidURL:
            raise AdapterBadOutput(detail="response returned an invalid audio_url") from None
        if url.scheme not in ("http", "https") or not url.host or url.userinfo:
            raise AdapterBadOutput(detail="audio_url must be http(s) without credentials")
        self._check_egress(url)
        headers: dict[str, str] = {}
        endpoint = _parse_endpoint(self.config.endpoint, self.capability, self.prefix)
        same_origin = (
            url.scheme == endpoint.scheme
            and url.host == endpoint.host
            and url.port == endpoint.port
        )
        if same_origin:
            headers.update(self._auth_headers())
        response = self._request("GET", url, headers=headers)
        self._check_status(response)
        content_type = response.headers.get("content-type")
        limit = self.config.max_bytes
        length_header = response.headers.get("content-length")
        if length_header and length_header.isdigit() and int(length_header) > limit:
            raise AdapterOutputTooLarge(detail="downloaded audio exceeds max bytes")
        data = response.content
        if len(data) > limit:
            raise AdapterOutputTooLarge(detail="downloaded audio exceeds max bytes")
        if not data:
            raise AdapterBadOutput(detail="downloaded audio_url returned empty payload")
        fmt = sniff_audio_format(data, content_type)
        if fmt == "bin":
            raise AdapterBadOutput(detail="downloaded audio_url is not a recognized audio file")
        return data

    def _check_status(self, response: httpx.Response) -> None:
        if response.status_code in (408, 504):
            raise AdapterTimeout(detail=f"upstream HTTP {response.status_code}")
        if not response.is_success:
            raise AdapterError(
                "provider_http_error",
                detail=f"upstream returned HTTP {response.status_code}",
                status=502,
            )

    # -- response parsing ------------------------------------------------
    def _extract_words(self, data: Mapping[str, Any], metadata: Mapping[str, Any]) -> Any:
        for source in (data, metadata):
            for key in ("words", "word_timestamps", "cues", "segments"):
                value = source.get(key)
                if isinstance(value, list) and value:
                    return value
        return None

    def _json_audio_bytes(self, data: Mapping[str, Any]) -> tuple[bytes | None, bool]:
        for key in ("audio_base64", "audio_b64"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return self._decode_base64(value), True
        value = data.get("audio")
        if isinstance(value, str) and value.strip():
            if value.startswith("data:"):
                _, _, encoded = value.partition(",")
                return self._decode_base64(encoded), True
            if value.startswith(("http://", "https://")):
                return self._download(value), True
            return self._decode_base64(value), True
        for key in ("audio_url", "url"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return self._download(value), True
        for key in ("audio_path", "file_path"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                path = _resolve_under_root(
                    self.config.data_root, value, field_name=key
                )
                if not path.is_file():
                    raise AdapterBadOutput(detail=f"response {key} does not exist")
                size = path.stat().st_size
                if size > self.config.max_bytes:
                    raise AdapterOutputTooLarge(detail="response audio file exceeds max bytes")
                return path.read_bytes(), True
        return None, False

    @staticmethod
    def _decode_base64(value: str) -> bytes:
        encoded = value.strip()
        if encoded.startswith("data:"):
            _, _, encoded = encoded.partition(",")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise AdapterBadOutput(detail="response audio_base64 is not valid base64") from None
        if not data:
            raise AdapterBadOutput(detail="response audio_base64 decoded to empty bytes")
        return data

    def _parse_audio_response(
        self,
        response: httpx.Response,
        *,
        require_audio: bool,
        require_duration: bool,
    ) -> dict[str, Any]:
        self._check_status(response)
        content_type = (response.headers.get("content-type") or "").lower()
        raw_body = response.content
        is_json = "json" in content_type or (
            "audio/" not in content_type
            and "application/octet-stream" not in content_type
            and raw_body.lstrip()[:1] in (b"{", b"[")
        )
        if is_json:
            if len(raw_body) > self.config.max_bytes * 2 + 65536:
                raise AdapterOutputTooLarge(detail="JSON response exceeds size limit")
            try:
                data = response.json()
            except ValueError:
                raise AdapterBadOutput(detail="response Content-Type is JSON but body is invalid") from None
            if not isinstance(data, dict):
                raise AdapterBadOutput(detail="response JSON must be an object")
            if data.get("error"):
                raise AdapterError(
                    "provider_error",
                    detail="upstream reported an error",
                    status=502,
                )
            nested_meta = _json_metadata_source(data)
            audio_bytes, had_audio = self._json_audio_bytes(data)
            fmt = "json"
            wav_duration: float | None = None
            if had_audio and audio_bytes is not None:
                fmt, wav_duration = validate_audio_bytes(
                    audio_bytes,
                    max_bytes=self.config.max_bytes,
                    content_type=content_type,
                )
            elif require_audio:
                raise AdapterBadOutput(detail="response JSON did not include audio bytes/url")
            duration = extract_number(data.get("duration_sec", data.get("duration")))
            if duration is None:
                duration = extract_number(nested_meta.get("duration_sec"))
            if duration is None:
                duration = wav_duration
            if require_duration and (duration is None or duration <= 0):
                raise AdapterBadOutput(
                    detail="duration_sec missing and could not be derived from audio",
                )
            if duration is not None and duration <= 0:
                duration = None
            request_id = str(
                data.get("request_id")
                or response.headers.get("x-request-id")
                or data.get("id")
                or f"http-{uuid4().hex[:12]}"
            )
            usage = _parse_usage(data.get("usage"), duration)
            cost_value = data.get("cost_microcredits")
            if type(cost_value) is int and cost_value >= 0:
                cost = cost_value
            else:
                cost = self.config.price.cost(usage)
            words = self._extract_words(data, nested_meta)
            result = {
                "audio": audio_bytes,
                "format": str(data.get("audio_format") or data.get("format") or fmt),
                "duration_sec": duration,
                "request_id": request_id,
                "lufs": extract_number(data.get("lufs", nested_meta.get("lufs"))),
                "true_peak_db": extract_number(
                    data.get("true_peak_db", nested_meta.get("true_peak_db"))
                ),
                "words": words,
                "usage": usage,
                "cost_microcredits": int(cost),
                "model": str(data.get("model") or self.config.model),
                "model_snapshot": str(
                    data.get("model_snapshot")
                    or data.get("snapshot")
                    or self.config.model_snapshot
                ),
                "upstream_provider": data.get("provider"),
                "metadata": nested_meta,
                "json": data,
            }
            return result
        # Binary audio response.
        limit = self.config.max_bytes
        length_header = response.headers.get("content-length")
        if length_header and length_header.isdigit() and int(length_header) > limit:
            raise AdapterOutputTooLarge(detail="audio response exceeds max bytes")
        if len(raw_body) > limit:
            raise AdapterOutputTooLarge(detail="audio response exceeds max bytes")
        if not raw_body:
            raise AdapterBadOutput(detail="audio response was empty")
        fmt, wav_duration = validate_audio_bytes(
            raw_body, max_bytes=self.config.max_bytes, content_type=content_type
        )
        duration = extract_number(response.headers.get("x-audio-duration-sec")) or wav_duration
        if duration is None:
            duration = extract_number(response.headers.get("x-duration-sec"))
        if require_duration and (duration is None or duration <= 0):
            raise AdapterBadOutput(
                detail=(
                    "binary audio response has no duration header and is not WAV; "
                    "return JSON with duration_sec or set X-Audio-Duration-Sec"
                ),
            )
        usage = _parse_usage(None, duration)
        return {
            "audio": raw_body,
            "format": fmt,
            "duration_sec": duration if duration and duration > 0 else None,
            "request_id": str(response.headers.get("x-request-id") or f"http-{uuid4().hex[:12]}"),
            "lufs": extract_number(response.headers.get("x-lufs")),
            "true_peak_db": extract_number(response.headers.get("x-true-peak-db")),
            "words": None,
            "usage": usage,
            "cost_microcredits": self.config.price.cost(usage),
            "model": self.config.model,
            "model_snapshot": self.config.model_snapshot,
            "upstream_provider": None,
            "metadata": {},
            "json": None,
        }

    def _base_metadata(self, parsed: Mapping[str, Any], *, kind: str) -> dict[str, Any]:
        audio = parsed.get("audio")
        digest = hashlib.sha256(audio).hexdigest() if isinstance(audio, (bytes, bytearray)) else None
        metadata: dict[str, Any] = {
            "adapter_mode": "http",
            "real": True,
            "placeholder": False,
            "local": self.local,
            "capability": self.capability,
            "kind": kind,
            "audio_format": parsed.get("format"),
            "sha256": digest,
        }
        if parsed.get("words") is not None:
            metadata["words"] = parsed["words"]
        for key in ("lufs", "true_peak_db"):
            if parsed.get(key) is not None:
                metadata[key] = parsed[key]
        upstream_provider = parsed.get("upstream_provider")
        if upstream_provider is not None:
            metadata["upstream_provider"] = upstream_provider
        nested = parsed.get("metadata")
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                if key not in metadata:
                    metadata[key] = value
        return metadata


class HttpMusicProvider(_HttpAudioBase):
    """HTTP music/SFX provider for local or explicitly allowed remote APIs."""

    def generate(self, request: MusicRequest) -> MusicResult:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "provider": self.config.provider_id,
            "kind": request.kind,
            "prompt": request.prompt,
            "style": request.style,
            "lyrics": request.lyrics,
            "bpm": request.bpm,
            "duration_sec": float(request.duration_sec),
            "instrumental": bool(request.instrumental),
            "language": request.language,
        }
        response = self._post_json(payload)
        parsed = self._parse_audio_response(
            response,
            require_audio=True,
            require_duration=True,
        )
        audio = parsed["audio"]
        assert isinstance(audio, (bytes, bytearray))
        duration = float(parsed["duration_sec"])
        metadata = self._base_metadata(parsed, kind=request.kind)
        metadata["requested_duration_sec"] = float(request.duration_sec)
        metadata["audio_format"] = parsed.get("format")
        return MusicResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=str(parsed["model_snapshot"]),
            request_id=str(parsed["request_id"]),
            duration_sec=duration,
            audio=bytes(audio),
            usage=parsed["usage"],
            cost_microcredits=int(parsed["cost_microcredits"]),
            lufs=parsed.get("lufs"),
            true_peak_db=parsed.get("true_peak_db"),
            metadata=metadata,
        )


class HttpTTSProvider(_HttpAudioBase):
    """OpenAI-compatible or custom-JSON HTTP TTS provider."""

    def synthesize(self, request: TTSRequest) -> TTSResult:
        if self.config.api_style == "openai":
            payload: dict[str, Any] = {
                "model": self.config.model,
                "input": request.text,
                "voice": request.voice_id,
                "language": request.language,
                "response_format": self.config.audio_format,
            }
            if self.config.speed is not None:
                payload["speed"] = self.config.speed
        else:
            payload = {
                "model": self.config.model,
                "provider": self.config.provider_id,
                "text": request.text,
                "voice_id": request.voice_id,
                "language": request.language,
                "speaker": request.speaker,
                "index": request.index,
                "target_duration_sec": request.target_duration_sec,
                "audio_format": self.config.audio_format,
                "speed": self.config.speed,
            }
            if request.seed is not None:
                payload["seed"] = request.seed
        response = self._post_json(payload)
        parsed = self._parse_audio_response(
            response,
            require_audio=True,
            require_duration=True,
        )
        audio = parsed["audio"]
        assert isinstance(audio, (bytes, bytearray))
        duration = float(parsed["duration_sec"])
        metadata = self._base_metadata(parsed, kind="tts")
        metadata["voice_id"] = request.voice_id
        metadata["language"] = request.language
        metadata["speaker"] = request.speaker
        metadata["text"] = request.text
        if request.seed is not None:
            metadata["seed"] = request.seed
        metadata["words"] = parsed.get("words")
        metadata["cues"] = parsed.get("words")
        return TTSResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=str(parsed["model_snapshot"]),
            request_id=str(parsed["request_id"]),
            duration_sec=duration,
            audio=bytes(audio),
            usage=parsed["usage"],
            cost_microcredits=int(parsed["cost_microcredits"]),
            metadata=metadata,
        )


def _voice_metadata(parsed: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for key in (
        "style",
        "description",
        "language",
        "role",
        "speed",
        "pitch",
        "emotion",
        "tags",
        "voice_id",
        "provider",
        "model",
        "request_id",
    ):
        value = data.get(key)
        if value is not None:
            metadata[key] = value
    nested = data.get("metadata")
    if isinstance(nested, Mapping):
        for key, value in nested.items():
            metadata.setdefault(key, value)
    voice = data.get("voice")
    if isinstance(voice, Mapping):
        metadata["voice"] = dict(voice)
    if parsed.get("audio") is not None:
        metadata["audio_sha256"] = hashlib.sha256(parsed["audio"]).hexdigest()
        metadata["audio_format"] = parsed.get("format")
    return metadata


class HttpVoiceDesigner(_HttpAudioBase):
    """Voice design from a natural-language description."""

    def design(self, request: VoiceDesignRequest) -> VoiceDesignResult:
        payload = {
            "model": self.config.model,
            "provider": self.config.provider_id,
            "name": request.name,
            "description": request.description,
            "language": request.language,
            "role": request.role,
            "style": request.style,
        }
        response = self._post_json(payload)
        parsed = self._parse_audio_response(
            response,
            require_audio=False,
            require_duration=False,
        )
        data = parsed.get("json") or {}
        metadata = _voice_metadata(parsed, data)
        metadata.update(
            {
                "adapter_mode": "http",
                "real": True,
                "placeholder": False,
                "local": self.local,
                "fake": False,
                "provider": self.config.provider_id,
                "model": self.config.model,
            }
        )
        if not metadata.get("style"):
            metadata["style"] = request.style or "natural"
        audio = parsed.get("audio")
        return VoiceDesignResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=str(parsed["model_snapshot"]),
            request_id=str(parsed["request_id"]),
            metadata=metadata,
            usage=parsed["usage"],
            cost_microcredits=int(parsed["cost_microcredits"]),
            audio=bytes(audio) if isinstance(audio, (bytes, bytearray)) else None,
        )


class HttpVoiceCloner(_HttpAudioBase):
    """Voice clone against an HTTP endpoint (gated by consent/approval upstream)."""

    def clone(self, request: VoiceCloneRequest) -> VoiceCloneResult:
        if not request.ref_audio_path:
            raise AdapterError(
                "reference_audio_required",
                detail="voice clone requires ref_audio_path",
                status=422,
            )
        ref_path = _resolve_under_root(
            self.config.data_root, request.ref_audio_path, field_name="ref_audio_path"
        )
        if not ref_path.is_file():
            raise AdapterError(
                "reference_audio_missing",
                detail="ref_audio_path does not exist under data_root",
                status=422,
            )
        payload: dict[str, Any] = {
            "model": self.config.model,
            "provider": self.config.provider_id,
            "voice_id": request.voice_id,
            "ref_audio_path": str(request.ref_audio_path),
            "description": request.description,
            "style": request.style,
        }
        if request.ref_text is not None:
            payload["ref_text"] = request.ref_text
        if self.config.clone_inline_ref:
            size = ref_path.stat().st_size
            if size > self.config.max_bytes:
                raise AdapterOutputTooLarge(
                    detail="ref_audio_path exceeds inline upload limit",
                )
            payload["ref_audio_base64"] = base64.b64encode(ref_path.read_bytes()).decode("ascii")
        response = self._post_json(payload)
        parsed = self._parse_audio_response(
            response,
            require_audio=False,
            require_duration=False,
        )
        data = parsed.get("json") or {}
        metadata = _voice_metadata(parsed, data)
        metadata.update(
            {
                "adapter_mode": "http",
                "real": True,
                "placeholder": False,
                "local": self.local,
                "fake": False,
                "cloned": True,
                "voice_id": request.voice_id,
                "reference": str(request.ref_audio_path),
                "provider": self.config.provider_id,
                "model": self.config.model,
            }
        )
        if request.description is not None:
            metadata["description"] = request.description
        if request.style is not None:
            metadata["style"] = request.style
        if request.ref_text is not None:
            metadata["ref_text"] = request.ref_text
        audio = parsed.get("audio")
        return VoiceCloneResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=str(parsed["model_snapshot"]),
            request_id=str(parsed["request_id"]),
            metadata=metadata,
            usage=parsed["usage"],
            cost_microcredits=int(parsed["cost_microcredits"]),
            audio=bytes(audio) if isinstance(audio, (bytes, bytearray)) else None,
        )


__all__ = [
    "HttpAdapterConfig",
    "HttpMusicProvider",
    "HttpTTSProvider",
    "HttpVoiceCloner",
    "HttpVoiceDesigner",
    "extension_for_format",
    "is_local_endpoint",
    "load_http_config",
]
