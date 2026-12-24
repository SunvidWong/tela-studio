"""Request models for the provider setup assistant endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SetupKind = Literal["llm", "vision", "image", "video", "tts", "audio", "comfyui", "custom"]


class SetupDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    docs: str = Field(min_length=1, max_length=20000)
    kind: SetupKind | None = None
    provider_id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    task: str | None = Field(default=None, max_length=64, pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    prefer_llm: bool = True
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=256)

    @field_validator("docs")
    @classmethod
    def _docs_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("docs must not be blank")
        return value


class SetupConnectionTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1, max_length=1024)
    models_path: str = Field(default="/models", max_length=256)
    auth_header: str = Field(default="Authorization", max_length=64)
    auth_prefix: str = Field(default="Bearer", max_length=32)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout: float = Field(default=10.0, ge=0.5, le=60.0)
    # Private/loopback targets are blocked by default (SSRF protection); an
    # admin must opt in for local Ollama/ComfyUI-style endpoints.
    allow_private: bool = False

    @field_validator("auth_header")
    @classmethod
    def _header_name(cls, value: str) -> str:
        text = value.strip() or "Authorization"
        if not text.isascii() or any(ch in text for ch in "\r\n:"):
            raise ValueError("invalid auth_header")
        return text

    @field_validator("auth_prefix")
    @classmethod
    def _prefix(cls, value: str) -> str:
        text = value.strip()
        if any(ch in text for ch in "\r\n"):
            raise ValueError("invalid auth_prefix")
        return text

    @field_validator("api_key")
    @classmethod
    def _clean_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if any(ch in text for ch in "\r\n"):
            raise ValueError("invalid api_key")
        return text or None


class SetupSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    kind: SetupKind = "llm"
    base_url: str = Field(min_length=1, max_length=1024)
    models: list[str] = Field(default_factory=list, max_length=64)
    default_model: str | None = Field(default=None, max_length=256)
    adapter: dict[str, Any] = Field(default_factory=dict)
    env: dict[str, Any] = Field(default_factory=dict)
    route: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=2000)
    source: str | None = Field(default=None, max_length=32)
    expected_version: int | None = Field(default=None, ge=0)

    @field_validator("models")
    @classmethod
    def _clean_models(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            text = str(raw).strip()
            if not text or len(text) > 200:
                raise ValueError("invalid model name")
            if text not in cleaned:
                cleaned.append(text)
        return cleaned


__all__ = ["SetupConnectionTestRequest", "SetupDraftRequest", "SetupKind", "SetupSaveRequest"]
