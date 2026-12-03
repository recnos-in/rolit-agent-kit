"""How the runner performs write and external effects durably, without knowing about storage."""

from __future__ import annotations

from typing import Any, Protocol

from rolit.agents.tools import Tool


class EffectAmbiguous(Exception):
    """The effect may have happened. Recovery looks it up; it is never blindly repeated."""


class EffectNeedsReconciliation(Exception):
    """Nothing can tell whether it happened: a human must say so."""

    def __init__(self, info: dict[str, Any]) -> None:
        super().__init__("explicit reconciliation required")
        self.info = info


class EffectGateway(Protocol):
    def perform(self, tool: Tool, action: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run `tool`'s connector once for the logical `action`; returns its result data.

        Repeating a call with the same `action` and payload must never repeat the effect.
        """
        ...
