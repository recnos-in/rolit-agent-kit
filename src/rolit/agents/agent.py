"""Versioned agent definition with a stable content hash."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from rolit.agents.approvals import ApprovalPolicy
from rolit.agents.canonical import digest
from rolit.agents.tools import SideEffect, Tool


class PolicyError(ValueError):
    """The agent definition or run configuration is unsafe; raised before anything executes."""


class HandoffError(PolicyError):
    """A child agent would widen its parent's permissions."""


@dataclass(frozen=True, slots=True)
class Limits:
    max_steps: int = 8
    deadline_seconds: float | None = 60.0
    max_tool_calls: int = 16
    max_artifact_bytes: int = 25_000_000
    max_cost: float | None = None  # advisory estimate; the key's backend budget is the hard cap

    def declaration(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "deadline_seconds": self.deadline_seconds,
            "max_tool_calls": self.max_tool_calls,
            "max_artifact_bytes": self.max_artifact_bytes,
            "max_cost": self.max_cost,
        }


@dataclass(frozen=True, slots=True)
class Policy:
    """`permissions` is the scope ceiling; `approval` gates configured side effects."""

    permissions: frozenset[str] = frozenset()
    approval: ApprovalPolicy | None = None

    def declaration(self) -> dict[str, Any]:
        return {
            "permissions": sorted(self.permissions),
            "approval": None
            if self.approval is None
            else {"type": type(self.approval).__name__, "ttl_seconds": self.approval.ttl_seconds},
        }


@dataclass(frozen=True, slots=True)
class Agent:
    name: str
    version: str
    model: str
    workflow: str = ""
    instructions: str = ""
    tools: tuple[Tool, ...] = ()
    output_schema: type[BaseModel] | None = None
    policy: Policy = field(default_factory=Policy)
    limits: Limits = field(default_factory=Limits)
    handoffs: tuple[Agent, ...] = ()

    def __post_init__(self) -> None:
        for child in self.handoffs:
            self._check_handoff(child)

    def _check_handoff(self, child: Agent) -> None:
        """A child never widens the parent's tool permissions (rejected before any run)."""
        parent_tools = {t.id for t in self.tools}
        extra_tools = {t.id for t in child.tools} - parent_tools
        extra_scopes = child.policy.permissions - self.policy.permissions
        if extra_tools or extra_scopes:
            raise HandoffError(
                f"handoff to {child.name!r} widens parent permissions "
                f"(tools={sorted(extra_tools)}, scopes={sorted(extra_scopes)})"
            )

    def declaration(self) -> dict[str, Any]:
        """Declarative form: tool IDs and schema digests, never code."""
        return {
            "name": self.name,
            "version": self.version,
            "workflow": self.workflow,
            "model": self.model,
            "instructions": self.instructions,
            "tools": sorted((t.declaration() for t in self.tools), key=lambda d: d["id"]),
            "output_schema": digest(self.output_schema.model_json_schema())
            if self.output_schema
            else None,
            "policy": self.policy.declaration(),
            "limits": self.limits.declaration(),
            "handoffs": sorted(h.content_hash() for h in self.handoffs),
        }

    def content_hash(self) -> str:
        return digest(self.declaration())

    def validate_for_run(self) -> None:
        """Fail closed: an external tool with no approval policy never starts."""
        if self.policy.approval is None:
            external = [t.id for t in self.tools if t.side_effect is SideEffect.EXTERNAL]
            if external:
                raise PolicyError(
                    f"tools {external} are classified external but the agent has no approval policy"
                )
        for child in self.handoffs:
            child.validate_for_run()
