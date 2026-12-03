"""Versioned eval cases and the suite loader."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GOLDEN_CATEGORIES = (
    "clean",
    "missing_evidence",
    "conflicting",
    "out_of_policy",
    "escalation",
    "reviewer_edit",
)


@dataclass(frozen=True, slots=True)
class EvalCase:
    id: str
    version: str
    inputs: dict[str, Any]
    graders: tuple[Any, ...] = ()  # `Grader`s; deterministic ones are listed first by convention
    expected: dict[str, Any] = field(default_factory=dict)  # expected structure, documentation
    category: str | None = None  # a golden category, or None
    # What fixture mode answers for each remote grader (by grader name): no paid call is made.
    fixture_judgments: dict[str, float] = field(default_factory=dict)
    cost_estimate: float | None = None  # used for budgets when the real cost is not reported


@dataclass(frozen=True, slots=True)
class EvalSuite:
    name: str
    version: str
    cases: tuple[EvalCase, ...]

    def categories(self) -> set[str]:
        return {c.category for c in self.cases if c.category}


def golden_gaps(suite: EvalSuite, required: tuple[str, ...] = GOLDEN_CATEGORIES) -> list[str]:
    """Golden categories the suite does not cover."""
    return [c for c in required if c not in suite.categories()]


GraderFactory = Callable[[dict[str, Any]], Any]
GRADER_FACTORIES: dict[str, GraderFactory] = {}


def register_grader(kind: str, factory: GraderFactory) -> None:
    """Open for extension: new grader kinds plug in without touching the loader."""
    GRADER_FACTORIES[kind] = factory


def load_suite(path: str | Path) -> EvalSuite:
    """Load a JSON suite. Code graders and rubric graders are built in Python, not JSON."""
    from rolit.evals import graders  # noqa: F401 - registers the built-in factories

    raw = json.loads(Path(path).read_text())
    cases = []
    for c in raw["cases"]:
        built = []
        for spec in c.get("graders", []):
            kind = spec["type"]
            if kind not in GRADER_FACTORIES:
                raise ValueError(f"case {c['id']}: unknown grader type {kind!r}")
            built.append(GRADER_FACTORIES[kind](spec))
        cases.append(
            EvalCase(
                id=c["id"],
                version=str(c["version"]),
                inputs=c.get("inputs", {}),
                graders=tuple(built),
                expected=c.get("expected", {}),
                category=c.get("category"),
                fixture_judgments=c.get("fixture_judgments", {}),
                cost_estimate=c.get("cost_estimate"),
            )
        )
    return EvalSuite(raw["name"], str(raw["version"]), tuple(cases))
