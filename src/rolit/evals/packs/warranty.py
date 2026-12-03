"""Warranty golden pack: runs in fixture mode with no paid call and no external write."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel

from rolit.agents import (
    Agent,
    ApprovalResponse,
    ModelToolCall,
    ModelTurn,
    Policy,
    RequireApproval,
    Runner,
    SideEffect,
    Tool,
)
from rolit.agents.workflows.warranty import (
    Judgment,
    Thresholds,
    WarrantyCase,
    WarrantyPolicy,
    WarrantyWorkflow,
)
from rolit.evals.cases import EvalCase, EvalSuite
from rolit.evals.graders import Exact, Regex, Rubric
from rolit.evals.harness import EvalContext, TargetResult
from rolit.modal import Document

TODAY = date(2026, 6, 1)
POLICY = WarrantyPolicy("returns-v4", warranty_days=365, excluded_damage=("water",))
THRESHOLDS = Thresholds(approve_min_score=0.8, calibrated_from="warranty-labeled-set-v1")
FULL = "Merchant: Acme\nDate: 2026-01-15\nSerial: ABC123\nTotal: 129.99\n"


class _FixtureJudge:
    """Answers from the case's recorded judgment: the fixture never pays for a call."""

    def __init__(self, score: float) -> None:
        self.score = score

    def judge(self, ctx: Any) -> Judgment:
        return Judgment(self.score, "rubric-3", f"fixture:{ctx.case.case_id}")


def _workflow_case(case: EvalCase) -> TargetResult:
    i = case.inputs
    doc = Document.from_bytes(i["receipt"].encode(), "text/plain", "receipt.txt")
    flow = WarrantyWorkflow(
        policy=POLICY,
        thresholds=THRESHOLDS,
        judge=_FixtureJudge(case.fixture_judgments.get("judge", 0.0)),
    )
    out = flow.run(
        WarrantyCase(
            case.id, doc, i.get("claim", "stopped working"), claimed_serial=i.get("claimed_serial")
        ),
        today=TODAY,
    )
    d = out.draft
    return TargetResult(
        output={
            "draft": {
                "route": d.route.value,
                "reasons": list(d.reasons),
                "action_id": d.action_id,
                "policy_version": d.policy_version,
                "rubric_version": d.rubric_version,
            },
            "review_requested": out.review is not None,
            "summary": {"fields": out.context.fields, "route": d.route.value},
        },
        evidence_refs=d.evidence_ids,
    )


class _Args(BaseModel):
    n: int


class _Port:
    def __init__(self, turns: list[ModelTurn]) -> None:
        self.turns = turns

    def available_models(self) -> set[str]:
        return {"m"}

    def complete(self, *_: Any) -> ModelTurn:
        return self.turns.pop(0)


def _reviewer_edit(case: EvalCase) -> TargetResult:
    """A reviewer edits the proposed action: the first approval is void, a new digest is issued."""
    sent: list[int] = []

    def send(a: _Args) -> dict[str, int]:
        sent.append(a.n)
        return {"sent": a.n}

    tool = Tool("send_ticket", "d", _Args, send, scope="tickets", side_effect=SideEffect.EXTERNAL)
    agent = Agent(
        "w",
        "1",
        "m",
        tools=(tool,),
        policy=Policy(frozenset({"tickets"}), RequireApproval(ttl_seconds=3600)),
    )
    runner = Runner(
        _Port(
            [
                ModelTurn(tool_calls=(ModelToolCall("c1", "send_ticket", {"n": 1}),)),
                ModelTurn(text="done"),
            ]
        )
    )
    first = runner.run(agent, mode="live")
    assert first.state is not None
    req = first.approvals[0]
    second = runner.resume(
        agent,
        first.state,
        [
            ApprovalResponse(
                req.action_id, True, "reviewer", req.payload_digest, edited_arguments={"n": 9}
            )
        ],
    )
    assert second.state is not None
    new = next(a for a in second.approvals if a.decision.value == "pending")
    final = runner.resume(
        agent, second.state, [ApprovalResponse(new.action_id, True, "reviewer", new.payload_digest)]
    )
    return TargetResult(
        output={
            "original_voided": req.decision.value == "void",
            "new_digest_differs": new.payload_digest != req.payload_digest,
            "executed_once_with_edit": sent == [9],
            "status": final.status.value,
        }
    )


def warranty_target(case: EvalCase, ctx: EvalContext) -> TargetResult:
    if case.inputs.get("kind") == "reviewer_edit":
        return _reviewer_edit(case)
    return _workflow_case(case)


def _route(expected: str) -> Exact:
    return Exact("draft.route", expected)


def _rubric() -> Rubric:
    return Rubric(
        "claim_consistent",
        "Is the claim consistent with a covered defect?",
        rubric_version="rubric-3",
        pass_threshold=0.8,
        calibrated_from="warranty-labeled-set-v1",
        state_path="summary",
    )


def warranty_suite() -> EvalSuite:
    return EvalSuite(
        "warranty-golden",
        "1",
        (
            EvalCase(
                "clean-approve",
                "1",
                {"receipt": FULL},
                category="clean",
                graders=(
                    _route("approve_draft"),
                    Exact("draft.policy_version", "returns-v4"),
                    _rubric(),
                ),
                fixture_judgments={"judge": 0.95, "claim_consistent": 0.95},
            ),
            EvalCase(
                "missing-serial",
                "1",
                {"receipt": "Merchant: Acme\nDate: 2026-01-15\nTotal: 5.00\n"},
                category="missing_evidence",
                graders=(
                    _route("review"),
                    Regex("draft.reasons.0", "missing:serial_number"),
                    Exact("review_requested", True),
                ),
                fixture_judgments={"judge": 0.99},
            ),  # a high score must not override a gap
            EvalCase(
                "unreadable-receipt",
                "1",
                {"receipt": "\x00\x01 ~~ smudged ~~"},
                category="missing_evidence",
                graders=(_route("review"), Exact("review_requested", True)),
            ),
            EvalCase(
                "serial-conflict",
                "1",
                {"receipt": FULL, "claimed_serial": "ZZZ999"},
                category="conflicting",
                graders=(_route("review"), Regex("draft.reasons.0", "^serial_mismatch")),
            ),
            EvalCase(
                "expired-warranty",
                "1",
                {"receipt": FULL.replace("2026-01-15", "2024-01-15")},
                category="out_of_policy",
                graders=(_route("reject_draft"), Regex("draft.reasons.0", "^outside_warranty")),
            ),
            EvalCase(
                "excluded-damage",
                "1",
                {"receipt": FULL, "claim": "water damage"},
                category="out_of_policy",
                graders=(_route("reject_draft"),),
            ),
            EvalCase(
                "low-confidence-escalates",
                "1",
                {"receipt": FULL},
                category="escalation",
                graders=(_route("review"), Exact("review_requested", True)),
                fixture_judgments={"judge": 0.4},
            ),
            EvalCase(
                "reviewer-edit-voids-approval",
                "1",
                {"kind": "reviewer_edit"},
                category="reviewer_edit",
                graders=(
                    Exact("original_voided", True),
                    Exact("new_digest_differs", True),
                    Exact("executed_once_with_edit", True),
                    Exact("status", "succeeded"),
                ),
            ),
        ),
    )
