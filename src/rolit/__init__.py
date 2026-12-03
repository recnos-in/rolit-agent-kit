"""Rolit Agent Kit: typed client, agent runner and evals for the Rolit APIs.

The agent-building surface is importable from the top level so that an agent (or a
person) can discover it from ``import rolit`` alone::

    from rolit import Agent, Runner, Tool

Imports stay lazy: ``import rolit`` costs nothing beyond this module.
"""

from __future__ import annotations

__version__ = "0.0.0.dev0"

# name -> module that defines it. `dir()` and `from rolit import X` both use this table.
_EXPORTS: dict[str, str] = {
    "Rolit": "rolit.client.clients",
    "AsyncRolit": "rolit.client.clients",
    "Agent": "rolit.agents.agent",
    "Limits": "rolit.agents.agent",
    "Policy": "rolit.agents.agent",
    "HandoffError": "rolit.agents.agent",
    "PolicyError": "rolit.agents.agent",
    "Runner": "rolit.agents.runner",
    "Tool": "rolit.agents.tools",
    "SideEffect": "rolit.agents.tools",
    "ApprovalRequest": "rolit.agents.approvals",
    "ApprovalResponse": "rolit.agents.approvals",
    "Decision": "rolit.agents.approvals",
    "RequireApproval": "rolit.agents.approvals",
    "RunResult": "rolit.agents.result",
    "RunStatus": "rolit.agents.result",
    "ModelPort": "rolit.agents.ports",
    "ModelTurn": "rolit.agents.ports",
    "ModelToolCall": "rolit.agents.ports",
    "ClientModelPort": "rolit.agents.ports",
}

__all__ = [
    "Agent",
    "ApprovalRequest",
    "ApprovalResponse",
    "AsyncRolit",
    "ClientModelPort",
    "Decision",
    "HandoffError",
    "Limits",
    "ModelPort",
    "ModelToolCall",
    "ModelTurn",
    "Policy",
    "PolicyError",
    "RequireApproval",
    "Rolit",
    "RunResult",
    "RunStatus",
    "Runner",
    "SideEffect",
    "Tool",
    "__version__",
]


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(
            f"module 'rolit' has no attribute {name!r}. "
            f"Agent building: {sorted(_EXPORTS)}. See README for a complete example."
        )
    from importlib import import_module

    return getattr(import_module(module), name)


def __dir__() -> list[str]:
    return sorted(__all__)
