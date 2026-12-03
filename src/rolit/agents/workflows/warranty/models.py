"""Warranty workflow data: inputs, policy, calibrated thresholds, routing draft."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from rolit.agents.canonical import digest
from rolit.memory.types import Fact
from rolit.modal.evidence import Evidence
from rolit.modal.media import Document, Image

MANDATORY_FIELDS = ("merchant", "purchase_date", "serial_number", "total")


class Route(str, Enum):
    APPROVE_DRAFT = "approve_draft"
    REJECT_DRAFT = "reject_draft"
    REVIEW = "review"


@dataclass(frozen=True, slots=True)
class WarrantyCase:
    case_id: str
    receipt: Document
    claim_text: str
    photos: tuple[Image, ...] = ()
    claimed_serial: str | None = None


@dataclass(frozen=True, slots=True)
class WarrantyPolicy:
    """Deterministic eligibility. `version` is recorded on every decision."""

    version: str
    warranty_days: int
    excluded_damage: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Must come from calibration against labeled cases. There is deliberately no default."""

    approve_min_score: float
    calibrated_from: str  # reference to the labeled set used


@dataclass(frozen=True, slots=True)
class Judgment:
    score: float  # model-assessed probability that the claim is consistent
    rubric_version: str
    run_id: str
    new_spend: bool = False  # True when the replay window had elapsed and this was billed anew


@dataclass(frozen=True, slots=True)
class ReviewRequest:
    case_id: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RoutingDraft:
    """Stored before any external ticket write. `action_id` is stable for the case."""

    case_id: str
    route: Route
    reasons: tuple[str, ...]
    action_id: str
    payload_digest: str
    policy_version: str
    rubric_version: str | None
    evidence_ids: tuple[str, ...]


def action_id_for(case_id: str) -> str:
    return f"warranty:{case_id}:ticket"


def routing_digest(case_id: str, route: Route, reasons: tuple[str, ...]) -> str:
    return digest({"case": case_id, "route": route.value, "reasons": list(reasons)})


@dataclass(slots=True)
class CaseContext:
    case: WarrantyCase
    today: date
    fields: dict[str, str] = field(default_factory=dict)
    facts: dict[str, Fact] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)
    observations: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    eligible: bool | None = None
    ineligible_reasons: list[str] = field(default_factory=list)
    judgment: Judgment | None = None
    draft: RoutingDraft | None = None
    review: ReviewRequest | None = None
