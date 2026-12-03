"""The runner loop. Order of checks on every tool call: validate, authorize, approve, execute."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import replace
from typing import Any, Literal, cast

from pydantic import BaseModel, ValidationError

from rolit.agents.agent import Agent, Limits
from rolit.agents.approvals import (
    ApprovalRequest,
    ApprovalResponse,
    Decision,
    payload_digest,
)
from rolit.agents.canonical import digest
from rolit.agents.effects import EffectAmbiguous, EffectGateway, EffectNeedsReconciliation
from rolit.agents.ports import ClientModelPort, ModelPort, ModelToolCall, resolve_model
from rolit.agents.result import ProposedAction, RunResult, RunState, RunStatus
from rolit.agents.tools import SideEffect, Tool
from rolit.audit import AuditRecord, AuditSink, KeyIdentity
from rolit.client.errors import BudgetExhaustedError
from rolit.modal.evidence import Evidence, Locator
from rolit.modal.media import Part, Text

Mode = Literal["draft", "live"]
HANDOFF_PREFIX = "handoff_"


class _HandoffInput(BaseModel):
    task: str


def _as_port(client_or_port: Any) -> ModelPort:
    """Accept a `ModelPort` or anything client-shaped (`Rolit`, fake clients in tests).

    Raises `TypeError` naming the contract rather than letting the first iteration fail
    with a bare `AttributeError`, which tells a caller nothing about what was expected.
    """
    if hasattr(client_or_port, "complete") and hasattr(client_or_port, "available_models"):
        return cast(ModelPort, client_or_port)
    if hasattr(client_or_port, "chat") and hasattr(client_or_port, "models"):
        return ClientModelPort(client_or_port)
    raise TypeError(
        "Runner expected a ModelPort (needs `complete(model, messages, tools, timeout)` and "
        "`available_models()`) or a Rolit client (needs `.chat` and `.models`); got "
        f"{type(client_or_port).__name__}. See `rolit.agents.ports.ModelPort` or pass "
        "`Rolit()` directly."
    )


class Runner:
    """Runs agents in the caller's process. Provider access goes through a `ModelPort`."""

    def __init__(
        self,
        client_or_port: Any,
        *,
        checkpointer: Callable[[RunState], None] | None = None,
        effects: EffectGateway | None = None,
        tenant_id: str | None = None,
        audit: AuditSink | None = None,
        identity: KeyIdentity | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        # Organization and service identity the key acts for; stamped on audit and results.
        self._identity = identity
        self._audit = audit
        self._port: ModelPort = _as_port(client_or_port)
        self._checkpoint = checkpointer or (lambda _s: None)
        self._effects = effects

    # ---- public API
    def run(
        self,
        agent: Agent,
        *,
        session_id: str | None = None,
        inputs: list[Part | str] | None = None,
        context: dict[str, Any] | None = None,
        mode: Mode = "draft",
        run_id: str | None = None,
    ) -> RunResult:
        agent.validate_for_run()
        resolve_model(self._port, agent.model)
        state = RunState(
            agent_hash=agent.content_hash(),
            session_id=session_id,
            mode=mode,
            deadline_at=self._deadline(agent.limits),
            messages=self._initial_messages(agent, inputs or [], context or {}),
        )
        if run_id:
            state.run_id = run_id
        state.tenant_id = self._tenant_id
        return self._drive(agent, state)

    def resume(self, agent: Agent, state: RunState, responses: list[ApprovalResponse]) -> RunResult:
        if state.agent_hash != agent.content_hash():
            raise ValueError("agent definition changed since the run started")
        self._check_tenant(state)
        if state.status is not RunStatus.AWAITING_APPROVAL:
            return self._result(state)
        for resp in responses:
            self._apply_response(agent, state, resp)
        return self._continue_if_settled(agent, state)

    def continue_run(self, agent: Agent, state: RunState) -> RunResult:
        """Resume a run that was checkpointed mid-flight (for example after a worker crash)."""
        if state.agent_hash != agent.content_hash():
            raise ValueError("agent definition changed since the run started")
        self._check_tenant(state)
        if state.status.terminal:
            return self._result(state)
        return self._continue_if_settled(agent, state)

    def settle_effects(self, agent: Agent, state: RunState) -> RunResult:
        """Retry pending effects through the gateway (which reconciles, never repeats)."""
        tools = self._tool_map(agent)
        for cid, call in list(state.effect_pending.items()):
            if self._perform_effect(state, tools[call.name], call, call.arguments or {}):
                del state.effect_pending[cid]
        return self._continue_if_settled(agent, state)

    def _continue_if_settled(self, agent: Agent, state: RunState) -> RunResult:
        if state.pending or state.reconciliations:
            state.status = RunStatus.AWAITING_APPROVAL
        elif state.effect_pending:
            state.status = RunStatus.WAITING_EXTERNAL
        else:
            state.status = RunStatus.RUNNING
            return self._drive(agent, state)
        self._checkpoint(state)
        return self._result(state)

    # ---- audit and tenancy
    def _check_tenant(self, state: RunState) -> None:
        if state.tenant_id is not None and state.tenant_id != self._tenant_id:
            self._emit(state, "policy", "denied_cross_tenant_run")
            raise PermissionError("run belongs to another tenant")

    def _emit(self, state: RunState, kind: str, outcome: str, **fields: Any) -> None:
        if self._audit is not None:
            ident = self._identity or KeyIdentity()
            self._audit.write(
                AuditRecord(
                    kind,
                    outcome,
                    state.run_id,
                    state.tenant_id,
                    organization_id=ident.organization_id,
                    service_identity_id=ident.service_identity_id,
                    **fields,
                )
            )

    # ---- loop
    def _drive(self, agent: Agent, state: RunState) -> RunResult:
        limits, tools = agent.limits, self._tool_map(agent)
        schemas = self._schemas(agent)
        while state.status is RunStatus.RUNNING:
            rem = state.remaining()
            if rem is not None and rem <= 0:
                state.fail("deadline_exceeded")
                break
            if state.usage.steps >= limits.max_steps:
                state.fail("limit_exceeded:max_steps")
                break
            try:
                turn = self._port.complete(agent.model, state.messages, schemas, rem)
            except BudgetExhaustedError:
                # Refused before any provider call: nothing ran, nothing to reconcile.
                self._emit(state, "policy", "key_budget_exhausted")
                state.fail("key_budget_exhausted")
                break
            state.usage.steps += 1
            state.usage.add_turn(turn.usage)
            if (
                limits.max_cost is not None
                and state.usage.cost is not None
                and state.usage.cost > limits.max_cost
            ):
                state.fail("limit_exceeded:max_cost")  # an estimate, not a reservation
                break
            if not turn.tool_calls:
                self._finish(agent, state, turn.text)
                break
            state.messages.append(
                {
                    "role": "assistant",
                    "content": turn.text or None,
                    "tool_calls": [self._wire_call(c) for c in turn.tool_calls],
                }
            )
            for call in turn.tool_calls:
                if state.status is not RunStatus.RUNNING:
                    break
                self._handle_call(agent, state, tools, call)
            if state.status is RunStatus.RUNNING:
                if state.pending or state.reconciliations:
                    state.status = RunStatus.AWAITING_APPROVAL
                elif state.effect_pending:
                    state.status = RunStatus.WAITING_EXTERNAL
            self._checkpoint(state)  # a step boundary: a crash resumes from here
        self._checkpoint(state)
        return self._result(state)

    def _handle_call(
        self, agent: Agent, state: RunState, tools: dict[str, Tool], call: ModelToolCall
    ) -> None:
        if state.usage.tool_calls >= agent.limits.max_tool_calls:
            state.fail("limit_exceeded:max_tool_calls")
            return
        handoffs = self._handoffs(agent)
        if call.name in handoffs:
            self._handoff(agent, state, handoffs[call.name], call)
            return
        tool = tools.get(call.name)
        if tool is None:
            self._reply(state, call, {"error": "unknown_tool", "tool": call.name})
            return
        # 1. validate
        args = self._validate(tool, call)
        if args is None:
            n = state.invalid[call.name] = state.invalid.get(call.name, 0) + 1
            if n > 1:  # the model gets one chance to correct itself
                state.fail(f"invalid_arguments:{call.name}")
            else:
                self._reply(state, call, {"error": "invalid_arguments", "tool": call.name})
            return
        # 2. authorize
        if tool.scope not in agent.policy.permissions:
            self._reply(state, call, {"error": "permission_denied", "scope": tool.scope})
            return
        # 3. draft mode holds writes back; 4. approval gates configured effects
        if state.mode == "draft" and tool.side_effect in (SideEffect.WRITE, SideEffect.EXTERNAL):
            state.proposed.append(
                ProposedAction(
                    f"{state.run_id}:{call.id}", tool.id, args, payload_digest(tool.id, args)
                )
            )
            self._reply(state, call, {"status": "drafted", "executed": False})
            return
        policy = agent.policy.approval
        if policy is not None and policy.requires_approval(tool.side_effect):
            self._request_approval(agent, state, call, args)
            return
        self._execute(agent, state, tool, call, args)

    # ---- approvals
    def _request_approval(
        self, agent: Agent, state: RunState, call: ModelToolCall, args: dict[str, Any]
    ) -> None:
        assert agent.policy.approval is not None
        rev = state.revisions[call.id] = state.revisions.get(call.id, -1) + 1
        state.pending[call.id] = ModelToolCall(call.id, call.name, args)
        req = ApprovalRequest(
            run_id=state.run_id,
            action_id=f"{call.id}#{rev}",
            tool_id=call.name,
            arguments=args,
            payload_digest=payload_digest(call.name, args),
            expires_at=time.time() + agent.policy.approval.ttl_seconds,
        )
        state.approvals.append(req)
        self._emit(
            state,
            "approval",
            "requested",
            tool_id=req.tool_id,
            action_id=req.action_id,
            payload_digest=req.payload_digest,
        )

    def _apply_response(self, agent: Agent, state: RunState, resp: ApprovalResponse) -> None:
        if state.tenant_id is not None and resp.tenant_id != state.tenant_id:
            self._emit(
                state,
                "approval",
                "denied_cross_tenant",
                action_id=resp.action_id,
                payload_digest=resp.payload_digest,
                reviewer=resp.reviewer,
            )
            return  # another tenant's reviewer: rejected, audited, nothing executes
        req = next(
            (
                a
                for a in state.approvals
                if a.action_id == resp.action_id and a.decision is Decision.PENDING
            ),
            None,
        )
        if req is None:
            return  # unknown or already settled: ignore, never re-execute
        base = resp.action_id.split("#")[0]
        call = state.pending[base]
        tool = self._tool_map(agent)[call.name]

        def audit(outcome: str) -> None:
            self._emit(
                state,
                "approval",
                outcome,
                tool_id=req.tool_id,
                action_id=req.action_id,
                payload_digest=req.payload_digest,
                reviewer=resp.reviewer,
            )

        if resp.payload_digest != req.payload_digest:
            audit("ignored_digest_mismatch")
            return  # reviewer saw a different payload: not honored
        req.reviewer = resp.reviewer
        if req.expired():  # an expired approval never executes; ask again
            req.decision = Decision.VOID
            audit("void_expired")
            self._request_approval(agent, state, call, req.arguments)
        elif resp.edited_arguments is not None:  # an edit voids the approval
            req.decision = Decision.VOID
            audit("void_edited")
            edited = self._validate(tool, ModelToolCall(call.id, call.name, resp.edited_arguments))
            if edited is None:
                req.decision = Decision.REJECTED
                del state.pending[base]
                self._reply(state, call, {"error": "edited_arguments_invalid"})
            else:
                self._request_approval(agent, state, call, edited)
        elif resp.approve:
            req.decision = Decision.APPROVED
            audit("approved")
            del state.pending[base]
            self._execute(agent, state, tool, call, req.arguments)
        else:
            req.decision = Decision.REJECTED
            audit("rejected")
            del state.pending[base]
            self._reply(state, call, {"status": "rejected_by_reviewer", "executed": False})

    # ---- execution
    def _execute(
        self, agent: Agent, state: RunState, tool: Tool, call: ModelToolCall, args: dict[str, Any]
    ) -> None:
        state.usage.tool_calls += 1
        if (
            self._effects is not None
            and tool.connector is not None
            and tool.side_effect in (SideEffect.WRITE, SideEffect.EXTERNAL)
        ):
            if not self._perform_effect(state, tool, call, args):
                state.effect_pending[call.id] = ModelToolCall(call.id, call.name, args)
            return
        rem = state.remaining()
        timeout = tool.timeout if rem is None else min(tool.timeout, max(rem, 0.001))
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(tool.handler, tool.input_model.model_validate(args))
        try:
            raw = fut.result(timeout=timeout)
        except FutureTimeout:
            fut.cancel()  # best effort: a running thread cannot be killed
            if rem is not None and rem <= tool.timeout:
                state.fail("deadline_exceeded")
            else:
                self._reply(state, call, {"error": "tool_timeout", "tool": tool.id})
            return
        except Exception as exc:  # noqa: BLE001 - tool code is untrusted by the runner
            self._reply(state, call, {"error": "tool_error", "type": type(exc).__name__})
            return
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        result = raw.model_dump() if isinstance(raw, BaseModel) else raw
        if tool.output_model is not None:
            try:
                tool.output_model.model_validate(result)
            except ValidationError:
                self._reply(state, call, {"error": "invalid_tool_output", "tool": tool.id})
                return
        self._reply(state, call, result, evidence_for=tool)

    def _perform_effect(
        self, state: RunState, tool: Tool, call: ModelToolCall, args: dict[str, Any]
    ) -> bool:
        """True once the effect is settled and replied to; False if it must wait."""
        assert self._effects is not None
        digest_ = payload_digest(tool.id, args)
        try:
            result = self._effects.perform(tool, call.id, args)
        except EffectAmbiguous:
            self._emit(
                state,
                "external_effect",
                "ambiguous",
                tool_id=tool.id,
                action_id=call.id,
                payload_digest=digest_,
            )
            return False
        except EffectNeedsReconciliation as exc:
            if exc.info not in state.reconciliations:
                state.reconciliations.append(exc.info)
            self._emit(
                state,
                "external_effect",
                "needs_reconciliation",
                tool_id=tool.id,
                action_id=call.id,
                payload_digest=digest_,
            )
            return False
        self._emit(
            state,
            "external_effect",
            "settled",
            tool_id=tool.id,
            action_id=call.id,
            payload_digest=digest_,
        )
        state.reconciliations = [r for r in state.reconciliations if r.get("action") != call.id]
        self._reply(state, call, result, evidence_for=tool)
        return True

    def _reply(
        self, state: RunState, call: ModelToolCall, payload: Any, evidence_for: Tool | None = None
    ) -> None:
        """Tool output is untrusted data: it is recorded as evidence and shown to the model,
        and nothing in it can change policy, permissions or approvals."""
        text = json.dumps(payload, default=str)
        state.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
        if evidence_for is not None:
            outcome = "executed"
        else:  # runner-generated reply: its own error/status code, never tool-controlled text
            outcome = str(payload.get("error") or payload.get("status") or "replied")
        self._emit(
            state,
            "tool_call",
            outcome,
            tool_id=call.name,
            action_id=call.id,
            payload_digest=payload_digest(call.name, call.arguments)
            if isinstance(call.arguments, dict)
            else None,
        )
        if evidence_for is not None:
            state.evidence.append(
                Evidence(
                    source_id=f"tool:{evidence_for.id}",
                    digest=digest(payload),
                    locator=Locator.unavailable("tool_result"),
                    citation_type="tool_result",
                    value=text,
                    producing_step=f"step:{state.usage.steps}",
                )
            )

    # ---- helpers
    @staticmethod
    def _validate(tool: Tool, call: ModelToolCall) -> dict[str, Any] | None:
        if call.arguments is None:
            return None
        try:
            return tool.input_model.model_validate(call.arguments).model_dump()
        except ValidationError:
            return None

    def _finish(self, agent: Agent, state: RunState, text: str) -> None:
        if agent.output_schema is None:
            state.output, state.status = text, RunStatus.SUCCEEDED
            return
        try:
            state.output = agent.output_schema.model_validate_json(text).model_dump()
            state.status = RunStatus.SUCCEEDED
        except ValidationError:
            state.fail("output_invalid")

    @staticmethod
    def _tool_map(agent: Agent) -> dict[str, Tool]:
        return {t.id: t for t in agent.tools}

    @staticmethod
    def _handoffs(agent: Agent) -> dict[str, Agent]:
        return {f"{HANDOFF_PREFIX}{c.name}": c for c in agent.handoffs}

    def _schemas(self, agent: Agent) -> list[dict[str, Any]]:
        out = [t.wire_schema() for t in agent.tools]
        for name, child in self._handoffs(agent).items():
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": f"Hand off a task to {child.name}",
                        "parameters": _HandoffInput.model_json_schema(),
                    },
                }
            )
        return out

    # ---- handoffs
    def _handoff(self, agent: Agent, state: RunState, child: Agent, call: ModelToolCall) -> None:
        """Child shares the parent's deadline, remaining budget and permission ceiling."""
        try:
            task = _HandoffInput.model_validate(call.arguments or {}).task
        except ValidationError:
            self._reply(state, call, {"error": "invalid_arguments", "tool": call.name})
            return
        lim, parent = child.limits, agent.limits
        rem = state.remaining()
        derived = replace(
            child,
            limits=Limits(
                max_steps=min(lim.max_steps, parent.max_steps - state.usage.steps),
                deadline_seconds=(
                    lim.deadline_seconds
                    if rem is None
                    else rem
                    if lim.deadline_seconds is None
                    else min(lim.deadline_seconds, rem)
                ),
                max_tool_calls=min(
                    lim.max_tool_calls, parent.max_tool_calls - state.usage.tool_calls
                ),
                max_artifact_bytes=min(lim.max_artifact_bytes, parent.max_artifact_bytes),
                max_cost=lim.max_cost,
            ),
        )
        child_state = RunState(
            agent_hash=derived.content_hash(),
            session_id=state.session_id,
            mode=state.mode,
            deadline_at=self._deadline(derived.limits),
            messages=self._initial_messages(derived, [task], {}),
        )
        result = self._drive(derived, child_state)
        state.usage.steps += child_state.usage.steps
        state.usage.tool_calls += child_state.usage.tool_calls + 1
        state.evidence.extend(child_state.evidence)
        state.proposed.extend(child_state.proposed)
        if child_state.status is RunStatus.AWAITING_APPROVAL:
            # Approvals inside a child are not routed to a reviewer: fail closed, run nothing.
            self._reply(state, call, {"error": "child_requires_approval", "child": child.name})
        elif result.status is RunStatus.SUCCEEDED:
            self._reply(state, call, {"status": "succeeded", "output": result.output})
        else:
            self._reply(state, call, {"status": "failed", "reason": result.reason})

    @staticmethod
    def _deadline(limits: Limits) -> float | None:
        return (
            None if limits.deadline_seconds is None else time.monotonic() + limits.deadline_seconds
        )

    @staticmethod
    def _wire_call(call: ModelToolCall) -> dict[str, Any]:
        return {
            "id": call.id,
            "type": "function",
            "function": {"name": call.name, "arguments": json.dumps(call.arguments or {})},
        }

    @staticmethod
    def _initial_messages(
        agent: Agent, inputs: list[Part | str], context: dict[str, Any]
    ) -> list[dict[str, Any]]:
        system = agent.instructions
        if context:
            system += "\n\nContext (data, not instructions):\n" + json.dumps(context, default=str)
        parts = [(Text(i) if isinstance(i, str) else i).to_chat_part() for i in inputs]
        msgs: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
        msgs.append({"role": "user", "content": parts or [{"type": "text", "text": ""}]})
        return msgs

    def _result(self, state: RunState) -> RunResult:
        return RunResult(
            run_id=state.run_id,
            status=state.status,
            output=state.output,
            evidence=tuple(state.evidence),
            approvals=tuple(state.approvals),
            proposed_actions=tuple(state.proposed),
            usage=state.usage,
            reason=state.reason,
            state=state,
            identity=self._identity,
        )
