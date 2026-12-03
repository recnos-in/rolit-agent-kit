"""Generic intake workflow behind the template workflows.

Extract labeled fields, then decide in a fixed order: missing required fields, conflicts and
escalations, policy rejections, and only then a model judgment. Deterministic checks always
precede and override the model. The result is a routing *draft*; nothing here writes outside.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from rolit.agents.canonical import digest
from rolit.agents.workflows.warranty.readers import LocalReader
from rolit.modal.evidence import Evidence
from rolit.modal.media import Document

REVIEW = "review"


class BadValue(Exception):
    """A field is present but unusable; the engine turns it into a review reason."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def num(fields: Mapping[str, str], name: str) -> float:
    try:
        return float(fields[name].replace(",", "").lstrip("$"))
    except (KeyError, ValueError):
        raise BadValue(name) from None


def day(fields: Mapping[str, str], name: str) -> date:
    try:
        return date.fromisoformat(fields[name])
    except (KeyError, ValueError):
        raise BadValue(name) from None


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    aliases: tuple[str, ...] = ()
    required: bool = True

    def pattern(self) -> re.Pattern[str]:
        labels = "|".join(
            re.escape(x) for x in (self.name.replace("_", " "), self.name, *self.aliases)
        )
        return re.compile(rf"(?im)^\s*(?:{labels})\s*[:\-]\s*(.+?)\s*$")


Check = Callable[[Mapping[str, str], date], "str | None"]


@dataclass(frozen=True, slots=True)
class Rule:
    """`check` returns a reason when the rule fires. `review` rules are conflicts or
    escalations; `reject` rules are policy outcomes. Review wins over reject."""

    name: str
    outcome: Literal["review", "reject"]
    check: Check


@dataclass(frozen=True, slots=True)
class IntakeSpec:
    workflow: str
    policy_version: str
    fields: tuple[FieldSpec, ...]
    rules: tuple[Rule, ...]
    accept_route: str
    reject_route: str
    approve_min_score: float
    calibrated_from: str  # the labeled set the threshold came from; "UNCALIBRATED-..." until then
    judge_question: str
    judge_required: bool = True


@dataclass(frozen=True, slots=True)
class Judgment:
    score: float
    rubric_version: str
    run_id: str


class Judge(Protocol):
    def judge(self, case_id: str, fields: Mapping[str, str]) -> Judgment: ...


@dataclass(frozen=True, slots=True)
class RoutingDraft:
    case_id: str
    route: str  # spec.accept_route, spec.reject_route or "review"
    reasons: tuple[str, ...]
    action_id: str
    payload_digest: str
    policy_version: str
    rubric_version: str | None
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IntakeOutcome:
    draft: RoutingDraft
    fields: dict[str, str]
    evidence: tuple[Evidence, ...]
    review_requested: bool

    def as_output(self) -> dict[str, Any]:
        """The shape every template's graders assert against."""
        d = self.draft
        return {
            "draft": {
                "route": d.route,
                "reasons": list(d.reasons),
                "action_id": d.action_id,
                "policy_version": d.policy_version,
            },
            "fields": dict(self.fields),
            "review_requested": self.review_requested,
        }


@dataclass(slots=True)
class DecisionsFieldJudge:
    """Calibrated yes-probability from `/llm/decisions/judge` (metered).

    `run_id` derives from the case, rubric and fields, so a retry replays the stored result
    instead of paying twice, and changes when the inputs change.
    """

    client: Any
    question: str
    rubric_version: str

    def judge(self, case_id: str, fields: Mapping[str, str]) -> Judgment:
        state = dict(fields)
        run_id = f"{case_id}:{self.rubric_version}:{digest(state)[7:23]}"
        out = self.client.decisions.judge(
            questions={"fit": {"type": "noul", "instructions": self.question}},
            rows=[{"id": case_id, "state": state}],
            run_id=run_id,
        )
        answer = out.results[0].answers["fit"] if out.results and out.results[0].answers else None
        score = answer.yes if answer is not None and answer.yes is not None else 0.0
        return Judgment(score, self.rubric_version, run_id)


@dataclass(slots=True)
class _State:
    fields: dict[str, str] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)


class IntakeWorkflow:
    def __init__(self, spec: IntakeSpec, judge: Judge | None = None) -> None:
        self.spec = spec
        self.judge = judge

    def run(self, case_id: str, doc: Document, *, today: date) -> IntakeOutcome:
        st = self._extract(doc)
        route, reasons, judgment = self._decide(case_id, st.fields, today)
        reasons_t = tuple(reasons)
        draft = RoutingDraft(
            case_id=case_id,
            route=route,
            reasons=reasons_t,
            action_id=f"{self.spec.workflow}:{case_id}:route",
            payload_digest=digest({"case": case_id, "route": route, "reasons": list(reasons_t)}),
            policy_version=self.spec.policy_version,
            rubric_version=judgment.rubric_version if judgment else None,
            evidence_ids=tuple(sorted({e.source_id for e in st.evidence})),
        )
        return IntakeOutcome(draft, st.fields, tuple(st.evidence), route == REVIEW)

    def _extract(self, doc: Document) -> _State:
        st = _State()
        source = doc.name or doc.digest
        for block in LocalReader().read(doc):
            for spec in self.spec.fields:
                if spec.name in st.fields:
                    continue
                m = spec.pattern().search(block.text)
                if m is None:
                    continue
                value = m.group(1)
                st.fields[spec.name] = value
                st.evidence.append(
                    Evidence(
                        source,
                        doc.digest,
                        block.locator(*m.span(1)),
                        "field",
                        value,
                        f"extract:{spec.name}",
                    )
                )
        return st

    def _decide(
        self, case_id: str, fields: dict[str, str], today: date
    ) -> tuple[str, list[str], Judgment | None]:
        spec = self.spec
        missing = [f.name for f in spec.fields if f.required and f.name not in fields]
        if missing:
            return REVIEW, [f"missing:{n}" for n in missing], None
        review: list[str] = []
        reject: list[str] = []
        for rule in spec.rules:
            try:
                reason = rule.check(fields, today)
            except BadValue as bad:
                review.append(f"unparseable:{bad.name}")
                continue
            if reason:
                (review if rule.outcome == "review" else reject).append(reason)
        if review:
            return REVIEW, review, None
        if reject:
            return spec.reject_route, reject, None
        if not spec.judge_required:
            return spec.accept_route, ["rules_passed"], None
        if self.judge is None:
            return REVIEW, ["no_judgment"], None
        j = self.judge.judge(case_id, fields)
        if j.score >= spec.approve_min_score:
            return spec.accept_route, [f"score={j.score:.2f}"], j
        return REVIEW, [f"low_score={j.score:.2f}"], j
