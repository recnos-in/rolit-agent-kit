"""The `RunStore` protocol."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from rolit.durable.types import (
    ActionIntent,
    ActionState,
    Checkpoint,
    CommitResult,
    Fire,
    FireState,
    Lease,
    NewRunEvent,
    RunEvent,
    RunRecord,
)
from rolit.memory.store import StoreCapabilities
from rolit.memory.types import Scope

PROTOCOL_VERSION = 1
TERMINAL = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True, slots=True)
class CommitRequest:
    expected_revision: int
    status: str
    checkpoint: Checkpoint
    events: Sequence[NewRunEvent] = ()


@runtime_checkable
class RunStore(Protocol):
    protocol_version: int
    capabilities: StoreCapabilities

    def create_run(
        self, scope: Scope, run_id: str, checkpoint: Checkpoint, status: str = "queued"
    ) -> RunRecord: ...
    def load_run(self, scope: Scope, run_id: str) -> RunRecord: ...
    def acquire_lease(self, scope: Scope, run_id: str, owner: str, ttl: float) -> Lease: ...
    def renew_lease(self, scope: Scope, lease: Lease, ttl: float) -> Lease: ...
    def release_lease(self, scope: Scope, lease: Lease) -> None: ...
    def commit(
        self, scope: Scope, run_id: str, request: CommitRequest, lease: Lease | None = None
    ) -> CommitResult: ...
    def events_after(
        self, scope: Scope, run_id: str, cursor: int = 0, limit: int = 1000
    ) -> list[RunEvent]: ...
    def record_intent(
        self,
        scope: Scope,
        run_id: str,
        action_key: str,
        tool: str,
        payload_digest: str,
        lease: Lease | None = None,
    ) -> ActionIntent: ...
    def update_intent(
        self,
        scope: Scope,
        run_id: str,
        action_key: str,
        state: ActionState,
        external_id: str | None = None,
        result: dict[str, Any] | None = None,
        lease: Lease | None = None,
    ) -> ActionIntent: ...
    def intents(
        self, scope: Scope, run_id: str, states: Sequence[ActionState] | None = None
    ) -> list[ActionIntent]: ...
    def claim_key(self, scope: Scope, namespace: str, key: str) -> bool: ...
    def claimed_at(self, scope: Scope, namespace: str, key: str) -> float | None: ...
    def release_key(self, scope: Scope, namespace: str, key: str) -> None: ...
    def upsert_fire(self, scope: Scope, fire: Fire) -> bool: ...
    def fires(
        self, scope: Scope, trigger: str, states: Sequence[FireState] | None = None
    ) -> list[Fire]: ...
    def delete_run(self, scope: Scope, run_id: str) -> bool: ...
    def purge_expired(self, now: float | None = None) -> int: ...
