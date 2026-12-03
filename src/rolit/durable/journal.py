"""Action journal: record intent, then act, then confirm. Never repeat a possibly-done effect."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Protocol

from rolit.agents.canonical import digest
from rolit.durable.store import RunStore
from rolit.durable.types import ActionIntent, ActionState, Lease
from rolit.memory.types import Scope


def action_key(tenant_id: str, run_id: str, logical_action: str) -> str:
    """Stable across retries and restarts; derived from tenant, run and logical action."""
    return hashlib.sha256(f"{tenant_id}\x00{run_id}\x00{logical_action}".encode()).hexdigest()[:40]


@dataclass(frozen=True, slots=True)
class ConnectorResult:
    external_id: str | None = None
    data: dict[str, Any] | None = None


class NotExecuted(Exception):
    """Raised by a connector when it can prove the write did not happen."""


class Connector(Protocol):
    name: str
    supports_idempotency: bool  # downstream dedupes on the key we pass
    supports_lookup: bool  # downstream can tell us whether the key's effect exists

    def execute(self, key: str, payload: dict[str, Any]) -> ConnectorResult: ...
    def lookup(self, key: str) -> ConnectorResult | None: ...


@dataclass(frozen=True, slots=True)
class ReconciliationRequest:
    """A human must say whether the effect happened (connector has no idempotency or lookup)."""

    run_id: str
    action_key: str
    tool: str
    payload_digest: str


class ReconciliationRequired(Exception):
    def __init__(self, request: ReconciliationRequest) -> None:
        super().__init__(f"action {request.action_key} needs explicit reconciliation")
        self.request = request


class AmbiguousAction(Exception):
    """The effect may have happened. Recover through `reconcile`, do not call execute again."""

    def __init__(self, intent: ActionIntent) -> None:
        super().__init__(f"action {intent.action_key} is ambiguous")
        self.intent = intent


@dataclass(slots=True)
class ActionJournal:
    store: RunStore
    scope: Scope
    run_id: str

    def execute(
        self,
        logical_action: str,
        connector: Connector,
        payload: dict[str, Any],
        lease: Lease | None,
    ) -> ActionIntent:
        key = action_key(self.scope.tenant_id, self.run_id, logical_action)
        # 1. Durable intent first: if we die after the connector accepts, recovery finds this.
        intent = self.store.record_intent(
            self.scope, self.run_id, key, connector.name, digest(payload), lease
        )
        if intent.state is ActionState.CONFIRMED:
            return intent  # already done: replay the stored outcome, do nothing
        if intent.state in (ActionState.SENT, ActionState.AMBIGUOUS):
            return self.reconcile(intent, connector, payload, lease)
        return self._attempt(intent, connector, payload, lease)

    def _attempt(
        self,
        intent: ActionIntent,
        connector: Connector,
        payload: dict[str, Any],
        lease: Lease | None,
    ) -> ActionIntent:
        key = intent.action_key
        self.store.update_intent(self.scope, self.run_id, key, ActionState.SENT, lease=lease)
        try:
            res = connector.execute(key, payload)
        except NotExecuted:
            return self.store.update_intent(
                self.scope, self.run_id, key, ActionState.FAILED, lease=lease
            )
        except Exception as exc:
            ambiguous = self.store.update_intent(
                self.scope,
                self.run_id,
                key,
                ActionState.AMBIGUOUS,
                result={"error": type(exc).__name__},
                lease=lease,
            )
            raise AmbiguousAction(ambiguous) from exc
        return self.store.update_intent(
            self.scope, self.run_id, key, ActionState.CONFIRMED, res.external_id, res.data, lease
        )

    def reconcile(
        self,
        intent: ActionIntent,
        connector: Connector,
        payload: dict[str, Any] | None,
        lease: Lease | None,
    ) -> ActionIntent:
        """Settle a SENT or AMBIGUOUS intent without blindly repeating it."""
        key = intent.action_key
        if connector.supports_lookup:
            found = connector.lookup(key)
            if found is not None:  # it happened: record it, do not repeat
                return self.store.update_intent(
                    self.scope,
                    self.run_id,
                    key,
                    ActionState.CONFIRMED,
                    found.external_id,
                    found.data,
                    lease,
                )
            if payload is None:
                return intent
            # Authoritative "not found": safe to attempt again with the same key.
            return self._attempt(intent, connector, payload, lease)
        if connector.supports_idempotency and payload is not None:
            # Downstream dedupes on the key, so resending the same key and payload is safe.
            return self._attempt(intent, connector, payload, lease)
        raise ReconciliationRequired(
            ReconciliationRequest(self.run_id, key, intent.tool, intent.payload_digest)
        )

    def resolve_manually(
        self, action_key_: str, happened: bool, external_id: str | None, lease: Lease | None
    ) -> ActionIntent:
        """A reviewer's answer to a `ReconciliationRequest`."""
        state = ActionState.CONFIRMED if happened else ActionState.FAILED
        return self.store.update_intent(
            self.scope,
            self.run_id,
            action_key_,
            state,
            external_id,
            {"resolved_by": "reviewer"},
            lease,
        )

    def recover(
        self, connectors: dict[str, Connector], lease: Lease | None
    ) -> list[ReconciliationRequest]:
        """After a crash: settle every unfinished intent. Returns those needing a human."""
        needs_human: list[ReconciliationRequest] = []
        pending = self.store.intents(
            self.scope, self.run_id, [ActionState.SENT, ActionState.AMBIGUOUS]
        )
        for intent in pending:
            connector = connectors.get(intent.tool)
            if connector is None:
                continue
            try:
                self.reconcile(intent, connector, None, lease)
            except ReconciliationRequired as exc:
                needs_human.append(exc.request)
        return needs_human
