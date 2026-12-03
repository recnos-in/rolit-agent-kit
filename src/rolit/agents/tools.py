"""Typed tools. Customer code runs where the runner runs; definitions record IDs, not code."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pydantic import BaseModel

from rolit.agents.canonical import digest


class SideEffect(str, Enum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True)
class Tool:
    id: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[Any], Any]
    # Keyword-only from here: a miswired positional `scope` must fail loudly, not bind.
    scope: str = field(kw_only=True)
    side_effect: SideEffect = field(default=SideEffect.NONE, kw_only=True)
    timeout: float = field(default=30.0, kw_only=True)
    output_model: type[BaseModel] | None = None
    connector: Any = None  # durable.Connector for write/external effects; not part of identity

    def declaration(self) -> dict[str, Any]:
        """Declarative, code-free form used for the agent's content hash."""
        return {
            "id": self.id,
            "scope": self.scope,
            "side_effect": self.side_effect.value,
            "timeout": self.timeout,
            "input_schema": digest(self.input_model.model_json_schema()),
            "output_schema": digest(self.output_model.model_json_schema())
            if self.output_model
            else None,
        }

    def wire_schema(self) -> dict[str, Any]:
        """OpenAI-compatible tool declaration sent to the model."""
        return {
            "type": "function",
            "function": {
                "name": self.id,
                "description": self.description,
                "parameters": self.input_model.model_json_schema(),
            },
        }
