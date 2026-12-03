"""Glue that turns an `IntakeSpec` plus a fixtures directory into a runnable `ProjectSpec`."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from rolit.agents.workflows.intake import (
    DecisionsFieldJudge,
    IntakeSpec,
    IntakeWorkflow,
    Judgment,
)
from rolit.cli.project import ProjectSpec
from rolit.evals import load_suite
from rolit.evals.harness import TargetResult
from rolit.modal import Document


class _FixtureJudge:
    """Answers from the case's recorded judgment: fixture mode never pays for a call."""

    def __init__(self, score: float) -> None:
        self.score = score

    def judge(self, case_id: str, fields: Any) -> Judgment:
        return Judgment(self.score, "fixture", f"fixture:{case_id}")


def intake_project(spec: IntakeSpec, here: Path, today: date) -> ProjectSpec:
    """`today` is fixed for fixture runs so they are deterministic; live runs use the clock."""

    def run(case: Any, judge: Any, when: date) -> TargetResult:
        path = here / "fixtures" / case.inputs["file"]
        doc = Document.from_bytes(path.read_bytes(), "text/plain", path.name)
        out = IntakeWorkflow(spec, judge).run(case.id, doc, today=when)
        return TargetResult(output=out.as_output(), evidence_refs=out.draft.evidence_ids)

    def fixture_target(case: Any, ctx: Any) -> TargetResult:
        return run(case, _FixtureJudge(case.fixture_judgments.get("judge", 0.0)), today)

    def live_target(case: Any, ctx: Any) -> TargetResult:
        judge = DecisionsFieldJudge(ctx.client, spec.judge_question, "rubric-1")
        return run(case, judge, date.today())

    return ProjectSpec(load_suite(here / "evals" / "cases.json"), fixture_target, live_target)
