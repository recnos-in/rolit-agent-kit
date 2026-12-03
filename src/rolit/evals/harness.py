"""The eval harness: runs a target over cases, grades, enforces the budget."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from rolit.evals.cases import EvalCase, EvalSuite
from rolit.evals.graders import GradeContext, GradeResult
from rolit.evals.report import CaseResult, EvalReport

Mode = Literal["fixture", "live"]


@dataclass(slots=True)
class TargetResult:
    """What the system under test produced for one case."""

    output: Any
    evidence_refs: tuple[str, ...] = ()
    usage: dict[str, Any] = field(default_factory=dict)
    cost: float | None = None
    cost_state: str = "known"


@dataclass(slots=True)
class EvalContext:
    mode: Mode
    client: Any = None  # None in fixture mode: no code path can reach the network
    draft_only: bool = False  # a live run that must not enable external writes (see `run`)


Target = Callable[[EvalCase, EvalContext], TargetResult]


@dataclass(slots=True)
class EvalHarness:
    target: Target
    mode: Mode = "fixture"
    client: Any = None
    budget: float | None = None  # live only; stops the run when reached

    def run(self, suite: EvalSuite) -> EvalReport:
        live = self.mode == "live"
        if live and self.client is None:
            raise ValueError("live mode needs a client")
        ctx = EvalContext(self.mode, self.client if live else None)
        remote = (
            sorted({g.name for c in suite.cases for g in c.graders if g.remote}) if live else []
        )
        results: list[CaseResult] = []
        not_run: list[str] = []
        spent = 0.0
        for case in suite.cases:
            if live and self.budget is not None and spent >= self.budget:
                not_run.append(case.id)
                continue
            result = self._run_case(case, ctx, live)
            spent += result.cost if result.cost is not None else (case.cost_estimate or 0.0)
            results.append(result)
        return EvalReport(
            suite.name,
            suite.version,
            self.mode,
            tuple(results),
            tuple(not_run),
            self.budget if live else None,
            round(spent, 6),
            tuple(remote),
        )

    def _run_case(self, case: EvalCase, ctx: EvalContext, live: bool) -> CaseResult:
        started = time.monotonic()
        try:
            target = self.target(case, ctx)
            gctx = GradeContext(case, live, ctx.client)
            grades = tuple(g.grade(target.output, gctx) for g in case.graders)
        except Exception as exc:  # noqa: BLE001 - a crashing case is a failed case, not a crash
            return CaseResult(
                case.id,
                case.version,
                case.category,
                0.0,
                False,
                (),
                error=f"{type(exc).__name__}: {exc}",
                duration_s=time.monotonic() - started,
            )
        score = sum(g.score for g in grades) / len(grades) if grades else 1.0
        cost, state = self._cost(target, grades)
        return CaseResult(
            case.id,
            case.version,
            case.category,
            round(score, 4),
            all(g.passed for g in grades),
            grades,
            target.evidence_refs,
            target.usage,
            cost,
            state,
            duration_s=time.monotonic() - started,
        )

    @staticmethod
    def _cost(target: TargetResult, grades: tuple[GradeResult, ...]) -> tuple[float | None, str]:
        parts = [(target.cost, target.cost_state)] + [
            (g.cost, g.cost_state) for g in grades if g.remote
        ]
        total = sum(c for c, _ in parts if c is not None)
        if any(state == "unavailable" for _, state in parts):
            # A gap is reported as a gap, never folded into the total as zero.
            return (total or None), "unavailable"
        return total, "known"
