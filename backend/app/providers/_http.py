import base64
from uuid import uuid4

import httpx

from .base import (
    AllowedModels,
    ModelResponse,
    ProviderError,
    ReconciliationRequired,
    normalize,
    read_frames,
)


class HttpProvider(AllowedModels):
    key = None

    def __init__(
        self,
        provider_id,
        models,
        base_url,
        *,
        timeout=60,
        transport=None,
        vision_models=(),
    ):
        super().__init__(provider_id, models, vision_models)
        self.url = httpx.URL(base_url.rstrip("/"))
        if (
            self.url.scheme not in ("https", "http")
            or not self.url.host
            or self.url.userinfo
            or self.url.query
            or self.url.fragment
        ):
            raise ProviderError("invalid endpoint")
        self.timeout = timeout
        self.transport = transport

    def request(self, path, payload=None, timeout=None):
        headers = {}
        if self.key is not None:
            headers["Authorization"] = "Bearer " + self.key.resolve()
        try:
            with httpx.Client(
                transport=self.transport,
                timeout=timeout or self.timeout,
                trust_env=False,
            ) as client:
                res = client.request(
                    "POST" if payload else "GET",
                    str(self.url) + path,
                    headers=headers,
                    json=payload,
                )
            if payload and res.status_code in (408, 504):
                raise ReconciliationRequired("upstream timeout")
            if not res.is_success:
                raise ProviderError(f"HTTP {res.status_code}")
            data = res.json()
            if not isinstance(data, dict) or "error" in data:
                raise ProviderError("provider error")
            return data, res.headers.get("x-request-id")
        except (httpx.TimeoutException, TimeoutError):
            raise ReconciliationRequired("provider timeout") from None
        except (httpx.HTTPError, ValueError):
            raise ProviderError("provider request failed") from None

    def list_models(self):
        data, _ = self.request(self.models_path)
        try:
            return sorted(
                {item[self.model_key] for item in data[self.list_key]} & self.models
            )
        except (KeyError, TypeError):
            raise ProviderError("invalid model list") from None

    def chat(self, messages, model, response_format=None, timeout=None, *, frames=()):
        caps = self.capabilities(model)
        messages = normalize(messages)
        if frames and (not caps.vision or messages[-1]["role"] != "user"):
            raise ProviderError("vision model and final user message required")
        images = []
        for frame in read_frames(frames):
            if frame.startswith(b"\x89PNG\r\n\x1a\n"):
                mime = "image/png"
            elif frame.startswith(b"\xff\xd8\xff"):
                mime = "image/jpeg"
            else:
                raise ProviderError("extract JPEG or PNG frames first")
            images.append((mime, base64.b64encode(frame).decode("ascii")))
        payload = {"model": model, "messages": messages, "stream": False}
        try:
            self.prepare(payload, response_format, images)
            data, rid = self.request(self.chat_path, payload, timeout)
            text, usage, metadata = self.parse(data)
            snapshot = data["model"]
            if (
                not isinstance(text, str)
                or not isinstance(snapshot, str)
                or not snapshot
            ):
                raise ValueError
            return ModelResponse(
                text,
                self.provider_id,
                model,
                snapshot,
                str(rid or data.get("id") or uuid4()),
                usage,
                metadata,
            )
        except (IndexError, KeyError, TypeError, ValueError, AttributeError):
            raise ProviderError("invalid chat format or response") from None
