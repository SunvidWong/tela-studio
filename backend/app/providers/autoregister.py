"""Env/config driven provider discovery for app startup.

``ProviderRuntime`` only registers ``FakeProvider`` by default.  At startup the
runtime calls :func:`discover_providers` which probes the configured local
Ollama host and the configured online OpenAI-compatible providers, then
registers the reachable ones.  Every attempt is recorded as a structured
entry (``ok`` / ``error`` / ``models`` / ``source``) so ``GET /providers`` can
show what happened; failures never raise and never include credentials.

Configuration (all optional; when none is set the startup probe is a no-op):

* Ollama — ``OLLAMA_HOST`` or ``TELA_OLLAMA_URL`` (default
  ``http://127.0.0.1:11434`` when ``TELA_OLLAMA_MODELS`` or
  ``TELA_PROVIDER_AUTOREGISTER=1`` is set); optional model allowlist
  ``TELA_OLLAMA_MODELS``, ``TELA_OLLAMA_VISION_MODELS``, probe timeout
  ``TELA_OLLAMA_PROBE_TIMEOUT`` and the shared ``TELA_OLLAMA_THINK`` /
  ``TELA_OLLAMA_OPTIONS`` / ``TELA_OLLAMA_TIMEOUT`` / ``TELA_OLLAMA_RETRIES``
  client settings.
* Online — ``TELA_ONLINE_PROVIDERS`` JSON (list or mapping of provider specs:
  ``id``/``base_url``/``models``/``vision_models``/``api_key_env``/``timeout``)
  or the single-provider ``TELA_OPENAI_COMPATIBLE_BASE_URL`` +
  ``TELA_OPENAI_COMPATIBLE_MODELS`` (+ ``_API_KEY_ENV`` / ``_PROVIDER_ID`` /
  ``_VISION_MODELS`` / ``_TIMEOUT``) shorthand.
* Strata — local Strata-compatible LLM endpoint: ``TELA_STRATA_BASE_URL`` (aliases
  ``TELA_STRATA_PROVIDER_URL`` / ``TELA_PROVIDER_STRATA_BASE_URL`` /
  ``TELA_STRATA_URL``; default loopback endpoint
  ``http://127.0.0.1:8080/v1`` (configurable), non-loopback/LAN hosts require an explicit
  URL, or the newest ``native-instances/*.json`` port when an instance
  dir/file is configured),
  model ids discovered from ``/v1/models`` unless ``TELA_STRATA_MODELS`` is
  set; credential from
  ``TELA_STRATA_API_KEY`` / ``TELA_STRATA_API_KEY_FILE`` /
  ``TELA_STRATA_STATE_FILE`` (``serving.apiKey``) /
  ``TELA_STRATA_INSTANCE_DIR`` (newest instance ``api_key``), model allowlist
  ``TELA_STRATA_MODELS``, vision override ``TELA_STRATA_VISION_MODELS`` and
  ``TELA_STRATA_PROBE_TIMEOUT`` / ``_TIMEOUT`` / ``_RETRIES`` /
  ``_RETRY_BACKOFF``.  Registered as a local ``StrataProvider``.
* ``TELA_PROVIDER_AUTOREGISTER=off`` disables all startup probing.
"""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import httpx

from .base import ModelProvider, ProviderError
from .ollama import (
    OllamaProvider,
    is_loopback_host,
    normalize_ollama_base_url,
    parse_bool,
    read_ollama_env,
)
from .openai_compatible import OpenAICompatibleProvider
from .secrets import SecretRef
from .strata import (
    StrataProvider,
    probe_strata_models,
    read_strata_env,
    strata_configured,
)

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
AUTOREGISTER_ENV = "TELA_PROVIDER_AUTOREGISTER"
PROVIDER_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
SECRET_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
RESERVED_PROVIDER_IDS = frozenset({"fake"})
_DEFAULT_PROBE_TIMEOUT = 3.0
_DEFAULT_ONLINE_TIMEOUT = 30.0


def _now() -> str:
    return datetime.now(UTC).isoformat()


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


def _bounded_float(
    value: Any, *, field: str, default: float, minimum: float, maximum: float
) -> float:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ProviderError(f"{field} must be a number") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise ProviderError(f"{field} must be a finite number")
    if not minimum <= number <= maximum:
        raise ProviderError(f"{field} is out of range")
    return number


