"""The workflow steps. Deterministic checks always precede and override model judgment."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from rolit.agents.workflows.warranty.models import (
    MANDATORY_FIELDS,
    CaseContext,
    ReviewRequest,
    Route,
    RoutingDraft,
    Thresholds,
    WarrantyPolicy,
    action_id_for,
    routing_digest,
)
from rolit.agents.workflows.warranty.ports import ImageObserver, Judge
from rolit.agents.workflows.warranty.readers import ReceiptReader
from rolit.memory.types import Fact
from rolit.modal.evidence import Evidence, Locator

# label: value, one per line. Deterministic; the value's exact span is the evidence locator.
_PATTERNS = {
    "merchant": re.compile(r"(?im)^\s*(?:merchant|store|seller)\s*[:\-]\s*(.+?)\s*$"),
    "purchase_date": re.compile(
        r"(?im)^\s*(?:date|purchase date)\s*[:\-]\s*(\d{4}-\d{2}-\d{2})\s*$"
    ),
    "serial_number": re.compile(
        r"(?im)^\s*(?:serial(?: number| no\.?)?|s/n)\s*[:\-]\s*([A-Z0-9\-]{4,})\s*$"
    ),
    "total": re.compile(r"(?im)^\s*(?:total|amount)\s*[:\-]\s*\$?\s*(\d+(?:\.\d{2})?)\s*$"),
}


@dataclass(slots=True)
class ExtractReceipt:
    reader: ReceiptReader
    name: str = "extract"

    def run(self, ctx: CaseContext) -> None:
        digest_ = ctx.case.receipt.digest
        source = ctx.case.receipt.name or digest_
        for block in self.reader.read(ctx.case.receipt):
            for field_name, pattern in _PATTERNS.items():
                if field_name in ctx.fields:
                    continue
                m = pattern.search(block.text)
                if m is None:
                    continue
                value = m.group(1)
                ctx.fields[field_name] = value
                ev = Evidence(
                    source,
                    digest_,
                    block.locator(*m.span(1)),
                    "receipt_field",
                    value,
                    f"{self.name}:{field_name}",
                )
                ctx.evidence.append(ev)
                ctx.facts[field_name] = Fact(value, (source,), verified=True)


@dataclass(slots=True)
class ObserveImages:
    observer: ImageObserver | None
    name: str = "observe"

    def run(self, ctx: CaseContext) -> None:
        if self.observer is None:
            return
        for i, photo in enumerate(ctx.case.photos):
            text = self.observer.observe(photo)
            ctx.observations.append(text)
            # Model observations are evidence, not verified facts, and carry no locator.
            ctx.evidence.append(
                Evidence(
                    photo.name or photo.digest,
                    photo.digest,
                    Locator.from_extraction_route(),
                    "image_observation",
                    text,
                    f"{self.name}:{i}",
                )
            )


@dataclass(slots=True)
class Validate:
    name: str = "validate"

    def run(self, ctx: CaseContext) -> None:
        ctx.missing = [f for f in MANDATORY_FIELDS if f not in ctx.fields]
        claimed, found = ctx.case.claimed_serial, ctx.fields.get("serial_number")
        if claimed and found and claimed.strip().upper() != found.strip().upper():
            ctx.conflicts.append(f"serial_mismatch:claimed={claimed},receipt={found}")
        raw = ctx.fields.get("purchase_date")
        if raw:
            try:
                if date.fromisoformat(raw) > ctx.today:
                    ctx.conflicts.append("purchase_date_in_future")
            except ValueError:
                ctx.conflicts.append("purchase_date_unparseable")


@dataclass(slots=True)
class CheckPolicy:
    policy: WarrantyPolicy
    name: str = "policy"

    def run(self, ctx: CaseContext) -> None:
        raw = ctx.fields.get("purchase_date")
        if raw is None or ctx.conflicts:
            return  # undecidable here: validation owns it and routes to review
        try:
            expires = date.fromisoformat(raw) + timedelta(days=self.policy.warranty_days)
        except ValueError:
            return
        ctx.eligible = ctx.today <= expires
        if not ctx.eligible:
            ctx.ineligible_reasons.append(f"outside_warranty:expired={expires.isoformat()}")
        claim = ctx.case.claim_text.lower()
        for word in self.policy.excluded_damage:
            if word.lower() in claim:
                ctx.eligible = False
                ctx.ineligible_reasons.append(f"excluded_damage:{word}")


@dataclass(slots=True)
class Judgement:
    judge: Judge
    name: str = "judge"

    def run(self, ctx: CaseContext) -> None:
        # Spend only where a judgment can matter: deterministic blockers decide on their own.
        if ctx.missing or ctx.conflicts or ctx.eligible is not True:
            return
        ctx.judgment = self.judge.judge(ctx)


@dataclass(slots=True)
class Route_:
    thresholds: Thresholds
    policy: WarrantyPolicy
    name: str = "route"

    def run(self, ctx: CaseContext) -> None:
        route, reasons = self._decide(ctx)
        case_id = ctx.case.case_id
        reasons_t = tuple(reasons)
        ctx.draft = RoutingDraft(
            case_id=case_id,
            route=route,
            reasons=reasons_t,
            action_id=action_id_for(case_id),
            payload_digest=routing_digest(case_id, route, reasons_t),
            policy_version=self.policy.version,
            rubric_version=ctx.judgment.rubric_version if ctx.judgment else None,
            evidence_ids=tuple(sorted({e.source_id for e in ctx.evidence})),
        )
        if route is Route.REVIEW:
            ctx.review = ReviewRequest(case_id, reasons_t)

    def _decide(self, ctx: CaseContext) -> tuple[Route, list[str]]:
        # Order matters: deterministic requirements first, judgment last.
        if ctx.missing:
            return Route.REVIEW, [f"missing:{f}" for f in ctx.missing]
        if ctx.conflicts:
            return Route.REVIEW, ctx.conflicts
        if ctx.eligible is False:
            return Route.REJECT_DRAFT, ctx.ineligible_reasons
        if ctx.judgment is None:
            return Route.REVIEW, ["no_judgment"]
        if ctx.judgment.score >= self.thresholds.approve_min_score:
            return Route.APPROVE_DRAFT, [f"score={ctx.judgment.score:.2f}"]
        return Route.REVIEW, [f"low_score={ctx.judgment.score:.2f}"]
