import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from .models import AudioPolicy


class Settings(BaseModel):
    data_root: Path = Field(
        default=Path(r"<tela-root>") if os.name == "nt" else Path.home() / ".tela",
        validate_default=True,
    )
    port: int = Field(default=8000, ge=1, le=65535)
    provider: str = "ollama"
    model: str = "qwen4:35b-a3b"
    audio_policy: AudioPolicy = AudioPolicy.NATIVE

    @field_validator("data_root")
    @classmethod
    def absolute_root(cls, path):
        path = path.expanduser().resolve()
        if path.drive.upper() == "C:":
            raise ValueError("Choose a non-system data drive")
        return path

    @property
    def db_path(self):
        return self.data_root / "studio.db"


def load_settings(path=None):
    path = path or os.getenv("TELA_CONFIG")
    data = (yaml.safe_load(Path(path).read_text(encoding="utf8")) or {}) if path else {}
    for name in Settings.model_fields:
        if (value := os.getenv("TELA_" + name.upper())) is not None:
            data[name] = value
    return Settings.model_validate(data)
