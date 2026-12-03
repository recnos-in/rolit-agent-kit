"""RunState <-> Checkpoint. Lets another worker resume exactly where a run stopped."""

from __future__ import annotations

from typing import Any

from rolit.agents.approvals import ApprovalRequest, Decision
from rolit.agents.ports import ModelToolCall
from rolit.agents.result import ProposedAction, RunState, RunStatus, Usage
from rolit.durable.types import Checkpoint
from rolit.modal.evidence import Evidence, Locator


def _evidence_to(e: Evidence) -> dict[str, Any]:
    loc = e.locator
    return {
        "source_id": e.source_id,
        "digest": e.digest,
        "citation_type": e.citation_type,
        "value": e.value,
        "producing_step": e.producing_step,
        "locator": {
            "kind": loc.kind,
            "page": loc.page,
            "char_span": list(loc.char_span) if loc.char_span else None,
            "time_range": list(loc.time_range) if loc.time_range else None,
            "job_id": loc.job_id,
            "reason": loc.reason,
        },
    }


def _evidence_from(d: dict[str, Any]) -> Evidence:
    L = d["locator"]
    loc = Locator(
        L["kind"],
        L.get("page"),
        tuple(L["char_span"]) if L.get("char_span") else None,
        tuple(L["time_range"]) if L.get("time_range") else None,
        L.get("job_id"),
        L.get("reason"),
    )
    return Evidence(
        d["source_id"], d["digest"], loc, d["citation_type"], d["value"], d["producing_step"]
    )


def to_checkpoint(state: RunState, config_version: str) -> Checkpoint:
    """Secrets never enter a checkpoint: `RunState` holds no API key by construction."""
    return Checkpoint(
        next_step=state.usage.steps,
        config_version=config_version,
        outstanding_approvals=tuple(
            {
                "run_id": a.run_id,
                "action_id": a.action_id,
                "tool_id": a.tool_id,
                "arguments": a.arguments,
                "payload_digest": a.payload_digest,
                "expires_at": a.expires_at,
                "reviewer": a.reviewer,
                "decision": a.decision.value,
            }
            for a in state.approvals
        ),
        external_ids={},
        consumed_cursor=0,
        state={
            "run_id": state.run_id,
            "session_id": state.session_id,
            "tenant_id": state.tenant_id,
            "mode": state.mode,
            "agent_hash": state.agent_hash,
            "status": state.status.value,
            "reason": state.reason,
            "messages": state.messages,
            "output": state.output,
            "remaining_seconds": state.remaining(),
            "usage": {
                "steps": state.usage.steps,
                "tool_calls": state.usage.tool_calls,
                "input_tokens": state.usage.input_tokens,
                "output_tokens": state.usage.output_tokens,
                "cost": state.usage.cost,
                "cost_state": state.usage.cost_state.value,
                "turns": state.usage._turns,
                "priced": state.usage._priced,
            },
            "evidence": [_evidence_to(e) for e in state.evidence],
            "proposed": [
                {
                    "action_id": p.action_id,
                    "tool_id": p.tool_id,
                    "arguments": p.arguments,
                    "payload_digest": p.payload_digest,
                }
                for p in state.proposed
            ],
            "pending": {
                k: {"id": c.id, "name": c.name, "arguments": c.arguments}
                for k, c in state.pending.items()
            },
            "revisions": state.revisions,
            "invalid": state.invalid,
            "effect_pending": {
                k: {"id": c.id, "name": c.name, "arguments": c.arguments}
                for k, c in state.effect_pending.items()
            },
            "reconciliations": state.reconciliations,
        },
    )


def from_checkpoint(cp: Checkpoint) -> RunState:
    import time

    from rolit.agents.result import CostState

    s = cp.state
    remaining = s.get("remaining_seconds")
    u = s["usage"]
    usage = Usage(
        u["steps"],
        u["tool_calls"],
        u["input_tokens"],
        u["output_tokens"],
        u["cost"],
        CostState(u["cost_state"]),
        u["turns"],
        u["priced"],
    )
    return RunState(
        agent_hash=s["agent_hash"],
        messages=s["messages"],
        mode=s["mode"],
        # The deadline restarts from what was left, on this worker's monotonic clock.
        deadline_at=None if remaining is None else time.monotonic() + remaining,
        run_id=s["run_id"],
        session_id=s["session_id"],
        tenant_id=s.get("tenant_id"),
        status=RunStatus(s["status"]),
        reason=s["reason"],
        usage=usage,
        output=s["output"],
        evidence=[_evidence_from(e) for e in s["evidence"]],
        proposed=[ProposedAction(**p) for p in s["proposed"]],
        approvals=[
            ApprovalRequest(
                a["run_id"],
                a["action_id"],
                a["tool_id"],
                a["arguments"],
                a["payload_digest"],
                a["expires_at"],
                a["reviewer"],
                Decision(a["decision"]),
            )
            for a in cp.outstanding_approvals
        ],
        pending={
            k: ModelToolCall(c["id"], c["name"], c["arguments"]) for k, c in s["pending"].items()
        },
        revisions=s["revisions"],
        invalid=s["invalid"],
        effect_pending={
            k: ModelToolCall(c["id"], c["name"], c["arguments"])
            for k, c in s.get("effect_pending", {}).items()
        },
        reconciliations=list(s.get("reconciliations", [])),
    )
