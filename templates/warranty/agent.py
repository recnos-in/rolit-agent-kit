"""Warranty intake. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.agents.workflows.warranty import (
    DecisionsJudge,
    Judgment,
    Thresholds,
    WarrantyCase,
    WarrantyPolicy,
    WarrantyWorkflow,
)
from rolit.cli.project import ProjectSpec
from rolit.evals import load_suite
from rolit.evals.harness import TargetResult
from rolit.modal import Document

HERE = Path(__file__).parent
POLICY = WarrantyPolicy("returns-v1", warranty_days=365, excluded_damage=("water",))
# Replace with a threshold calibrated against YOUR labeled cases before relying on it.
THRESHOLDS = Thresholds(approve_min_score=0.8, calibrated_from="UNCALIBRATED-template-default")
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


class _FixtureJudge:
    def __init__(self, score):
        self.score = score

    def judge(self, ctx):
        return Judgment(self.score, "fixture", f"fixture:{ctx.case.case_id}")


def _run(case, judge, today):
    path = HERE / "fixtures" / case.inputs["receipt_file"]
    doc = Document.from_bytes(path.read_bytes(), "text/plain", path.name)
    flow = WarrantyWorkflow(policy=POLICY, thresholds=THRESHOLDS, judge=judge)
    out = flow.run(WarrantyCase(case.id, doc, case.inputs.get("claim", "not working"),
                                claimed_serial=case.inputs.get("claimed_serial")), today=today)
    d = out.draft
    return TargetResult(
        output={"draft": {"route": d.route.value, "reasons": list(d.reasons),
                          "action_id": d.action_id},
                "review_requested": out.review is not None},
        evidence_refs=d.evidence_ids)


def fixture_target(case, ctx):
    return _run(case, _FixtureJudge(case.fixture_judgments.get("judge", 0.0)), TODAY)


def live_target(case, ctx):
    judge = DecisionsJudge(ctx.client, rubric_version="rubric-1")
    return _run(case, judge, date.today())


def build():
    return ProjectSpec(load_suite(HERE / "evals" / "cases.json"), fixture_target, live_target)
