"""Capture token usage and provider-reported cost from LangChain calls."""
from __future__ import annotations

from langchain_core.callbacks import BaseCallbackHandler


class UsageAuditCallback(BaseCallbackHandler):
    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.reported_cost = 0.0
        self.has_reported_cost = False
        self.models: set[str] = set()

    def on_llm_end(self, response, **kwargs) -> None:
        output = getattr(response, "llm_output", None) or {}
        usage = output.get("token_usage") or output.get("usage") or {}
        if not usage:
            for generation in getattr(response, "generations", []):
                for item in generation:
                    message = getattr(item, "message", None)
                    usage = getattr(message, "usage_metadata", None) or {}
                    if usage:
                        break
                if usage:
                    break
        self.input_tokens += int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        self.output_tokens += int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        model = output.get("model_name") or output.get("model")
        if model:
            self.models.add(str(model))
        cost = output.get("total_cost", output.get("cost"))
        if cost is None:
            cost = (output.get("cost_details") or {}).get("total_cost")
        if cost is not None:
            self.reported_cost += float(cost)
            self.has_reported_cost = True

    def summary(self) -> tuple[dict[str, int] | None, float | None, str | None]:
        tokens = {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
        if not any(tokens.values()):
            tokens = None
        model = ", ".join(sorted(self.models)) if self.models else None
        cost = self.reported_cost if self.has_reported_cost else None
        return tokens, cost, model
