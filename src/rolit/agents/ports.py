"""The runner's only view of a model provider (dependency inversion)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from rolit.client.errors import ErrorDetail, ModelNotFoundError


@dataclass(frozen=True, slots=True)
class ModelToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None: the model sent arguments that are not a JSON object


@dataclass(frozen=True, slots=True)
class ModelTurn:
    text: str = ""
    tool_calls: tuple[ModelToolCall, ...] = ()
    usage: dict[str, Any] | None = None
    finish_reason: str | None = None


class ModelPort(Protocol):
    def available_models(self) -> set[str]: ...
    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: float | None,
    ) -> ModelTurn: ...


@dataclass(slots=True)
class ClientModelPort:
    """Adapts `rolit.client.Rolit` to `ModelPort`. Models come from discovery, not a catalog."""

    client: Any
    _models: set[str] | None = field(default=None, init=False)

    def available_models(self) -> set[str]:
        if self._models is None:
            self._models = {m.id for m in self.client.models.list().data}
        return self._models

    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: float | None,
    ) -> ModelTurn:
        params: dict[str, Any] = {"tools": tools} if tools else {}
        out = self.client.chat.create(model=model, messages=messages, deadline=timeout, **params)
        choice = out.choices[0] if out.choices else None
        msg = choice.message if choice else None
        calls = []
        for tc in (msg.tool_calls or []) if msg else []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            calls.append(
                ModelToolCall(
                    tc.get("id", ""), fn.get("name", ""), args if isinstance(args, dict) else None
                )
            )
        return ModelTurn(
            text=(msg.content or "") if msg else "",
            tool_calls=tuple(calls),
            usage=out.usage,
            finish_reason=choice.finish_reason if choice else None,
        )


def resolve_model(port: ModelPort, model: str) -> None:
    """Fail before the first paid call if the model is not eligible for this key."""
    available = port.available_models()
    if model not in available:
        raise ModelNotFoundError(
            ErrorDetail(
                message=f"Model {model!r} is not available to this key. Available: {sorted(available)}",
                code="model_not_found",
                http_status=404,
            )
        )
