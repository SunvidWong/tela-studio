"""Engine manager for the ``/api/v1/engines`` surface.

Default registration:

* ``mock``  — ``MockEngine`` (always enabled, deterministic, writes small files
  under ``<data_root>/renders``), suitable for tests and offline development.
* ``tela``  — ``TelaAdapter`` (HTTP ``tela serve`` 0.5.20). Disabled by default.
  While disabled its ``health()`` / ``probe()`` are never called, so listing
  engines never touches the network and never pretends the engine is healthy.
  Its provisional capability report mirrors what the adapter already knows
  from the M0 surface probe (async/progress available, cancel unknown); model
  dependent capabilities stay ``unknown`` until a real probe runs.

Configuration precedence for the ``tela`` adapter is: explicit argument, then
environment (``TELA_ENGINE_URL``, ``TELA_API_KEY``, ``TELA_DOCTOR_EXECUTABLE``,
``TELA_ALLOW_LEGACY_RENDER``, ``TELA_API_KEY_HEADER``), then the optional
Settings/config object (including the tela keys in ``TELA_CONFIG`` YAML), then
the 0.5.20 defaults (``http://127.0.0.1:8765``, no API key, legacy ``/render``
off). The API key is scrubbed from every engine response and never logged.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.core.config import default_workbench_root
from app.core.errors import Error
from app.engine.base import (
    CapabilityReport,
    EngineAdapter,
    FreeResult,
    HealthReport,
    Tri,
)
from app.engine.mock import MockEngine
from app.engine.tela import DEFAULT_URL as TELA_DEFAULT_URL
from app.engine.tela import TelaAdapter

from .util import redact, safe_error

DEFAULT_TELA_URL = TELA_DEFAULT_URL  # http://127.0.0.1:8765


def default_tela_doctor_executable() -> str:
    """Default ``tela doctor`` binary under the configured workbench root.

    Uses :func:`app.core.config.default_workbench_root` so the default follows
    the same ``TELA_WORKBENCH_ROOT`` / ``TELA_DATA_ROOT`` override and
    ``D:/TelaStudio`` (Windows) default as the rest of the backend.
    """

    return str(default_workbench_root() / "tools" / "tela" / "bin" / "tela.exe")


DEFAULT_TELA_DOCTOR_EXECUTABLE = default_tela_doctor_executable()
TELA_PROVISIONAL_NOTE = (
    "provisional: tela 0.5.20 surface follows the adapter probe; run an "
    "enabled probe on the RTX 6000D host to verify models and payload schemas"
)
TELA_FEATURES: Mapping[str, Tri] = {
    "http_health": Tri.YES,
    "http_free": Tri.YES,
    "v1_videos": Tri.YES,
    "v1_images": Tri.YES,
    "metrics": Tri.YES,
    "legacy_render": Tri.NO,
    "audio_path": Tri.UNKNOWN,
    "image": Tri.UNKNOWN,
    "video": Tri.UNKNOWN,
    "controlnet": Tri.UNKNOWN,
    "dials": Tri.UNKNOWN,
    "sidecar": Tri.UNKNOWN,
}


def _env_text(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _config_value(config: Any, *names: str) -> Any:
    if config is None:
        return None
    for name in names:
        value = getattr(config, name, None)
        if value is not None and value != "":
            return value
    if isinstance(config, Mapping):
        for name in names:
            value = config.get(name)
            if value is not None and value != "":
                return value
    extra = getattr(config, "model_extra", None)
    if isinstance(extra, Mapping):
        for name in names:
            value = extra.get(name)
            if value is not None and value != "":
                return value
    return None


def _safe_doctor_executable(value: str | None) -> str | None:
    """Never execute a doctor binary from the Windows system drive."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text[:2].lower() == "c:":
        return None
    return text


