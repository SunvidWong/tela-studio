from .base import AllowedModels, ModelResponse, Usage


class FakeProvider(AllowedModels):
    def __init__(
        self,
        provider_id="fake",
        models=("fake",),
        *,
        local=True,
        text="ok",
        usage=Usage(2, 1),
        model_snapshot=None,
        error=None,
        cost=None,
    ):
        models = tuple(models)
        super().__init__(provider_id, models, models)
        self.local = local
        self.text = text
        self.usage = usage
        self.snapshot = model_snapshot
        self.error = error
        self.cost = cost
        self.calls = 0

    def list_models(self):
        if self.error:
            raise self.error
        return sorted(self.models)

    def chat(self, messages, model, response_format=None, timeout=None, *, frames=()):
        self.capabilities(model)
        self.calls += 1
        if self.error:
            raise self.error
        return ModelResponse(
            self.text,
            self.provider_id,
            model,
            self.snapshot or model,
            f"fake-{self.calls}",
            self.usage,
            cost_estimate=self.cost,
        )
