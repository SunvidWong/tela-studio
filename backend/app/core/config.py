import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

from .models import AudioPolicy
from .template_names import normalize_template_name


def default_workbench_root() -> Path:
    """Default data root; override with ``TELA_WORKBENCH_ROOT`` or ``TELA_DATA_ROOT``."""

    override = os.getenv("TELA_WORKBENCH_ROOT") or os.getenv("TELA_DATA_ROOT")
    if override and override.strip():
        return Path(override).expanduser()
    # Generic non-system default on Windows; POSIX keeps the conventional ~/.tela.
    return Path("D:/TelaStudio") if os.name == "nt" else Path.home() / ".tela"


class Settings(BaseModel):
    data_root: Path = Field(
        default_factory=default_workbench_root,
        validate_default=True,
    )
    port: int = Field(default=8000, ge=1, le=65535)
    provider: str = "ollama"
    model: str = "qwen4:35b-a3b"
    audio_policy: AudioPolicy = AudioPolicy.NATIVE
    # Default delivery/export template (``default``/``1080p``/``4k``/``9:16``)
    # used when ``POST /episodes/{ep}/deliver`` omits ``template``.  ``None``
    # keeps the source/series resolution unchanged.
    delivery_template: str | None = None
    # When true, a successful ``POST /episodes/{ep}/deliver`` schedules an
    # asynchronous Resolve Bridge push (FCPXML -> DaVinci Resolve) after the
    # delivery completes.  Failures never block delivery and are recorded as
    # retryable ``resolve_bridge_auto_run`` rows.  Can be overridden per request
    # with ``DeliverRequest.auto_resolve_bridge``.
    resolve_bridge_auto_on_deliver: bool = False
    # Optional adapter switches (env ``TELA_AUDIO_ADAPTER_MODE`` /
    # ``TELA_TRAINING_ADAPTER`` etc. still work when these stay ``None``).
    audio_adapter_mode: str | None = None
    music_adapter_mode: str | None = None
    sfx_adapter_mode: str | None = None
    tts_adapter_mode: str | None = None
    voice_design_adapter_mode: str | None = None
    voice_clone_adapter_mode: str | None = None
    translation_adapter_mode: str | None = None
    lipsync_adapter_mode: str | None = None
    training_adapter: str | None = None
    trainer_adapter: str | None = None
    evaluator_adapter: str | None = None
    baker_adapter: str | None = None
    training_gpu_lease: str | None = None
    # Free-form per-adapter settings loaded from YAML (``adapters:`` mapping);
    # environment variables of the same name take precedence.
    adapter_config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("data_root")
    @classmethod
    def absolute_root(cls, path):
        path = path.expanduser().resolve()
        if path.drive.upper() == "C:":
            raise ValueError("Choose a non-system data drive")
        return path

    @field_validator("delivery_template")
    @classmethod
    def valid_delivery_template(cls, value):
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return normalize_template_name(value)

    @property
    def db_path(self):
        return self.data_root / "studio.db"


def load_settings(path=None):
    path = path or os.getenv("TELA_CONFIG")
    data = (yaml.safe_load(Path(path).read_text(encoding="utf8")) or {}) if path else {}
    if isinstance(data, dict):
        adapters = data.pop("adapters", None)
        if isinstance(adapters, Mapping):
            data["adapter_config"] = dict(adapters)
    for name in Settings.model_fields:
        if (value := os.getenv("TELA_" + name.upper())) is not None:
            data[name] = value
    return Settings.model_validate(data)


def adapter_setting(
    settings: Settings | None,
    env_name: str,
    default: str | None = None,
) -> str | None:
    """Resolve an adapter env var with YAML ``adapters:`` fallback.

    Environment variables win over ``Settings.adapter_config`` so operators can
    override a YAML file per process without editing it.
    """

    value = os.getenv(env_name)
    if value is not None and value.strip() != "":
        return value.strip()
    if settings is not None:
        config = getattr(settings, "adapter_config", None)
        if isinstance(config, Mapping) and env_name in config and config[env_name] is not None:
            return str(config[env_name]).strip()
    return default


def adapter_mode(
    settings: Settings | None,
    field: str,
    env_name: str,
    default: str = "mock",
) -> str:
    """Resolve a mode field (explicit Settings value wins, then env/YAML)."""

    if settings is not None:
        value = getattr(settings, field, None)
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    resolved = adapter_setting(settings, env_name, default)
    return (resolved or default).strip().lower()


def adapter_flag(
    settings: Settings | None,
    env_name: str,
    default: bool = False,
) -> bool:
    value = adapter_setting(settings, env_name, None)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def adapter_float(
    settings: Settings | None,
    env_name: str,
    default: float,
    *,
    minimum: float = 0.0,
    maximum: float | None = None,
) -> float:
    value = adapter_setting(settings, env_name, None)
    if value is None:
        return default
    try:
        number = float(value)
    except ValueError:
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    if number < minimum:
        return minimum
    if maximum is not None and number > maximum:
        return maximum
    return number


def adapter_int(
    settings: Settings | None,
    env_name: str,
    default: int,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    value = adapter_setting(settings, env_name, None)
    if value is None:
        return default
    try:
        number = int(value)
    except ValueError:
        return default
    if number < minimum:
        return minimum
    if maximum is not None and number > maximum:
        return maximum
    return number
