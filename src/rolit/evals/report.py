"""Eval reports: JSON and JUnit, plus baseline regression detection."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Any

from rolit.evals.graders import GradeResult


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    version: str
    category: str | None
    score: float
    passed: bool
    grades: tuple[GradeResult, ...]
    evidence_refs: tuple[str, ...] = ()
    usage: dict[str, Any] = field(default_factory=dict)
    cost: float | None = None
    cost_state: str = "known"
    error: str | None = None
    duration_s: float = 0.0


@dataclass(frozen=True, slots=True)
class EvalReport:
    suite: str
    suite_version: str
    mode: str  # fixture | live
    results: tuple[CaseResult, ...]
    not_run: tuple[str, ...] = ()  # cases skipped because the budget was reached
    budget: float | None = None
    spent: float = 0.0
    remote_graders: tuple[str, ...] = ()  # named up front for live runs, with their cost

    @property
    def failed(self) -> list[CaseResult]:
        return [r for r in self.results if not r.passed]

    @property
    def new_spend_cases(self) -> list[str]:
        return [r.case_id for r in self.results if any(g.new_spend for g in r.grades)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "suite_version": self.suite_version,
            "mode": self.mode,
            "budget": self.budget,
            "spent": self.spent,
            "not_run": list(self.not_run),
            "remote_graders": list(self.remote_graders),
            "new_spend_cases": self.new_spend_cases,
            "summary": {"total": len(self.results), "failed": len(self.failed)},
            "cases": [asdict(r) for r in self.results],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, default=str)

    def to_junit(self) -> str:
        suite = ET.Element(
            "testsuite",
            name=self.suite,
            tests=str(len(self.results)),
            failures=str(len(self.failed)),
            skipped=str(len(self.not_run)),
        )
        for r in self.results:
            tc = ET.SubElement(
                suite, "testcase", classname=self.suite, name=r.case_id, time=f"{r.duration_s:.3f}"
            )
            if not r.passed:
                bad = [g for g in r.grades if not g.passed]
                msg = r.error or "; ".join(f"{g.grader}: {g.detail}" for g in bad) or "failed"
                ET.SubElement(tc, "failure", message=msg).text = f"score={r.score:.2f}"
            props = ET.SubElement(tc, "properties")
            ET.SubElement(props, "property", name="score", value=f"{r.score:.4f}")
            ET.SubElement(props, "property", name="cost_state", value=r.cost_state)
        for case_id in self.not_run:
            tc = ET.SubElement(suite, "testcase", classname=self.suite, name=case_id)
            ET.SubElement(tc, "skipped", message="budget reached")
        return ET.tostring(suite, encoding="unicode")


@dataclass(frozen=True, slots=True)
class Regression:
    case_id: str
    baseline: float
    score: float


def find_regressions(
    report: EvalReport, baseline: dict[str, float], margin: float = 0.05
) -> list[Regression]:
    """Cases whose score fell below their baseline by more than `margin`."""
    return [
        Regression(r.case_id, baseline[r.case_id], r.score)
        for r in report.results
        if r.case_id in baseline and baseline[r.case_id] - r.score > margin
    ]


def exit_code(
    report: EvalReport,
    baseline: dict[str, float] | None = None,
    margin: float = 0.05,
    fail_on_failure: bool = True,
) -> int:
    """0 on success, 1 on a regression or (by default) any failed case."""
    if find_regressions(report, baseline or {}, margin):
        return 1
    return 1 if fail_on_failure and report.failed else 0
