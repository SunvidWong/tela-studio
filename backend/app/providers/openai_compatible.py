from ._http import HttpProvider
from .base import Usage
from .secrets import SecretRef


class OpenAICompatibleProvider(HttpProvider):
    local = False
    models_path = "/models"
    chat_path = "/chat/completions"
    list_key = "data"
    model_key = "id"

    def __init__(
        self,
        models,
        *,
        base_url,
        api_key_ref: SecretRef,
        provider_id="openai-compatible",
        **options,
    ):
        url = base_url.rstrip("/")
        super().__init__(
            provider_id, models, url if url.endswith("/v1") else url + "/v1", **options
        )
        self.key = api_key_ref

    def prepare(self, payload, fmt, images):
        if fmt:
            payload["response_format"] = fmt
        if images:
            last = payload["messages"][-1]
            last["content"] = [{"type": "text", "text": last["content"]}] + [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{encoded}"},
                }
                for mime, encoded in images
            ]

    def parse(self, data):
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        return (
            choice["message"]["content"],
            Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)),
            {
                "finish_reason": choice.get("finish_reason"),
                "usage_missing": not {"prompt_tokens", "completion_tokens"}
                <= usage.keys(),
            },
        )
