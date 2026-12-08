"""Durable run records. Versioned, JSON-serializable, tolerant of newer writers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

EVENT_SCHEMA_VERSION = 1
CHECKPOINT_SCHEMA_VERSION = 1


class EventType(str, Enum):
    """Known types. A reader must tolerate strings outside this set (newer writers)."""

    LIFECYCLE = "lifecycle"
    TEXT = "text"
    TOOL = "tool"
    ARTIFACT = "artifact"
    APPROVAL = "approval"
    USAGE = "usage"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Lease:
    run_id: str
    owner: str
    token: int  # fencing token: strictly increases on every acquisition
    expires_at: float


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """What a different worker needs to resume. Unknown fields round-trip in `extra`."""

    next_step: int = 0
    config_version: str = ""
    outstanding_approvals: tuple[dict[str, Any], ...] = ()
    external_ids: dict[str, str] = field(default_factory=dict)
    consumed_cursor: int = 0
    state: dict[str, Any] = field(default_factory=dict)  # runner state, see checkpoint.py
    schema_version: int = CHECKPOINT_SCHEMA_VERSION
    extra: dict[str, Any] = field(default_factory=dict)

    _KNOWN = (
        "schema_version",
        "config_version",
        "next_step",
        "outstanding_approvals",
        "external_ids",
        "consumed_cursor",
        "state",
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.extra,
            "schema_version": self.schema_version,
            "config_version": self.config_version,
            "next_step": self.next_step,
            "outstanding_approvals": list(self.outstanding_approvals),
            "external_ids": dict(self.external_ids),
            "consumed_cursor": self.consumed_cursor,
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Checkpoint:
        return cls(
            next_step=int(d.get("next_step", 0)),
            config_version=d.get("config_version", ""),
            outstanding_approvals=tuple(d.get("outstanding_approvals", ())),
            external_ids=dict(d.get("external_ids", {})),
            consumed_cursor=int(d.get("consumed_cursor", 0)),
            state=dict(d.get("state", {})),
            schema_version=int(d.get("schema_version", 1)),
            extra={k: v for k, v in d.items() if k not in cls._KNOWN},
        )


@dataclass(frozen=True, slots=True)
class NewRunEvent:
    type: str  # `EventType` value or any newer string
    payload: dict[str, Any] = field(default_factory=dict)
    step_id: str | None = None


@dataclass(frozen=True, slots=True)
class RunEvent:
    schema_version: int
    run_id: str
    seq: int
    created_at: str  # UTC ISO-8601
    type: str
    step_id: str | None
    payload: dict[str, Any]

    @property
    def known(self) -> bool:
        return self.type in {t.value for t in EventType}


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    status: str
    revision: int
    last_seq: int
    checkpoint: Checkpoint
    lease_owner: str | None
    lease_token: int
    lease_expires_at: float | None
    created_at: float
    updated_at: float

    @property
    def deleted(self) -> bool:
        """A tombstone: content was deleted by retention; the id and status remain."""
        return bool(self.checkpoint.extra.get("deleted"))


@dataclass(frozen=True, slots=True)
class CommitResult:
    revision: int
    last_seq: int


class ActionState(str, Enum):
    INTENDED = "intended"  # stored before the connector is called
    SENT = "sent"  # connector call started; outcome unknown until confirmed
    CONFIRMED = "confirmed"
    FAILED = "failed"  # proven not executed; safe to attempt again
    AMBIGUOUS = "ambiguous"  # may have executed; reconcile, never blindly repeat


@dataclass(frozen=True, slots=True)
class ActionIntent:
    run_id: str
    action_key: str
    tool: str
    payload_digest: str
    state: ActionState
    external_id: str | None = None
    result: dict[str, Any] | None = None


class FireState(str, Enum):
    STARTED = "started"
    SKIPPED = "skipped"  # concurrency policy declined to start it; recorded, not silent
    QUEUED = "queued"
    FAILED = "failed"  # launching raised; the error is kept for inspection


@dataclass(frozen=True, slots=True)
class Fire:
    trigger: str
    fire_key: str
    scheduled_at: float
    state: FireState
    run_id: str | None = None
    error: str | None = None
