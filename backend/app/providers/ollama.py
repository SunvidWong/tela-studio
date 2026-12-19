from ._http import HttpProvider
from .base import ModelNotAllowed, Usage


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
        **options,
    ):
        super().__init__(provider_id, models, base_url, **options)
        self.local = self.url.host in ("127.0.0.1", "::1", "localhost")
        self.keep_alive = keep_alive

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

    def parse(self, data):
        return (
            data["message"]["content"],
            Usage(data.get("prompt_eval_count", 0), data.get("eval_count", 0)),
            {"done_reason": data.get("done_reason")},
        )
