"""Run state and result types."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from rolit.agents.approvals import ApprovalRequest
from rolit.agents.ports import ModelToolCall
from rolit.audit.records import KeyIdentity
from rolit.modal.evidence import Evidence


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_EXTERNAL = "waiting_external"
    AWAITING_APPROVAL = "awaiting_approval"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)


class CostState(str, Enum):
    KNOWN = "known"
    ESTIMATED = "estimated"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class Usage:
    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = None
    cost_state: CostState = CostState.PENDING
    _turns: int = 0
    _priced: int = 0

    def add_turn(self, usage: dict[str, Any] | None) -> None:
        self._turns += 1
        usage = usage or {}
        self.input_tokens += int(usage.get("prompt_tokens") or 0)
        self.output_tokens += int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if isinstance(cost, int | float):
            self._priced += 1
            self.cost = (self.cost or 0.0) + float(cost)
        # A missing cost is never reported as zero (spec: Cost not reported).
        if self._priced == self._turns:
            self.cost_state = CostState.KNOWN
        else:
            self.cost, self.cost_state = None, CostState.UNAVAILABLE


@dataclass(slots=True)
class ProposedAction:
    """A write or external effect held back in draft mode."""

    action_id: str
    tool_id: str
    arguments: dict[str, Any]
    payload_digest: str


@dataclass(slots=True)
class RunState:
    """Everything needed to resume. WS4 persists this as a checkpoint."""

    agent_hash: str
    messages: list[dict[str, Any]]
    mode: str
    deadline_at: float | None  # monotonic
    run_id: str = field(default_factory=lambda: f"run-{uuid.uuid4()}")
    session_id: str | None = None
    status: RunStatus = RunStatus.RUNNING
    reason: str | None = None
    usage: Usage = field(default_factory=Usage)
    evidence: list[Evidence] = field(default_factory=list)
    proposed: list[ProposedAction] = field(default_factory=list)
    approvals: list[ApprovalRequest] = field(default_factory=list)
    pending: dict[str, ModelToolCall] = field(default_factory=dict)  # base action id -> call
    revisions: dict[str, int] = field(default_factory=dict)
    invalid: dict[str, int] = field(default_factory=dict)
    effect_pending: dict[str, ModelToolCall] = field(default_factory=dict)
    reconciliations: list[dict[str, Any]] = field(default_factory=list)
    output: Any = None
    tenant_id: str | None = None  # set when the run is bound to a tenant

    def remaining(self) -> float | None:
        return None if self.deadline_at is None else self.deadline_at - time.monotonic()

    def fail(self, reason: str) -> None:
        self.status, self.reason = RunStatus.FAILED, reason


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    status: RunStatus
    output: Any
    evidence: tuple[Evidence, ...]
    approvals: tuple[ApprovalRequest, ...]
    proposed_actions: tuple[ProposedAction, ...]
    usage: Usage
    reason: str | None = None
    state: RunState | None = field(default=None, repr=False)
    identity: KeyIdentity | None = None  # organization and service identity, when configured
