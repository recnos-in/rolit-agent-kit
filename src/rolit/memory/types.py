"""Records shared by every session store. JSON-serializable and schema-versioned."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class Scope:
    """Tenant (and optional project) resolved from the authenticated key, never from input."""

    tenant_id: str
    project_id: str = ""


@dataclass(frozen=True, slots=True)
class Fact:
    value: Any
    evidence_refs: tuple[str, ...] = ()
    verified: bool = False


@dataclass(frozen=True, slots=True)
class Summary:
    """A compaction. Stored apart from events and verified facts; never replaces them."""

    version: int
    text: str
    covers_through_seq: int


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    type: str
    payload: dict[str, Any]
    op_id: str
    created_at: float


@dataclass(frozen=True, slots=True)
class NewEvent:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    scope: Scope
    revision: int
    last_seq: int
    facts: dict[str, Fact]
    summary: Summary | None
    created_at: float


@dataclass(frozen=True, slots=True)
class AppendResult:
    revision: int
    last_seq: int
    deduplicated: bool = False
