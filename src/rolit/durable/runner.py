"""`DurableRunner`: the `Runner` with leases, checkpoints, committed events and the journal.

It composes rather than subclasses: `Runner` stays storage-free and receives a checkpointer
and an effect gateway. A worker that dies is replaced by calling `resume` from anywhere.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from rolit.agents.agent import Agent
from rolit.agents.approvals import ApprovalResponse
from rolit.agents.effects import EffectAmbiguous, EffectNeedsReconciliation
from rolit.agents.result import RunResult, RunState, RunStatus
from rolit.agents.runner import Mode, Runner
from rolit.agents.tools import Tool
from rolit.durable.checkpoint import from_checkpoint, to_checkpoint
from rolit.durable.journal import (
    ActionJournal,
    AmbiguousAction,
    Connector,
    ReconciliationRequired,
    action_key,
)
from rolit.durable.store import CommitRequest, RunStore
from rolit.durable.types import ActionState, Checkpoint, Lease, NewRunEvent
from rolit.memory.types import Scope
from rolit.modal.media import Part


class _Session:
    """Mutable per-attempt state: the lease, the expected revision and the last commit."""

    def __init__(
        self,
        store: RunStore,
        scope: Scope,
        run_id: str,
        lease: Lease,
        ttl: float,
        revision: int,
        config_version: str,
    ) -> None:
        self.store, self.scope, self.run_id = store, scope, run_id
        self.lease, self.ttl, self.revision = lease, ttl, revision
        self.config_version = config_version
        self._last: tuple[str, dict[str, Any]] | None = None
        self.journal = ActionJournal(store, scope, run_id)

    def commit(self, state: RunState) -> None:
        cp = to_checkpoint(state, self.config_version)
        snapshot = (state.status.value, cp.to_dict())
        if snapshot == self._last:
            return  # nothing changed since the last commit
        events = [
            NewRunEvent(
                "lifecycle",
                {"status": state.status.value, "reason": state.reason, "step": state.usage.steps},
            ),
            NewRunEvent(
                "usage",
                {
                    "steps": state.usage.steps,
                    "tool_calls": state.usage.tool_calls,
                    "cost_state": state.usage.cost_state.value,
                },
            ),
        ]
        if state.reconciliations:
            events.append(NewRunEvent("approval", {"reconciliation": state.reconciliations}))
        res = self.store.commit(
            self.scope,
            self.run_id,
            CommitRequest(self.revision, state.status.value, cp, events),
            self.lease,
        )
        self.revision, self._last = res.revision, snapshot
        if not state.status.terminal:
            self.lease = self.store.renew_lease(self.scope, self.lease, self.ttl)


class _JournalGateway:
    """`EffectGateway` over the action journal. The only place durable types meet the runner."""

    def __init__(self, session: _Session) -> None:
        self._s = session

    def perform(self, tool: Tool, action: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            intent = self._s.journal.execute(action, tool.connector, args, self._s.lease)
        except AmbiguousAction as exc:
            raise EffectAmbiguous(str(exc)) from exc
        except ReconciliationRequired as exc:
            raise EffectNeedsReconciliation({**asdict(exc.request), "action": action}) from exc
        if intent.state is ActionState.CONFIRMED:
            return {"status": "done", "external_id": intent.external_id, **(intent.result or {})}
        return {"status": "not_executed", "action": action}


class DurableRunner:
    def __init__(
        self,
        client_or_port: Any,
        store: RunStore,
        scope: Scope,
        *,
        worker_id: str,
        lease_ttl: float = 60.0,
    ) -> None:
        self._port, self._store, self._scope = client_or_port, store, scope
        self._worker, self._ttl = worker_id, lease_ttl

    def run(
        self,
        agent: Agent,
        *,
        session_id: str | None = None,
        inputs: list[Part | str] | None = None,
        context: dict[str, Any] | None = None,
        mode: Mode = "draft",
    ) -> RunResult:
        run_id = f"run-{uuid.uuid4()}"
        version = agent.content_hash()
        self._store.create_run(
            self._scope, run_id, Checkpoint(config_version=version), status="running"
        )
        lease = self._store.acquire_lease(self._scope, run_id, self._worker, self._ttl)
        sess = _Session(self._store, self._scope, run_id, lease, self._ttl, 0, version)
        try:
            return self._runner(sess).run(
                agent,
                session_id=session_id,
                inputs=inputs,
                context=context,
                mode=mode,
                run_id=run_id,
            )
        finally:
            self._store.release_lease(self._scope, sess.lease)

    def resume(
        self, agent: Agent, run_id: str, responses: Sequence[ApprovalResponse] = ()
    ) -> RunResult:
        """Continue a run from its committed checkpoint, on any worker."""
        lease = self._store.acquire_lease(self._scope, run_id, self._worker, self._ttl)
        rec = self._store.load_run(self._scope, run_id)
        sess = _Session(
            self._store, self._scope, run_id, lease, self._ttl, rec.revision, agent.content_hash()
        )
        state = from_checkpoint(rec.checkpoint)
        runner = self._runner(sess)
        try:
            self._recover_effects(agent, sess, state)
            result: RunResult | None = None
            if state.effect_pending:
                result = runner.settle_effects(agent, state)
            if state.status is RunStatus.AWAITING_APPROVAL and responses:
                result = runner.resume(agent, state, list(responses))
            elif state.status is RunStatus.RUNNING:
                result = runner.continue_run(agent, state)
            return result or Runner._result(state)
        finally:
            self._store.release_lease(self._scope, sess.lease)

    def _runner(self, sess: _Session) -> Runner:
        return Runner(self._port, checkpointer=sess.commit, effects=_JournalGateway(sess))

    @staticmethod
    def _recover_effects(agent: Agent, sess: _Session, state: RunState) -> None:
        """After a crash, settle unfinished intents through lookup before anything re-runs."""
        connectors: dict[str, Connector] = {
            t.connector.name: t.connector for t in agent.tools if t.connector is not None
        }
        by_key = {
            action_key(sess.scope.tenant_id, sess.run_id, cid): cid for cid in state.effect_pending
        }
        for req in sess.journal.recover(connectors, sess.lease):
            if not any(r.get("action_key") == req.action_key for r in state.reconciliations):
                state.reconciliations.append(
                    {**asdict(req), "action": by_key.get(req.action_key, "")}
                )
