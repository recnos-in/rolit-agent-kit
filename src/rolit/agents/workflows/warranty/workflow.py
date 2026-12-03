"""Warranty intake: extraction, validation, policy, judgment, routing draft."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from rolit.agents.workflows.base import Pipeline
from rolit.agents.workflows.warranty.models import (
    CaseContext,
    ReviewRequest,
    RoutingDraft,
    Thresholds,
    WarrantyCase,
    WarrantyPolicy,
)
from rolit.agents.workflows.warranty.ports import ImageObserver, Judge
from rolit.agents.workflows.warranty.readers import AutoReader, ReceiptReader
from rolit.agents.workflows.warranty.steps import (
    CheckPolicy,
    ExtractReceipt,
    Judgement,
    ObserveImages,
    Route_,
    Validate,
)
from rolit.memory.store import SessionStore
from rolit.memory.types import NewEvent, Scope


@dataclass(frozen=True, slots=True)
class WarrantyOutcome:
    draft: RoutingDraft
    review: ReviewRequest | None
    context: CaseContext


class WarrantyWorkflow:
    """Composition root: swap any collaborator (reader, observer, judge) without touching steps."""

    def __init__(
        self,
        *,
        policy: WarrantyPolicy,
        thresholds: Thresholds,
        judge: Judge,
        reader: ReceiptReader | None = None,
        observer: ImageObserver | None = None,
    ) -> None:
        self.pipeline: Pipeline[CaseContext] = Pipeline(
            [
                ExtractReceipt(reader or AutoReader()),
                ObserveImages(observer),
                Validate(),
                CheckPolicy(policy),
                Judgement(judge),
                Route_(thresholds, policy),
            ]
        )

    def run(
        self,
        case: WarrantyCase,
        *,
        today: date | None = None,
        store: SessionStore | None = None,
        scope: Scope | None = None,
        session_id: str | None = None,
    ) -> WarrantyOutcome:
        ctx = self.pipeline.run(CaseContext(case, today or date.today()))
        assert ctx.draft is not None
        if store is not None and scope is not None and session_id is not None:
            self._persist(store, scope, session_id, ctx)
        return WarrantyOutcome(ctx.draft, ctx.review, ctx)

    @staticmethod
    def _persist(store: SessionStore, scope: Scope, session_id: str, ctx: CaseContext) -> None:
        """Facts and the stable proposed action are stored *before* any external ticket write."""
        assert ctx.draft is not None
        session = store.load_session(scope, session_id)
        store.append(
            scope,
            session_id,
            op_id=f"{ctx.draft.action_id}:{ctx.draft.payload_digest}",
            expected_revision=session.revision,
            facts=ctx.facts,
            events=[
                NewEvent(
                    "routing_draft",
                    {
                        "action_id": ctx.draft.action_id,
                        "route": ctx.draft.route.value,
                        "reasons": list(ctx.draft.reasons),
                        "payload_digest": ctx.draft.payload_digest,
                        "policy_version": ctx.draft.policy_version,
                        "rubric_version": ctx.draft.rubric_version,
                    },
                )
            ],
        )
