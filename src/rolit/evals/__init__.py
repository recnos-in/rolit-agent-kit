"""Eval cases, graders, harness and reports."""

from rolit.evals.cases import (
    GOLDEN_CATEGORIES,
    EvalCase,
    EvalSuite,
    golden_gaps,
    load_suite,
    register_grader,
)
from rolit.evals.graders import (
    Code,
    Exact,
    FixtureModeError,
    GradeContext,
    Grader,
    GradeResult,
    Regex,
    Rubric,
    SchemaCheck,
)
from rolit.evals.harness import EvalContext, EvalHarness, TargetResult
from rolit.evals.report import CaseResult, EvalReport, Regression, exit_code, find_regressions

__all__ = [
    "GOLDEN_CATEGORIES",
    "CaseResult",
    "Code",
    "EvalCase",
    "EvalContext",
    "EvalHarness",
    "EvalReport",
    "EvalSuite",
    "Exact",
    "FixtureModeError",
    "GradeContext",
    "GradeResult",
    "Grader",
    "Regex",
    "Regression",
    "Rubric",
    "SchemaCheck",
    "TargetResult",
    "exit_code",
    "find_regressions",
    "golden_gaps",
    "load_suite",
    "register_grader",
]