def _scrub_secret(value: Any, secret: str | None) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, Mapping):
        return {k: _scrub_secret(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_secret(v, secret) for v in value]
    if isinstance(value, tuple):
        return tuple(_scrub_secret(v, secret) for v in value)
    return value


@dataclass
class EngineEntry:
    id: str
    type: str
    enabled: bool = True
    provisional: bool = False
    note: str = ""
    _adapter: EngineAdapter | None = None
    factory: Callable[[], EngineAdapter] | None = None

    @property
    def adapter(self) -> EngineAdapter:
        # Adapters (e.g. TelaAdapter's HTTP client) are constructed lazily so a
        # disabled engine never opens a network client or touches the network.
        if self._adapter is None:
            if self.factory is None:
                raise RuntimeError(f"engine {self.id} has no adapter")
            self._adapter = self.factory()
        return self._adapter


class EngineManager:
    def __init__(
        self,
        output_dir: str | None = None,
        *,
        tela_url: str | None = None,
        tela_enabled: bool = False,
        tela_api_key: str | None = None,
        tela_api_key_header: str | None = None,
        tela_doctor_executable: str | None = None,
        tela_allow_legacy_render: bool | None = None,
        config: Any | None = None,
        tela_adapter_factory: Callable[[], EngineAdapter] | None = None,
        clock: Callable[[], float] = time.time,
        register_defaults: bool = True,
        data_root: str | os.PathLike[str] | None = None,
    ) -> None:
        self.output_dir = output_dir
        self.clock = clock
        self._data_root = data_root
        resolved_url = (
            tela_url
            or _env_text("TELA_ENGINE_URL")
            or _config_value(config, "tela_url", "tela_engine_url")
            or DEFAULT_TELA_URL
        )
        resolved_key = (
            tela_api_key
            if tela_api_key is not None
            else (
                _env_text("TELA_API_KEY")
                or _config_value(config, "tela_api_key", "api_key")
            )
        )
        resolved_key = str(resolved_key) if resolved_key else None
        resolved_header = (
            tela_api_key_header
            or _env_text("TELA_API_KEY_HEADER")
            or _config_value(config, "tela_api_key_header")
            or "bearer"
        )
        resolved_doctor = (
            tela_doctor_executable
            if tela_doctor_executable is not None
            else (
                _env_text("TELA_DOCTOR_EXECUTABLE")
                or _env_text("TELA_ENGINE_DOCTOR")
                or _config_value(
                    config,
                    "tela_doctor_executable",
                    "doctor_executable",
                )
                or (
                    default_tela_doctor_executable()
                    if os.name == "nt"
                    else None
                )
            )
        )
        self._tela_url = str(resolved_url).rstrip("/")
        # Effective URL override published by the local tela serve manager
        # (e.g. after port fallback). None means "use the configured URL".
        self._tela_url_override: str | None = None
        self._tela_api_key = resolved_key
        self._tela_api_key_header = str(resolved_header)
        self._tela_doctor_executable = _safe_doctor_executable(resolved_doctor)
        if tela_allow_legacy_render is None:
            env_legacy = _env_text("TELA_ALLOW_LEGACY_RENDER")
            if env_legacy is not None:
                configured_legacy = env_legacy.lower() in ("1", "true", "yes", "on")
            else:
                configured_legacy = _config_value(
                    config, "tela_allow_legacy_render", "allow_legacy_render"
                )
                if configured_legacy is None:
                    configured_legacy = False
            self._tela_allow_legacy_render = bool(configured_legacy)
        else:
            self._tela_allow_legacy_render = bool(tela_allow_legacy_render)
        self._tela_adapter_factory = tela_adapter_factory
        self.entries: dict[str, EngineEntry] = {}
        # Scheduler reads this live dict: registering/enabling an engine makes it
        # immediately runnable without touching scheduler internals.
        self.adapters: dict[str, EngineAdapter] = {}
        self._health: dict[str, HealthReport] = {}
        self._health_at: dict[str, float] = {}
        self._capabilities: dict[str, CapabilityReport] = {}
        if register_defaults:
            self.register(
                "mock",
                MockEngine(output_root=output_dir),
                type="mock",
                enabled=True,
                note="deterministic mock engine (no GPU, no network)",
            )
            self.register(
                "tela",
                type="tela",
                enabled=tela_enabled,
                provisional=not tela_enabled,
                note=TELA_PROVISIONAL_NOTE,
                factory=self._make_tela_adapter,
            )

    def __repr__(self) -> str:  # never include the API key
        return (
            f"EngineManager(tela_url={self._tela_url!r}, "
            f"tela_allow_legacy_render={self._tela_allow_legacy_render!r}, "
            f"tela_api_key={'***' if self._tela_api_key else None})"
        )

    __str__ = __repr__

    @property
    def tela_url(self) -> str:
        return self._tela_url_override or self._tela_url

    @property
    def configured_tela_url(self) -> str:
        return self._tela_url

    @property
    def tela_allow_legacy_render(self) -> bool:
        return self._tela_allow_legacy_render

    @property
    def tela_executable(self) -> str | None:
        """Configured tela binary path (used by the serve process manager)."""
        return self._tela_doctor_executable

    def _make_tela_adapter(self) -> EngineAdapter:
        return self.tela_adapter()

    def tela_adapter(self, base_url: str | None = None) -> EngineAdapter:
        """Create a tela adapter bound to ``base_url`` (defaults to configured URL).

        Used by the serve manager's cancel path so the ``DELETE /v1/videos/{id}``
        request goes to the port the manager actually bound (which may differ
        from the preferred port after fallback).
        """
        if self._tela_adapter_factory is not None:
            return self._tela_adapter_factory()
        return TelaAdapter(
            base_url=base_url or self.tela_url,
            api_key=self._tela_api_key,
            api_key_header=self._tela_api_key_header,
            doctor_executable=self._tela_doctor_executable,
            allow_legacy_render=self._tela_allow_legacy_render,
            data_root=self._data_root,
        )

    def set_tela_base_url(self, url: str | None) -> None:
        """Point tela render/probe/free at the serve manager's active URL.

        Called with the bound base URL when ``tela serve`` becomes ready
        (which may differ from the configured URL after port fallback) and
        with ``None`` when it stops or fails, restoring the configured URL.
        """
        effective = str(url).rstrip("/") if url else None
        if effective == self._tela_url_override:
            return
        self._tela_url_override = effective
        entry = self.entries.get("tela")
        adapter = entry._adapter if entry is not None else None
        if adapter is None:
            return  # lazily constructed later from self.tela_url
        setter = getattr(adapter, "set_base_url", None)
        target = self.tela_url
        if callable(setter):
            setter(target)
            return
        # Injected/custom adapters without a setter: rebuild via the factory
        # so the scheduler's engine mapping and engine descriptions both use
        # the new URL.
        new_adapter = self.tela_adapter(target)
        entry._adapter = new_adapter
        if entry.enabled:
            self.adapters["tela"] = new_adapter

    # -- registry --------------------------------------------------------
    def register(
        self,
        engine_id: str,
        adapter: EngineAdapter | None = None,
        *,
        factory: Callable[[], EngineAdapter] | None = None,
        type: str = "custom",
        enabled: bool = True,
        provisional: bool = False,
        note: str = "",
    ) -> EngineEntry:
        if engine_id in self.entries:
            raise ValueError(f"engine already registered: {engine_id}")
        if adapter is None and factory is None:
            raise ValueError("adapter or factory is required")
        entry = EngineEntry(
            id=engine_id,
            type=type,
            enabled=enabled,
            provisional=provisional,
            note=note,
            _adapter=adapter,
            factory=factory,
        )
        self.entries[engine_id] = entry
        if enabled:
            self.adapters[engine_id] = entry.adapter
        return entry

    def enable(self, engine_id: str, enabled: bool = True) -> EngineEntry:
        entry = self.entry(engine_id)
        entry.enabled = enabled
        if enabled:
            # Disabled engines are flagged provisional at registration; once
            # enabled, describe() still reports provisional until a probe
            # verifies the capability report.
            if entry.type == "tela":
                entry.provisional = False
            self.adapters[engine_id] = entry.adapter
        else:
            self.adapters.pop(engine_id, None)
        return entry

    def entry(self, engine_id: str) -> EngineEntry:
        try:
            return self.entries[engine_id]
        except KeyError:
            raise Error("not_found", 404, engine=engine_id) from None

    def adapter(self, engine_id: str) -> EngineAdapter:
        return self.entry(engine_id).adapter

    # -- probes ----------------------------------------------------------
    def _check_health(self, entry: EngineEntry, *, force: bool) -> HealthReport:
        if not force and entry.id in self._health:
            return self._health[entry.id]
        try:
            health = entry.adapter.health()
        except Exception as exc:
            health = HealthReport(ok=False, status="error", error=safe_error(exc))
        self._health[entry.id] = health
        self._health_at[entry.id] = self.clock()
        return health

    @staticmethod
    def _health_dict(health: HealthReport) -> dict[str, Any]:
        return {
            "ok": bool(health.ok),
            "status": health.status,
            "error": redact(health.error) if health.error else None,
            "detail": dict(health.detail or {}),
            "latency": health.latency,
        }

    @staticmethod
    def _probe_status(
        entry: EngineEntry, capability: CapabilityReport | None, health: HealthReport
    ) -> str:
        if capability is None:
            return "not_probed"
        if capability.error:
            return "error"
        if capability.verified and health.ok:
            return "verified"
        if not health.ok:
            return "error"
        return "provisional"

    def _provisional_capability(self, entry: EngineEntry) -> CapabilityReport:
        features = dict(TELA_FEATURES) if entry.type == "tela" else {}
        legacy = self._tela_allow_legacy_render if entry.type == "tela" else False
        if legacy and "legacy_render" in features:
            features["legacy_render"] = Tri.YES
        return CapabilityReport(
            engine=entry.id,
            features=features,
            sync_render=Tri.YES if legacy else Tri.NO,
            async_render=Tri.YES,
            progress=Tri.YES,
            cancel=Tri.YES,
            verified=False,
            notes=(
                entry.note or "disabled; provisional",
                "cancel=yes via DELETE /v1/videos/{id} (verified on a Windows host; 409 conflict surfaced)",
            ),
        )

    def describe(self, engine_id: str, *, refresh: bool = True) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            capability = self._provisional_capability(entry)
            payload = {
                "id": entry.id,
                "type": entry.type,
                "enabled": False,
                "provisional": True,
                "note": redact(entry.note, 500),
                "health": {
                    "ok": False,
                    "status": "disabled",
                    "error": "engine disabled (provisional until M0 verification)",
                    "detail": {},
                    "latency": None,
                },
                "capability": capability.to_dict(),
                "probe_status": "provisional",
                "checked_at": self._health_at.get(entry.id),
            }
            return _scrub_secret(payload, self._tela_api_key)
        health = self._check_health(entry, force=refresh)
        capability = self._capabilities.get(entry.id)
        verified = bool(capability and capability.verified and not capability.error)
        provisional = bool(entry.provisional) or (entry.type == "tela" and not verified) or (
            capability is not None and not verified
        )
        payload = {
            "id": entry.id,
            "type": entry.type,
            "enabled": True,
            "provisional": provisional,
            "note": redact(entry.note, 500),
            "health": self._health_dict(health),
            "capability": capability.to_dict() if capability else None,
            "probe_status": self._probe_status(entry, capability, health),
            "checked_at": self._health_at.get(entry.id),
        }
        return _scrub_secret(payload, self._tela_api_key)

    def list_engines(self, *, refresh: bool = True) -> list[dict[str, Any]]:
        return [
            self.describe(engine_id, refresh=refresh)
            for engine_id in sorted(self.entries)
        ]

    def probe(self, engine_id: str) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            raise Error("engine_disabled", 409, engine=engine_id)
        self._check_health(entry, force=True)
        try:
            capability = entry.adapter.probe()
        except Exception as exc:
            capability = CapabilityReport(engine=engine_id, error=safe_error(exc))
        self._capabilities[engine_id] = capability
        self._health_at[engine_id] = self.clock()
        described = self.describe(engine_id, refresh=False)
        described["note"] = redact(entry.note, 500)
        return described

    def free(self, engine_id: str) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            raise Error("engine_disabled", 409, engine=engine_id)
        try:
            result: FreeResult = entry.adapter.free()
            outcome = {
                "engine": engine_id,
                "ok": bool(result.ok),
                "freed_mb": result.freed_mb,
                "error": redact(result.error) if result.error else None,
            }
        except Exception as exc:
            outcome = {
                "engine": engine_id,
                "ok": False,
                "freed_mb": None,
                "error": safe_error(exc),
            }
        outcome["freed_at"] = self.clock()
        return _scrub_secret(outcome, self._tela_api_key)
