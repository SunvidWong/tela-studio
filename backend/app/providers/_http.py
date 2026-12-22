import base64
import ipaddress
from time import sleep
from uuid import uuid4

import httpx

from .base import (
    AllowedModels,
    ModelResponse,
    ProviderError,
    ProviderTimeout,
    normalize,
    read_frames,
)


def _host_text(host) -> str:
    return str(host or "").strip("[]").lower()


def is_loopback_host(host) -> bool:
    """True for loopback (and unspecified) hosts; never for LAN/public hosts."""

    text = _host_text(host)
    if not text:
        return False
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(address.is_loopback or address.is_unspecified)


def is_local_host(host) -> bool:
    """True for loopback, private/LAN, link-local and unspecified hosts."""

    text = _host_text(host)
    if not text:
        return False
    if text == "localhost" or text.endswith(".localhost") or text.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_unspecified
    )


def is_local_endpoint(url) -> bool:
    """Shared locality check for HTTP endpoints (providers and audio adapters)."""

    return is_local_host(getattr(url, "host", url))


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
        retries=0,
        retry_backoff=0.5,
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
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not timeout > 0
            or timeout != timeout
            or timeout in (float("inf"),)
        ):
            raise ProviderError("invalid timeout")
        if type(retries) is not int or not 0 <= retries <= 10:
            raise ProviderError("invalid retries")
        if (
            isinstance(retry_backoff, bool)
            or not isinstance(retry_backoff, (int, float))
            or not 0 <= retry_backoff <= 60
            or retry_backoff != retry_backoff
        ):
            raise ProviderError("invalid retry_backoff")
        self.timeout = timeout
        self.transport = transport
        self.retries = retries
        self.retry_backoff = float(retry_backoff)

    def request(self, path, payload=None, timeout=None):
        headers = {}
        if self.key is not None:
            headers["Authorization"] = "Bearer " + self.key.resolve()
        method = "POST" if payload else "GET"
        is_post = payload is not None
        url = str(self.url) + path
        effective_timeout = timeout or self.timeout
        attempts = self.retries + 1
        for attempt in range(attempts):
            retry_sleep = attempt < attempts - 1
            try:
                with httpx.Client(
                    transport=self.transport,
                    timeout=effective_timeout,
                    trust_env=False,
                ) as client:
                    res = client.request(
                        method,
                        url,
                        headers=headers,
                        json=payload,
                    )
                if payload and res.status_code in (408, 504):
                    raise ProviderTimeout("upstream timeout")
                if payload and res.status_code in (502, 503):
                    if retry_sleep:
                        self._backoff(attempt)
                        continue
                    raise ProviderError(f"HTTP {res.status_code}")
                if not res.is_success:
                    raise ProviderError(f"HTTP {res.status_code}")
                data = res.json()
                if not isinstance(data, dict) or "error" in data:
                    raise ProviderError("provider error")
                return data, res.headers.get("x-request-id")
            except ProviderTimeout:
                # 408/504 on a billable POST may already have been executed;
                # never retry it implicitly (avoids duplicate billing).
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Connecting failed before the request was sent: always safe.
                if retry_sleep:
                    self._backoff(attempt)
                    continue
                if isinstance(exc, httpx.ConnectTimeout):
                    raise ProviderTimeout("provider timeout") from None
                raise ProviderError("provider request failed") from None
            except (httpx.TimeoutException, TimeoutError):
                # Read/write timeouts are only retried for idempotent GETs.
                if not is_post and retry_sleep:
                    self._backoff(attempt)
                    continue
                raise ProviderTimeout("provider timeout") from None
            except httpx.TransportError:
                # Only idempotent GETs retry mid-request transport errors.
                if not is_post and retry_sleep:
                    self._backoff(attempt)
                    continue
                raise ProviderError("provider request failed") from None
            except (httpx.HTTPError, ValueError):
                raise ProviderError("provider request failed") from None
        raise ProviderError("provider request failed")  # pragma: no cover

    def _backoff(self, attempt):
        if self.retry_backoff:
            sleep(min(self.retry_backoff * (2 ** attempt), 10.0))

    def list_models(self):
        data, _ = self.request(self.models_path)
        try:
            return sorted(
                {item[self.model_key] for item in data[self.list_key]} & self.models
            )
        except (KeyError, TypeError):
            raise ProviderError("invalid model list") from None

    def _apply_extra(self, payload, extra):
        """Hook for provider-specific request options (e.g. Ollama think)."""

        if extra:
            raise ProviderError("unsupported chat options")

    def chat(
        self,
        messages,
        model,
        response_format=None,
        timeout=None,
        *,
        frames=(),
        **extra,
    ):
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
            self._apply_extra(payload, extra)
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
