"""Graders. Deterministic ones are free; rubric graders call `/llm/decisions/judge` (metered)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from rolit.agents.canonical import digest
from rolit.evals.cases import EvalCase, register_grader


class FixtureModeError(RuntimeError):
    """A remote grader was asked to call the network in fixture mode."""


@dataclass(frozen=True, slots=True)
class GradeResult:
    grader: str
    score: float  # 0..1
    passed: bool
    detail: str = ""
    remote: bool = False
    cost: float | None = None
    cost_state: str = "known"  # known | unavailable | estimated
    rubric_version: str | None = None
    judgment_run_id: str | None = None
    calibrated_from: str | None = None
    new_spend: bool = False


@dataclass(slots=True)
class GradeContext:
    case: EvalCase
    live: bool
    client: Any = None


class Grader(Protocol):
    name: str
    remote: bool

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult: ...


_MISSING = object()


def lookup(output: Any, path: str) -> Any:
    """Dotted path into dicts and lists (`draft.route`, `items.0.id`). Missing -> sentinel."""
    cur = output
    for part in path.split(".") if path else []:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list | tuple) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _result(name: str, ok: bool, detail: str = "") -> GradeResult:
    return GradeResult(name, 1.0 if ok else 0.0, ok, detail)


@dataclass(frozen=True, slots=True)
class Exact:
    path: str
    expected: Any
    name: str = ""
    remote: bool = False

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult:
        got = lookup(output, self.path)
        name = self.name or f"exact:{self.path}"
        return _result(
            name,
            got == self.expected,
            f"expected {self.expected!r}, got {'<missing>' if got is _MISSING else repr(got)}",
        )


@dataclass(frozen=True, slots=True)
class Regex:
    path: str
    pattern: str
    name: str = ""
    remote: bool = False

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult:
        got = lookup(output, self.path)
        name = self.name or f"regex:{self.path}"
        ok = got is not _MISSING and re.search(self.pattern, str(got)) is not None
        return _result(
            name, ok, f"/{self.pattern}/ vs {'<missing>' if got is _MISSING else repr(got)}"
        )


@dataclass(frozen=True, slots=True)
class SchemaCheck:
    model: type[BaseModel]
    path: str = ""
    name: str = ""
    remote: bool = False

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult:
        value = lookup(output, self.path)
        name = self.name or f"schema:{self.model.__name__}"
        if value is _MISSING:
            return _result(name, False, "path missing")
        try:
            self.model.model_validate(value)
        except ValidationError as exc:
            return _result(name, False, exc.errors()[0]["msg"])
        return _result(name, True)


@dataclass(frozen=True, slots=True)
class Code:
    """Arbitrary Python check. Returns bool, or a score in [0, 1]."""

    name: str
    fn: Callable[[Any], bool | float]
    threshold: float = 1.0
    remote: bool = False

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult:
        raw = self.fn(output)
        score = float(raw)
        return GradeResult(self.name, score, score >= self.threshold)


@dataclass(slots=True)
class Rubric:
    """Judgment-backed grader. Records its rubric version, judgment `run_id` and calibration.

    `calibrated_from` has no default: a threshold must come from a labeled set. A live run
    names this grader and its cost in the report; fixture mode never touches the network.
    """

    name: str
    question: str
    rubric_version: str
    pass_threshold: float
    calibrated_from: str
    state_path: str = ""  # which part of the output the judge reads; "" = all of it
    replay_guard: Any = None  # rolit.durable.ReplayWindowGuard: shows late re-runs as new spend
    remote: bool = field(default=True, init=False)

    def grade(self, output: Any, ctx: GradeContext) -> GradeResult:
        state = output if not self.state_path else lookup(output, self.state_path)
        if not ctx.live:
            score = ctx.case.fixture_judgments.get(self.name)
            if score is None:
                raise FixtureModeError(
                    f"grader {self.name!r} needs a fixture_judgments entry in fixture mode"
                )
            return self._result(score, None, "fixture", None, False)
        run_id = (
            f"eval:{ctx.case.id}:{ctx.case.version}:{self.rubric_version}:{digest(state)[7:23]}"
        )
        new_spend = False
        if self.replay_guard is not None:
            resolved = self.replay_guard.resolve(run_id)
            run_id, new_spend = resolved.run_id, resolved.new_spend
        out = ctx.client.decisions.judge(
            questions={"q": {"type": "noul", "instructions": self.question}},
            rows=[{"id": ctx.case.id, "state": state}],
            run_id=run_id,
        )
        answer = out.results[0].answers["q"] if out.results and out.results[0].answers else None
        score = float(answer.yes) if answer is not None and answer.yes is not None else 0.0
        usage = getattr(out, "usage", None)
        cost = getattr(usage, "cost", None) if usage is not None else None
        return self._result(score, cost, "live", run_id, new_spend)

    def _result(
        self, score: float, cost: float | None, detail: str, run_id: str | None, new_spend: bool
    ) -> GradeResult:
        return GradeResult(
            self.name,
            score,
            score >= self.pass_threshold,
            f"{detail}; threshold {self.pass_threshold} calibrated from {self.calibrated_from}",
            remote=detail == "live",
            cost=cost,
            cost_state="known" if cost is not None else "unavailable",
            rubric_version=self.rubric_version,
            judgment_run_id=run_id,
            calibrated_from=self.calibrated_from,
            new_spend=new_spend,
        )


register_grader("exact", lambda s: Exact(s["path"], s["expected"], s.get("name", "")))
register_grader("regex", lambda s: Regex(s["path"], s["pattern"], s.get("name", "")))
