"""The `SessionStore` protocol, typed errors and capability declarations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from rolit.memory.types import AppendResult, Event, Fact, NewEvent, Scope, Session, Summary

PROTOCOL_VERSION = 1


class SessionStoreError(Exception):
    """Base class for store errors."""


class SessionNotFound(SessionStoreError):
    """Also raised for another tenant's session, revealing nothing about it."""


class RevisionConflict(SessionStoreError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"expected revision {expected}, found {actual}")
        self.expected, self.actual = expected, actual


class SessionExists(SessionStoreError):
    pass


class SchemaNotMigrated(SessionStoreError):
    pass


class MissingCapabilityError(SessionStoreError):
    pass


@dataclass(frozen=True, slots=True)
class StoreCapabilities:
    persistent_writes: bool = False
    event_replay: bool = False
    fenced_leases: bool = False


@dataclass(frozen=True, slots=True)
class Retention:
    """`max_age_seconds=None` keeps sessions and runs until deleted explicitly."""

    max_age_seconds: float | None = None


@runtime_checkable
class SessionStore(Protocol):
    protocol_version: int
    capabilities: StoreCapabilities
    retention: Retention

    def create_session(self, scope: Scope, session_id: str) -> Session: ...
    def load_session(self, scope: Scope, session_id: str) -> Session: ...
    def delete_session(self, scope: Scope, session_id: str) -> bool: ...
    def events_after(
        self, scope: Scope, session_id: str, cursor: int = 0, limit: int = 1000
    ) -> list[Event]: ...
    def append(
        self,
        scope: Scope,
        session_id: str,
        *,
        op_id: str,
        expected_revision: int,
        events: Sequence[NewEvent] = (),
        facts: Mapping[str, Fact] | None = None,
        summary: Summary | None = None,
    ) -> AppendResult: ...
    def purge_expired(self, now: float | None = None) -> int: ...


def require_capabilities(store: SessionStore, *needed: str) -> None:
    """Fail at startup, naming the missing capability (not at the first write)."""
    for name in needed:
        if not getattr(store.capabilities, name, False):
            raise MissingCapabilityError(
                f"{type(store).__name__} does not declare required capability {name!r}"
            )