def _normalize_base_url(raw: Any, *, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ProviderError(f"{field} is required")
    text = raw.strip()
    if "://" not in text:
        text = "http://" + text
    try:
        url = httpx.URL(text)
    except (TypeError, ValueError):
        raise ProviderError(f"invalid {field}") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ProviderError(f"invalid {field}")
    return str(url).rstrip("/")


def _is_cloud_tag(name: str) -> bool:
    return name.lower().endswith(("-cloud", ":cloud"))


def _entry(
    *,
    provider_id: str,
    kind: str,
    source: str,
    started: float,
    ok: bool = False,
    registered: bool = False,
    models: list[str] | None = None,
    error: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": provider_id,
        "kind": kind,
        "source": source,
        "configured": True,
        "registered": registered,
        "ok": ok,
        "models": list(models or []),
        "error": error,
        "duration_ms": round((time.monotonic() - started) * 1000, 3),
        "checked_at": _now(),
    }
    entry.update(extra)
    return entry


def _probe_ollama_models(base_url: str, *, transport, timeout: float) -> list[str]:
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with httpx.Client(transport=transport, timeout=timeout, trust_env=False) as client:
            response = client.get(url)
    except (httpx.TimeoutException, TimeoutError):
        raise ProviderError("ollama probe timed out") from None
    except httpx.HTTPError:
        raise ProviderError("ollama unreachable") from None
    if not response.is_success:
        raise ProviderError(f"ollama HTTP {response.status_code}")
    try:
        data = response.json()
        items = data["models"]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("invalid ollama model list") from None
    if not isinstance(items, list):
        raise ProviderError("invalid ollama model list")
    names = {
        item["name"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
    }
    return sorted(names)


def _ollama_configured() -> tuple[bool, str | None]:
    """Return ``(configured, source)`` for the Ollama auto-registration."""

    raw_mode = os.getenv(AUTOREGISTER_ENV)
    mode = None
    if raw_mode is not None and raw_mode.strip():
        mode = parse_bool(raw_mode, field=AUTOREGISTER_ENV)
    if mode is False:
        return False, None
    for env_name in ("TELA_OLLAMA_URL", "OLLAMA_HOST", "TELA_OLLAMA_MODELS"):
        if (os.getenv(env_name) or "").strip():
            return True, f"env:{env_name}"
    if mode is True:
        return True, f"env:{AUTOREGISTER_ENV}"
    return False, None


def _ollama_plan(transport) -> list[tuple[dict[str, Any], ModelProvider | None]]:
    configured, source = _ollama_configured()
    if not configured:
        return []
    started = time.monotonic()
    source = source or "env:OLLAMA_HOST"
    try:
        raw_url = (
            os.getenv("TELA_OLLAMA_URL")
            or os.getenv("OLLAMA_HOST")
            or DEFAULT_OLLAMA_URL
        )
        base_url = normalize_ollama_base_url(raw_url)
        allowlist = _comma_list(os.getenv("TELA_OLLAMA_MODELS"))
        vision_env = _comma_list(os.getenv("TELA_OLLAMA_VISION_MODELS"))
        probe_timeout = _bounded_float(
            os.getenv("TELA_OLLAMA_PROBE_TIMEOUT"),
            field="TELA_OLLAMA_PROBE_TIMEOUT",
            default=_DEFAULT_PROBE_TIMEOUT,
            minimum=0.1,
            maximum=30.0,
        )
        client = read_ollama_env("TELA_OLLAMA", timeout=60.0)
        discovered = _probe_ollama_models(base_url, transport=transport, timeout=probe_timeout)
        local_host = is_loopback_host(httpx.URL(base_url).host)
        available = [name for name in discovered if not (local_host and _is_cloud_tag(name))]
        if allowlist:
            models = allowlist
        else:
            models = available
        if not models:
            raise ProviderError(
                "no Ollama models discovered (pull a model or set TELA_OLLAMA_MODELS)"
            )
        if vision_env:
            vision_models = [name for name in vision_env if name in models]
        else:
            vision_models = [
                name for name in models if "vl" in name.lower() or "vision" in name.lower()
            ]
        provider = OllamaProvider(
            models,
            base_url=base_url,
            provider_id="ollama",
            keep_alive=os.getenv("TELA_OLLAMA_KEEP_ALIVE", "5m"),
            think=client["think"],
            options=client["options"],
            vision_models=vision_models,
            timeout=client["timeout"],
            retries=client["retries"],
            retry_backoff=client["retry_backoff"],
            transport=transport,
        )
        entry = _entry(
            provider_id="ollama",
            kind="OllamaProvider",
            source=source,
            started=started,
            ok=True,
            models=list(models),
            vision_models=list(vision_models),
            discovered_models=list(available),
        )
        return [(entry, provider)]
    except ProviderError as exc:
        return [
            (
                _entry(
                    provider_id="ollama",
                    kind="OllamaProvider",
                    source=source,
                    started=started,
                    ok=False,
                    error=str(exc),
                ),
                None,
            )
        ]
    except Exception as exc:  # pragma: no cover - defensive
        return [
            (
                _entry(
                    provider_id="ollama",
                    kind="OllamaProvider",
                    source=source,
                    started=started,
                    ok=False,
                    error=type(exc).__name__,
                ),
                None,
            )
        ]


def _online_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    raw = os.getenv("TELA_ONLINE_PROVIDERS")
    if raw is not None and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise ProviderError("invalid TELA_ONLINE_PROVIDERS JSON") from None
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                if not isinstance(value, dict):
                    raise ProviderError("invalid TELA_ONLINE_PROVIDERS entry")
                spec = dict(value)
                spec.setdefault("id", key)
                specs.append(spec)
        elif isinstance(parsed, list):
            for value in parsed:
                if not isinstance(value, dict):
                    raise ProviderError("invalid TELA_ONLINE_PROVIDERS entry")
                specs.append(dict(value))
        else:
            raise ProviderError("invalid TELA_ONLINE_PROVIDERS JSON")
    base = (os.getenv("TELA_OPENAI_COMPATIBLE_BASE_URL") or "").strip()
    if base:
        specs.append(
            {
                "id": os.getenv("TELA_OPENAI_COMPATIBLE_PROVIDER_ID")
                or "openai-compatible",
                "base_url": base,
                "models": os.getenv("TELA_OPENAI_COMPATIBLE_MODELS") or "",
                "vision_models": os.getenv("TELA_OPENAI_COMPATIBLE_VISION_MODELS") or "",
                "api_key_env": os.getenv("TELA_OPENAI_COMPATIBLE_API_KEY_ENV")
                or "TELA_OPENAI_COMPATIBLE_API_KEY",
                "timeout": os.getenv("TELA_OPENAI_COMPATIBLE_TIMEOUT"),
            }
        )
    return specs


def _strata_plan(transport) -> list[tuple[dict[str, Any], ModelProvider | None]]:
    configured, source = strata_configured()
    if not configured:
        return []
    started = time.monotonic()
    source = source or "env:TELA_STRATA_BASE_URL"
    try:
        config = read_strata_env()
        discovered = probe_strata_models(
            config["base_url"],
            config["api_key"],
            transport=transport,
            timeout=config["probe_timeout"],
        )
        available = [item["id"] for item in discovered]
        allowlist = list(config["models"])
        if allowlist:
            models = [name for name in allowlist if name in available]
            if not models:
                raise ProviderError(
                    "configured Strata models are not available on the endpoint"
                )
        else:
            models = list(available)
            if not models:
                raise ProviderError("no Strata models discovered")
        vision_env = list(config["vision_models"])
        if vision_env:
            vision_models = [name for name in vision_env if name in models]
        else:
            vision_models = [
                item["id"]
                for item in discovered
                if item["vision"] and item["id"] in models
            ]
        provider = StrataProvider(
            models,
            base_url=config["base_url"],
            api_key_ref=config["api_key"],
            provider_id="strata",
            vision_models=vision_models,
            timeout=config["timeout"],
            retries=config["retries"],
            retry_backoff=config["retry_backoff"],
            think=config.get("think"),
            transport=transport,
        )
        entry = _entry(
            provider_id="strata",
            kind="StrataProvider",
            source=source,
            started=started,
            ok=True,
            models=list(models),
            vision_models=list(vision_models),
            discovered_models=list(available),
            api_key_source=config["api_key"].describe(),
        )
        if provider.url.scheme == "http" and not is_loopback_host(provider.url.host):
            entry["warning"] = "plaintext HTTP to non-loopback Strata host"
        return [(entry, provider)]
    except ProviderError as exc:
        return [
            (
                _entry(
                    provider_id="strata",
                    kind="StrataProvider",
                    source=source,
                    started=started,
                    ok=False,
                    error=str(exc),
                ),
                None,
            )
        ]
    except Exception as exc:  # pragma: no cover - defensive
        return [
            (
                _entry(
                    provider_id="strata",
                    kind="StrataProvider",
                    source=source,
                    started=started,
                    ok=False,
                    error=type(exc).__name__,
                ),
                None,
            )
        ]


def _online_plan_for_spec(
    spec: dict[str, Any], transport, probe_timeout: float
) -> tuple[dict[str, Any], ModelProvider | None]:
    started = time.monotonic()
    raw_id = spec.get("id", spec.get("provider_id", ""))
    provider_id = str(raw_id).strip() if raw_id is not None else ""
    if not PROVIDER_ID_PATTERN.match(provider_id) or provider_id in RESERVED_PROVIDER_IDS:
        return (
            _entry(
                provider_id=provider_id or "online-provider",
                kind="OpenAICompatibleProvider",
                source="env:TELA_ONLINE_PROVIDERS",
                started=started,
                ok=False,
                error="invalid provider id",
            ),
            None,
        )
    try:
        base_url = _normalize_base_url(
            spec.get("base_url") or spec.get("url"), field="provider base_url"
        )
        models = _comma_list(spec.get("models"))
        if not models:
            raise ProviderError("provider models are required")
        vision_models = [
            name for name in _comma_list(spec.get("vision_models")) if name in models
        ]
        key_name = str(
            spec.get("api_key_env")
            or spec.get("api_key_ref")
            or f"TELA_{provider_id.upper().replace('-', '_')}_API_KEY"
        ).strip()
        if not SECRET_NAME_PATTERN.match(key_name):
            raise ProviderError("invalid api_key_env name")
        timeout = _bounded_float(
            spec.get("timeout") or os.getenv("TELA_ONLINE_PROVIDER_TIMEOUT"),
            field="provider timeout",
            default=_DEFAULT_ONLINE_TIMEOUT,
            minimum=0.5,
            maximum=3600.0,
        )
        options = {
            "provider_id": provider_id,
            "timeout": timeout,
            "vision_models": vision_models,
            "transport": transport,
        }
        probe = OpenAICompatibleProvider(
            models,
            base_url=base_url,
            api_key_ref=SecretRef(key_name),
            **{**options, "timeout": min(timeout, probe_timeout)},
        )
        probed = probe.list_models()
        if not probed:
            raise ProviderError("no configured models available on the endpoint")
        provider = OpenAICompatibleProvider(
            models, base_url=base_url, api_key_ref=SecretRef(key_name), **options
        )
        entry = _entry(
            provider_id=provider_id,
            kind="OpenAICompatibleProvider",
            source="env:TELA_ONLINE_PROVIDERS",
            started=started,
            ok=True,
            models=list(probed),
            vision_models=list(vision_models),
            api_key_env=key_name,
        )
        return entry, provider
    except ProviderError as exc:
        return (
            _entry(
                provider_id=provider_id,
                kind="OpenAICompatibleProvider",
                source="env:TELA_ONLINE_PROVIDERS",
                started=started,
                ok=False,
                error=str(exc),
            ),
            None,
        )
    except Exception as exc:  # pragma: no cover - defensive
        return (
            _entry(
                provider_id=provider_id,
                kind="OpenAICompatibleProvider",
                source="env:TELA_ONLINE_PROVIDERS",
                started=started,
                ok=False,
                error=type(exc).__name__,
            ),
            None,
        )


def _online_plans(transport) -> list[tuple[dict[str, Any], ModelProvider | None]]:
    try:
        specs = _online_specs()
    except ProviderError as exc:
        started = time.monotonic()
        return [
            (
                _entry(
                    provider_id="online-providers",
                    kind="OpenAICompatibleProvider",
                    source="env:TELA_ONLINE_PROVIDERS",
                    started=started,
                    ok=False,
                    error=str(exc),
                ),
                None,
            )
        ]
    if not specs:
        return []
    probe_timeout = _bounded_float(
        os.getenv("TELA_ONLINE_PROBE_TIMEOUT"),
        field="TELA_ONLINE_PROBE_TIMEOUT",
        default=2.0,
        minimum=0.1,
        maximum=60.0,
    )
    workers = min(4, len(specs))
    if workers <= 1:
        return [_online_plan_for_spec(spec, transport, probe_timeout) for spec in specs]
    with ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="tela-provider-probe"
    ) as pool:
        return list(
            pool.map(
                lambda spec: _online_plan_for_spec(spec, transport, probe_timeout),
                specs,
            )
        )


def discover_providers(transport=None) -> list[tuple[dict[str, Any], ModelProvider | None]]:
    """Discover configured providers without registering them.

    Returns ``(entry, provider_or_none)`` pairs; ``provider`` is ``None`` when
    discovery/probing failed (``entry`` still carries the error state).
    Never raises.
    """

    plans: list[tuple[dict[str, Any], ModelProvider | None]] = []
    try:
        raw_mode = os.getenv(AUTOREGISTER_ENV)
        if raw_mode is not None and raw_mode.strip():
            if parse_bool(raw_mode, field=AUTOREGISTER_ENV) is False:
                return []
    except ProviderError:
        pass
    for builder in (_ollama_plan, _strata_plan, _online_plans):
        try:
            plans.extend(builder(transport))
        except Exception as exc:  # pragma: no cover - defensive
            plans.append(
                (
                    _entry(
                        provider_id="auto-register",
                        kind="config",
                        source="env",
                        started=time.monotonic(),
                        ok=False,
                        error=type(exc).__name__,
                    ),
                    None,
                )
            )
    return plans


__all__ = [
    "AUTOREGISTER_ENV",
    "DEFAULT_OLLAMA_URL",
    "discover_providers",
]
