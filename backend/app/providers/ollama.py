"""Ollama provider with ``think`` / ``options`` pass-through.

Ollama's ``/api/chat`` accepts two important generation controls that the
generic HTTP provider cannot infer:

* ``think: bool`` — enables/disables thinking mode on reasoning models
  (``qwen3.5:27b`` took 240 s with thinking enabled vs 22 s with
  ``think=false`` on gpu-host);
* ``options: {temperature, num_ctx, num_predict, ...}`` — the model-level
  sampler / context options.

Both can be configured on the provider (defaults) and overridden per call via
``chat(..., think=..., options=...)``.  The env helpers below let the
auto-registration, VLM runner and translation adapters share the same parsing.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
from collections.abc import Mapping
from typing import Any

import httpx

from ._http import HttpProvider
from .base import ModelNotAllowed, ProviderError, Usage

_OPTION_ENV_KEYS: tuple[tuple[str, str], ...] = (
    ("TEMPERATURE", "temperature"),
    ("TOP_P", "top_p"),
    ("TOP_K", "top_k"),
    ("NUM_CTX", "num_ctx"),
    ("NUM_PREDICT", "num_predict"),
    ("SEED", "seed"),
    ("REPEAT_PENALTY", "repeat_penalty"),
    ("PRESENCE_PENALTY", "presence_penalty"),
    ("FREQUENCY_PENALTY", "frequency_penalty"),
)
_INTEGER_OPTIONS = frozenset({"top_k", "num_ctx", "num_predict", "seed"})
_NUMBER_OPTIONS = frozenset(
    {
        "temperature",
        "top_p",
        "repeat_penalty",
        "presence_penalty",
        "frequency_penalty",
    }
)


def parse_bool(value: Any, *, field: str = "value") -> bool | None:
    """Parse an optional boolean (bool or common env spellings)."""

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise ProviderError(f"invalid {field}")


def normalize_ollama_base_url(raw: Any) -> str:
    """Validate an Ollama base URL and map bind-any hosts to loopback.

    ``OLLAMA_HOST=0.0.0.0:11434`` / ``[::]:11434`` is a server *bind* address
    commonly present on hosts running Ollama; clients must connect through
    loopback instead.  Mapping it also keeps the provider marked ``local`` so
    cloud-tag filtering and local_only policies stay correct.
    """

    if not isinstance(raw, str) or not raw.strip():
        raise ProviderError("empty ollama url")
    text = raw.strip()
    if "://" not in text:
        text = "http://" + text
    try:
        url = httpx.URL(text)
    except (TypeError, ValueError):
        raise ProviderError("invalid ollama url") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ProviderError("invalid ollama url")
    host = (url.host or "").strip("[]").lower()
    if host in ("0.0.0.0", "::", "*"):
        url = url.copy_with(host="127.0.0.1")
    return str(url).rstrip("/")


def is_loopback_host(host: Any) -> bool:
    """True for loopback (and unspecified) hosts; never for LAN/public hosts."""

    text = str(host or "").strip("[]").lower()
    if not text:
        return False
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(address.is_loopback or address.is_unspecified)


def normalize_ollama_think(value: Any) -> bool | None:
    return parse_bool(value, field="ollama think")


def _number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderError(f"invalid ollama option {name}")
    number = float(value)
    if not math.isfinite(number):
        raise ProviderError(f"invalid ollama option {name}")
    return number


def _integer(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProviderError(f"invalid ollama option {name}")
    return int(value)


def normalize_ollama_options(value: Any) -> dict[str, Any] | None:
    """Validate Ollama ``options`` before they are sent upstream.

    Known sampler options get range checks; unknown scalar/list-of-string
    options are passed through so newer Ollama options keep working.  Secrets
    are never included in the error message.
    """

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ProviderError("invalid ollama options")
    if len(value) > 32:
        raise ProviderError("invalid ollama options")
    cleaned: dict[str, Any] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key or len(key) > 64:
            raise ProviderError("invalid ollama options")
        if raw is None:
            continue
        if key == "stop":
            if isinstance(raw, str):
                if len(raw) > 512:
                    raise ProviderError("invalid ollama option stop")
                cleaned[key] = raw
            elif (
                isinstance(raw, list)
                and len(raw) <= 16
                and all(isinstance(item, str) and len(item) <= 512 for item in raw)
            ):
                cleaned[key] = list(raw)
            else:
                raise ProviderError("invalid ollama option stop")
            continue
        if key in _INTEGER_OPTIONS:
            number = _integer(key, raw)
            if key == "num_predict" and number < -1:
                raise ProviderError("invalid ollama option num_predict")
            if key in ("num_ctx", "top_k") and number < 0:
                raise ProviderError(f"invalid ollama option {key}")
            cleaned[key] = number
            continue
        if key in _NUMBER_OPTIONS:
            number = _number(key, raw)
            if key == "temperature" and not 0.0 <= number <= 2.0:
                raise ProviderError("invalid ollama option temperature")
            if key == "top_p" and not 0.0 <= number <= 1.0:
                raise ProviderError("invalid ollama option top_p")
            if key == "repeat_penalty" and number <= 0:
                raise ProviderError("invalid ollama option repeat_penalty")
            if key in ("presence_penalty", "frequency_penalty") and not -2.0 <= number <= 2.0:
                raise ProviderError(f"invalid ollama option {key}")
            cleaned[key] = number
            continue
        if isinstance(raw, bool):
            cleaned[key] = raw
        elif isinstance(raw, (int, float)):
            if isinstance(raw, float) and not math.isfinite(raw):
                raise ProviderError(f"invalid ollama option {key}")
            cleaned[key] = raw
        elif isinstance(raw, str):
            if len(raw) > 1024:
                raise ProviderError(f"invalid ollama option {key}")
            cleaned[key] = raw
        elif (
            isinstance(raw, list)
            and len(raw) <= 32
            and all(isinstance(item, str) and len(item) <= 512 for item in raw)
        ):
            cleaned[key] = list(raw)
        else:
            raise ProviderError(f"invalid ollama option {key}")
    return cleaned or None


def read_ollama_env(
    prefix: str = "TELA_OLLAMA",
    *,
    fallback_prefix: str | None = None,
    defaults: Mapping[str, Any] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Read ``think``/``options``/timeout/retries for an Ollama caller.

    ``fallback_prefix`` is read first (e.g. shared ``TELA_OLLAMA_*``) and the
    caller-specific ``prefix`` (e.g. ``TELA_VLM_*`` / ``TELA_TRANSLATION_*``)
    overrides it.
    """

    sources = [p for p in (fallback_prefix, prefix) if p]
    think: bool | None = None
    options: dict[str, Any] = dict(defaults or {})
    effective_timeout = float(timeout)
    retries = 0
    retry_backoff = 0.5
    for source in sources:
        raw_think = os.getenv(f"{source}_THINK")
        if raw_think is not None and raw_think.strip():
            think = parse_bool(raw_think, field=f"{source}_THINK")
        raw_options = os.getenv(f"{source}_OPTIONS")
        if raw_options is not None and raw_options.strip():
            try:
                parsed = json.loads(raw_options)
            except ValueError:
                raise ProviderError(f"invalid {source}_OPTIONS JSON") from None
            if not isinstance(parsed, dict):
                raise ProviderError(f"invalid {source}_OPTIONS JSON")
            options.update(parsed)
        for env_key, option_key in _OPTION_ENV_KEYS:
            raw = os.getenv(f"{source}_{env_key}")
            if raw is None or not raw.strip():
                continue
            text = raw.strip()
            try:
                if option_key in _INTEGER_OPTIONS:
                    options[option_key] = int(text)
                else:
                    options[option_key] = float(text)
            except ValueError:
                raise ProviderError(f"{source}_{env_key} must be a number") from None
        raw_timeout = os.getenv(f"{source}_TIMEOUT")
        if raw_timeout is not None and raw_timeout.strip():
            try:
                value = float(raw_timeout.strip())
            except ValueError:
                raise ProviderError(f"{source}_TIMEOUT must be a number") from None
            if not math.isfinite(value) or not 0.1 <= value <= 3600:
                raise ProviderError(f"{source}_TIMEOUT is out of range")
            effective_timeout = value
        raw_retries = os.getenv(f"{source}_RETRIES")
        if raw_retries is not None and raw_retries.strip():
            try:
                value = int(raw_retries.strip())
            except ValueError:
                raise ProviderError(f"{source}_RETRIES must be an integer") from None
            if not 0 <= value <= 10:
                raise ProviderError(f"{source}_RETRIES is out of range")
            retries = value
        raw_backoff = os.getenv(f"{source}_RETRY_BACKOFF")
        if raw_backoff is not None and raw_backoff.strip():
            try:
                value = float(raw_backoff.strip())
            except ValueError:
                raise ProviderError(f"{source}_RETRY_BACKOFF must be a number") from None
            if not math.isfinite(value) or not 0.0 <= value <= 60.0:
                raise ProviderError(f"{source}_RETRY_BACKOFF is out of range")
            retry_backoff = value
    return {
        "think": think,
        "options": normalize_ollama_options(options) if options else None,
        "timeout": effective_timeout,
        "retries": retries,
        "retry_backoff": retry_backoff,
    }


