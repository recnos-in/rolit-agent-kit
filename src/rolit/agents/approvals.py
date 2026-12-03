"""Approvals bound to run, action, payload digest and expiry."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from rolit.agents.canonical import digest
from rolit.agents.tools import SideEffect


class Decision(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    VOID = "void"  # superseded by an edit or an expiry


@dataclass(slots=True)
class ApprovalRequest:
    run_id: str
    action_id: str
    tool_id: str
    arguments: dict[str, Any]
    payload_digest: str
    expires_at: float  # wall-clock epoch seconds
    reviewer: str | None = None
    decision: Decision = Decision.PENDING

    def expired(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) >= self.expires_at


def payload_digest(tool_id: str, arguments: dict[str, Any]) -> str:
    return digest({"tool": tool_id, "arguments": arguments})


@dataclass(frozen=True, slots=True)
class ApprovalResponse:
    """A reviewer's answer. `edited_arguments` voids the original and re-requests approval."""

    action_id: str
    approve: bool
    reviewer: str
    payload_digest: str  # the digest the reviewer saw; a mismatch is never honored
    edited_arguments: dict[str, Any] | None = None
    tenant_id: str | None = None  # the reviewer's tenant; must match a tenant-bound run


class ApprovalPolicy(Protocol):
    def requires_approval(self, side_effect: SideEffect) -> bool: ...
    @property
    def ttl_seconds(self) -> float: ...


@dataclass(frozen=True, slots=True)
class RequireApproval:
    side_effects: frozenset[SideEffect] = field(
        default_factory=lambda: frozenset({SideEffect.EXTERNAL})
    )
    ttl_seconds: float = 3600.0

    def requires_approval(self, side_effect: SideEffect) -> bool:
        return side_effect in self.side_effects
