"""Local Strata LLM provider (OpenAI-compatible engine / host server).

Strata-compatible local servers expose an OpenAI-compatible inference API on
local listeners.  The default endpoint is loopback
``http://127.0.0.1:8080/v1`` and can be overridden with
``TELA_STRATA_BASE_URL`` (the URL is required for non-loopback/LAN hosts
because plaintext HTTP sends the key/content over the network):

* a host-server "local share" API authenticated with ``serving.apiKey`` from
  a state file configured via ``TELA_STRATA_STATE_FILE``;
* a loaded engine instance authenticated with ``api_key`` from the newest
  ``native-instances/*.json`` file (the key rotates on model reload) when
  ``TELA_STRATA_INSTANCE_DIR`` / ``TELA_STRATA_INSTANCE_FILE`` is set.

Both speak ``GET /v1/models`` and ``POST /v1/chat/completions`` (and the
engine also answers Anthropic ``POST /v1/messages``); this module uses the
OpenAI-compatible surface because that is what Tela's provider layer already
speaks.  The provider is marked ``local`` for loopback and private/LAN hosts
so ``local_only`` / egress gates behave like local Ollama.

Configuration (all optional; any one enables auto-registration at startup):

* endpoint — ``TELA_STRATA_BASE_URL`` (aliases ``TELA_STRATA_PROVIDER_URL``,
  ``TELA_PROVIDER_STRATA_BASE_URL``, ``TELA_STRATA_URL``); defaults to
  loopback ``http://127.0.0.1:8080/v1`` (override for your local server);
  non-loopback/LAN hosts require an explicit URL (plaintext HTTP is not
  enabled by default), or the port of the newest instance file when
  ``TELA_STRATA_INSTANCE_DIR`` / ``TELA_STRATA_INSTANCE_FILE`` is set;
* credential — resolved per request (so key rotation needs no restart), in
  order: ``TELA_STRATA_API_KEY`` env / ``secret_ref`` file under the Tela
  secrets root, ``TELA_STRATA_API_KEY_FILE`` (plain text or JSON instance /
  state file), ``TELA_STRATA_STATE_FILE`` (``serving.apiKey``),
  ``TELA_STRATA_INSTANCE_FILE`` / ``TELA_STRATA_INSTANCE_DIR`` (newest
  native instance JSON ``api_key``); the value is never logged or returned;
* models — ``TELA_STRATA_MODELS`` allowlist, ``TELA_STRATA_VISION_MODELS``
  override (otherwise vision is detected from ``/v1/models`` metadata);
* client — ``TELA_STRATA_PROBE_TIMEOUT`` (3s), ``TELA_STRATA_TIMEOUT``
  (60s), ``TELA_STRATA_RETRIES`` (0), ``TELA_STRATA_RETRY_BACKOFF`` (0.5s),
  ``TELA_STRATA_THINK`` (optional bool; sends
  ``chat_template_kwargs.enable_thinking`` to disable/enable reasoning).
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

import httpx

from ._http import is_local_host
from .base import ProviderError, ProviderNotConfigured
from .ollama import parse_bool
from .openai_compatible import OpenAICompatibleProvider
from .secrets import SecretRef

# Loopback default for a local Strata-compatible server; override with TELA_STRATA_BASE_URL.
DEFAULT_STRATA_BASE_URL = "http://127.0.0.1:8080/v1"
DEFAULT_STRATA_API_KEY_ENV = "TELA_STRATA_API_KEY"
DEFAULT_PROVIDER_ID = "strata"

STRATA_URL_ENVS = (
    "TELA_STRATA_BASE_URL",
    "TELA_STRATA_PROVIDER_URL",
    "TELA_PROVIDER_STRATA_BASE_URL",
    "TELA_STRATA_URL",
)
STRATA_KEY_SOURCE_ENVS = (
    "TELA_STRATA_API_KEY",
    "TELA_STRATA_API_KEY_FILE",
    "TELA_STRATA_STATE_FILE",
    "TELA_STRATA_INSTANCE_DIR",
    "TELA_STRATA_INSTANCES_DIR",
    "TELA_STRATA_INSTANCE_FILE",
)
STRATA_MODEL_ENVS = ("TELA_STRATA_MODELS", "TELA_STRATA_VISION_MODELS")
STRATA_THINK_ENV = "TELA_STRATA_THINK"
SECRET_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_MAX_CONFIG_FILE_BYTES = 1 << 20
_MAX_DIR_FILES = 64


def is_lan_or_loopback_host(host: Any) -> bool:
    """True for loopback, private LAN and link-local hosts; false for public."""

    return is_local_host(host)


def normalize_strata_base_url(raw: Any) -> str:
    """Validate a Strata base URL and map bind-any hosts to loopback."""

    if not isinstance(raw, str) or not raw.strip():
        raise ProviderError("empty strata url")
    text = raw.strip()
    if "://" not in text:
        text = "http://" + text
    try:
        url = httpx.URL(text)
    except (TypeError, ValueError):
        raise ProviderError("invalid strata url") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ProviderError("invalid strata url")
    host = (url.host or "").strip("[]").lower()
    if host in ("0.0.0.0", "::", "*"):
        url = url.copy_with(host="127.0.0.1")
    return str(url).rstrip("/")


def _v1_base(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def _comma_list(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        items = raw
    elif isinstance(raw, str):
        items = raw.split(",")
    else:
        return []
    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def _clean_secret(value: Any) -> str:
    if not isinstance(value, str):
        raise ProviderNotConfigured("missing or invalid Strata API key")
    text = value.strip()
    if (
        not text
        or len(text) > 4096
        or not text.isascii()
        or not text.isprintable()
    ):
        raise ProviderNotConfigured("missing or invalid Strata API key")
    return text


def _read_text(path: str | os.PathLike[str]) -> str | None:
    try:
        candidate = Path(path).expanduser()
        if not candidate.is_file() or candidate.stat().st_size > _MAX_CONFIG_FILE_BYTES:
            return None
        return candidate.read_text(encoding="utf8")
    except (OSError, RuntimeError, UnicodeError):
        return None


def _load_json(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _key_from_document(data: dict[str, Any]) -> str | None:
    """Extract a key from an instance JSON or state.json document."""

    direct = data.get("api_key")
    if isinstance(direct, str) and direct.strip():
        return direct
    serving = data.get("serving")
    if isinstance(serving, dict):
        nested = serving.get("apiKey")
        if isinstance(nested, str) and nested.strip():
            return nested
    return None


def _read_key_file(path: str | os.PathLike[str]) -> str:
    text = _read_text(path)
    if text is None:
        raise ProviderNotConfigured("missing or invalid Strata API key")
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict):
            key = _key_from_document(data)
            if key is None:
                raise ProviderNotConfigured("missing or invalid Strata API key")
            return _clean_secret(key)
    return _clean_secret(text)


def _instance_document(path: str | os.PathLike[str]) -> tuple[int, str]:
    data = _load_json(path)
    if data is None:
        raise ProviderNotConfigured("invalid Strata instance config")
    port = data.get("port")
    key = data.get("api_key")
    if (
        type(port) is not int
        or not 1 <= port <= 65535
        or not isinstance(key, str)
        or not key.strip()
    ):
        raise ProviderNotConfigured("invalid Strata instance config")
    return port, _clean_secret(key)


class StrataKeyRef:
    """Resolve the Strata API key on every request without exposing it.

    Files are re-read on each call so an engine restart (new ``api_key`` in
    the newest ``native-instances/*.json``) keeps working without restarting
    Tela.  Every failure raises a generic :class:`ProviderNotConfigured`
    message; the key never appears in errors, repr or logs.
    """

    def __init__(
        self,
        *,
        api_key_env: str = DEFAULT_STRATA_API_KEY_ENV,
        api_key_file: str | None = None,
        state_file: str | None = None,
        instance_file: str | None = None,
        instance_dir: str | None = None,
        secret_root: Path | None = None,
    ):
        if not SECRET_NAME_PATTERN.match(api_key_env or ""):
            raise ProviderError("invalid TELA_STRATA_API_KEY_ENV")
        self.api_key_env = api_key_env
        self.api_key_file = api_key_file
        self.state_file = state_file
        self.instance_file = instance_file
        self.instance_dir = instance_dir
        self._secret = (
            SecretRef(api_key_env, secret_root)
            if secret_root is not None
            else SecretRef(api_key_env)
        )

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return f"StrataKeyRef(source={self.describe()})"

    def describe(self) -> str:
        """Return a non-secret description of the configured key source."""

        try:
            self._secret.resolve()
        except ProviderNotConfigured:
            pass
        else:
            if (os.getenv(self.api_key_env) or "").strip():
                return f"env:{self.api_key_env}"
            return f"secret:{self.api_key_env}"
        if self.api_key_file:
            return "file:TELA_STRATA_API_KEY_FILE"
        if self.state_file:
            return "file:TELA_STRATA_STATE_FILE"
        if self.instance_file:
            return "file:TELA_STRATA_INSTANCE_FILE"
        if self.instance_dir:
            return "dir:TELA_STRATA_INSTANCE_DIR"
        return f"secret:{self.api_key_env}"

    def resolve(self) -> str:
        try:
            return _clean_secret(self._secret.resolve())
        except ProviderNotConfigured:
            pass
        if self.api_key_file:
            return _read_key_file(self.api_key_file)
        if self.state_file:
            data = _load_json(self.state_file)
            key = _key_from_document(data) if data is not None else None
            if key is None:
                raise ProviderNotConfigured("missing or invalid Strata API key")
            return _clean_secret(key)
        if self.instance_file:
            return _instance_document(self.instance_file)[1]
        if self.instance_dir:
            return self._newest_instance()[1]
        raise ProviderNotConfigured(
            "missing Strata API key (set TELA_STRATA_API_KEY, TELA_STRATA_API_KEY_FILE, "
            "TELA_STRATA_STATE_FILE or TELA_STRATA_INSTANCE_DIR)"
        )

    def instance_port(self) -> int | None:
        """Return the port of the configured instance file/dir, if any."""

        if self.instance_file:
            return _instance_document(self.instance_file)[0]
        if self.instance_dir:
            return self._newest_instance()[0]
        return None

    def _newest_instance(self) -> tuple[int, str]:
        try:
            root = Path(self.instance_dir).expanduser()
            entries = list(root.glob("*.json"))
            entries = sorted(
                entries,
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )[:_MAX_DIR_FILES]
        except (OSError, RuntimeError, TypeError):
            raise ProviderNotConfigured("missing or invalid Strata API key") from None
        for entry in entries:
            try:
                return _instance_document(entry)
            except ProviderNotConfigured:
                continue
        raise ProviderNotConfigured("missing or invalid Strata API key")


def _bounded_float(
    name: str, default: float, *, minimum: float, maximum: float
) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        raise ProviderError(f"{name} must be a number") from None
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ProviderError(f"{name} is out of range")
    return value


def _bounded_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ProviderError(f"{name} must be an integer") from None
    if not minimum <= value <= maximum:
        raise ProviderError(f"{name} is out of range")
    return value


def _env_value(name: str) -> str | None:
    value = os.getenv(name)
    return value.strip() if value is not None and value.strip() else None


def _first_env(names: tuple[str, ...]) -> tuple[str | None, str | None]:
    for name in names:
        value = _env_value(name)
        if value:
            return name, value
    return None, None


def strata_configured() -> tuple[bool, str | None]:
    """Return ``(configured, source)`` for the Strata auto-registration."""

    for name in (
        *STRATA_URL_ENVS,
        *STRATA_KEY_SOURCE_ENVS,
        "TELA_STRATA_API_KEY_ENV",
        *STRATA_MODEL_ENVS,
        STRATA_THINK_ENV,
    ):
        if _env_value(name):
            return True, f"env:{name}"
    return False, None


def read_strata_env() -> dict[str, Any]:
    """Read and validate the ``TELA_STRATA_*`` provider configuration."""

    _, raw_url = _first_env(STRATA_URL_ENVS)
    api_key_env = _env_value("TELA_STRATA_API_KEY_ENV") or DEFAULT_STRATA_API_KEY_ENV
    key_ref = StrataKeyRef(
        api_key_env=api_key_env,
        api_key_file=_env_value("TELA_STRATA_API_KEY_FILE"),
        state_file=_env_value("TELA_STRATA_STATE_FILE"),
        instance_file=_env_value("TELA_STRATA_INSTANCE_FILE"),
        instance_dir=_env_value("TELA_STRATA_INSTANCE_DIR")
        or _env_value("TELA_STRATA_INSTANCES_DIR"),
    )
    if raw_url:
        base_url = normalize_strata_base_url(raw_url)
    else:
        try:
            port = key_ref.instance_port()
        except ProviderNotConfigured:
            port = None
        base_url = normalize_strata_base_url(
            f"http://127.0.0.1:{port}" if port else DEFAULT_STRATA_BASE_URL
        )
    return {
        "base_url": base_url,
        "api_key": key_ref,
        "models": _comma_list(os.getenv("TELA_STRATA_MODELS") or ""),
        "vision_models": _comma_list(os.getenv("TELA_STRATA_VISION_MODELS") or ""),
        "timeout": _bounded_float(
            "TELA_STRATA_TIMEOUT", 60.0, minimum=0.1, maximum=3600.0
        ),
        "retries": _bounded_int("TELA_STRATA_RETRIES", 0, minimum=0, maximum=10),
        "retry_backoff": _bounded_float(
            "TELA_STRATA_RETRY_BACKOFF", 0.5, minimum=0.0, maximum=60.0
        ),
        "probe_timeout": _bounded_float(
            "TELA_STRATA_PROBE_TIMEOUT", 3.0, minimum=0.1, maximum=30.0
        ),
        "think": (
            parse_bool(os.getenv(STRATA_THINK_ENV), field=STRATA_THINK_ENV)
            if (os.getenv(STRATA_THINK_ENV) or "").strip()
            else None
        ),
    }


def _marker_has_vision(value: Any) -> bool:
    if isinstance(value, dict):
        if value.get("vision") is True:
            return True
        for key in ("input", "input_modalities", "capabilities", "modalities"):
            if key in value and _marker_has_vision(value[key]):
                return True
        return False
    if isinstance(value, (list, tuple, set)):
        return any(
            isinstance(item, str)
            and item.strip().lower() in ("image", "images", "vision")
            for item in value
        )
    if isinstance(value, str):
        return value.strip().lower() in ("image", "images", "vision")
    return False


def _model_vision(item: dict[str, Any]) -> bool:
    architecture = item.get("architecture")
    if isinstance(architecture, dict):
        for key in ("input_modalities", "modalities"):
            if _marker_has_vision(architecture.get(key)):
                return True
    for key in ("input_modalities", "capabilities", "modalities"):
        if _marker_has_vision(item.get(key)):
            return True
    meta = item.get("meta")
    if isinstance(meta, dict):
        for key in ("capabilities", "input_modalities", "modalities"):
            if _marker_has_vision(meta.get(key)):
                return True
    name = str(item.get("id") or "").lower()
    return "vl" in name or "vision" in name


def probe_strata_models(
    base_url: str, key_ref: StrataKeyRef, *, transport=None, timeout: float = 3.0
) -> list[dict[str, Any]]:
    """GET ``/v1/models`` on Strata and return id/vision pairs."""

    url = _v1_base(base_url) + "/models"
    try:
        token = key_ref.resolve()
    except ProviderNotConfigured as exc:
        raise ProviderError(str(exc)) from None
    try:
        with httpx.Client(transport=transport, timeout=timeout, trust_env=False) as client:
            response = client.get(url, headers={"Authorization": "Bearer " + token})
    except (httpx.TimeoutException, TimeoutError):
        raise ProviderError("strata probe timed out") from None
    except httpx.HTTPError:
        raise ProviderError("strata unreachable") from None
    if not response.is_success:
        raise ProviderError(f"strata HTTP {response.status_code}")
    try:
        payload = response.json()
        items = payload["data"]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("invalid strata model list") from None
    if not isinstance(items, list):
        raise ProviderError("invalid strata model list")
    found: dict[str, bool] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        name = model_id.strip()
        found[name] = found.get(name, False) or _model_vision(item)
    return [{"id": name, "vision": found[name]} for name in sorted(found)]


class StrataProvider(OpenAICompatibleProvider):
    """Local Strata provider (OpenAI-compatible, local/private hosts)."""

    def __init__(
        self,
        models,
        *,
        base_url=DEFAULT_STRATA_BASE_URL,
        api_key_ref,
        provider_id=DEFAULT_PROVIDER_ID,
        vision_models=(),
        timeout=60,
        retries=0,
        retry_backoff=0.5,
        think=None,
        transport=None,
    ):
        url = normalize_strata_base_url(base_url)
        super().__init__(
            models,
            base_url=url,
            api_key_ref=api_key_ref,
            provider_id=provider_id,
            vision_models=vision_models,
            timeout=timeout,
            retries=retries,
            retry_backoff=retry_backoff,
            transport=transport,
        )
        self.local = is_lan_or_loopback_host(self.url.host)
        self.think = (
            parse_bool(think, field="strata think") if think is not None else None
        )

    def _apply_extra(self, payload, extra):
        unknown = set(extra) - {"think"}
        if unknown:
            raise ProviderError(
                "unsupported Strata chat option(s): " + ", ".join(sorted(unknown))
            )
        think = extra["think"] if "think" in extra else self.think
        if think is not None:
            think = parse_bool(think, field="strata think")
            if think is not None:
                payload["chat_template_kwargs"] = {"enable_thinking": think}

    def parse(self, data):
        text, usage, metadata = super().parse(data)
        meta = dict(metadata or {})
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            message = None
        reasoning = (
            message.get("reasoning_content") if isinstance(message, dict) else None
        )
        if isinstance(reasoning, str) and reasoning:
            meta["thinking_present"] = True
            meta["thinking_chars"] = len(reasoning)
        return text, usage, meta


def build_strata_provider(
    *,
    models=None,
    vision_models=None,
    provider_id: str = DEFAULT_PROVIDER_ID,
    timeout: float | None = None,
    transport=None,
    config: dict[str, Any] | None = None,
) -> StrataProvider:
    """Build a provider from ``TELA_STRATA_*`` env (shared by callers)."""

    cfg = config if config is not None else read_strata_env()
    model_list = list(models) if models else list(cfg.get("models") or [])
    if not model_list:
        raise ProviderError("Strata models are required")
    if vision_models is None:
        vision_list = []
    else:
        vision_list = [name for name in vision_models if name in model_list]
    return StrataProvider(
        model_list,
        base_url=cfg["base_url"],
        api_key_ref=cfg["api_key"],
        provider_id=provider_id,
        vision_models=vision_list,
        timeout=cfg["timeout"] if timeout is None else timeout,
        retries=cfg["retries"],
        retry_backoff=cfg["retry_backoff"],
        think=cfg.get("think"),
        transport=transport,
    )


__all__ = [
    "DEFAULT_PROVIDER_ID",
    "DEFAULT_STRATA_API_KEY_ENV",
    "DEFAULT_STRATA_BASE_URL",
    "STRATA_KEY_SOURCE_ENVS",
    "STRATA_MODEL_ENVS",
    "STRATA_THINK_ENV",
    "STRATA_URL_ENVS",
    "StrataKeyRef",
    "StrataProvider",
    "build_strata_provider",
    "is_lan_or_loopback_host",
    "normalize_strata_base_url",
    "probe_strata_models",
    "read_strata_env",
    "strata_configured",
]