class OllamaProvider(HttpProvider):
    models_path = "/api/tags"
    chat_path = "/api/chat"
    list_key = "models"
    model_key = "name"

    def __init__(
        self,
        models,
        *,
        base_url="http://127.0.0.1:11434",
        provider_id="ollama",
        keep_alive="5m",
        think=None,
        options=None,
        vision_models=(),
        timeout=60,
        retries=0,
        retry_backoff=0.5,
        transport=None,
    ):
        base_url = normalize_ollama_base_url(base_url)
        super().__init__(
            provider_id,
            models,
            base_url,
            timeout=timeout,
            transport=transport,
            vision_models=vision_models,
            retries=retries,
            retry_backoff=retry_backoff,
        )
        self.local = is_loopback_host(self.url.host)
        self.keep_alive = keep_alive
        self.think = normalize_ollama_think(think)
        self.options = normalize_ollama_options(options)

    def capabilities(self, model):
        # Loopback Ollama may proxy explicit cloud tags. Never treat these as local.
        if self.local and model.lower().endswith(("-cloud", ":cloud")):
            raise ModelNotAllowed(model)
        return super().capabilities(model)

    def prepare(self, payload, fmt, images):
        payload["keep_alive"] = self.keep_alive
        if images:
            payload["messages"][-1]["images"] = [encoded for _, encoded in images]
        if fmt:
            if fmt.get("type") == "json_schema":
                fmt = fmt["json_schema"]["schema"]
            elif fmt.get("type") == "json_object":
                fmt = "json"
            payload["format"] = fmt

    def _apply_extra(self, payload, extra):
        unknown = set(extra) - {"think", "options"}
        if unknown:
            raise ProviderError(
                "unsupported ollama chat option(s): " + ", ".join(sorted(unknown))
            )
        think = extra["think"] if "think" in extra else self.think
        if think is not None:
            think = normalize_ollama_think(think)
            if think is not None:
                payload["think"] = think
        options = self.options
        if "options" in extra:
            override = normalize_ollama_options(extra["options"]) or {}
            merged = dict(self.options or {})
            merged.update(override)
            options = normalize_ollama_options(merged)
        if options:
            payload["options"] = dict(options)

    def parse(self, data):
        message = data["message"]
        thinking = message.get("thinking") if isinstance(message, dict) else None
        metadata = {"done_reason": data.get("done_reason")}
        if thinking:
            metadata["thinking_present"] = True
            metadata["thinking_chars"] = len(thinking) if isinstance(thinking, str) else 0
        return (
            message["content"],
            Usage(data.get("prompt_eval_count", 0), data.get("eval_count", 0)),
            metadata,
        )
