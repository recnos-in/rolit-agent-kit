"""Model-backed collaborators behind small protocols, so every step is testable offline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from rolit.agents.canonical import digest
from rolit.agents.workflows.warranty.models import CaseContext, Judgment
from rolit.modal.media import Image, Text


class ImageObserver(Protocol):
    def observe(self, image: Image) -> str: ...


class Judge(Protocol):
    def judge(self, ctx: CaseContext) -> Judgment: ...


@dataclass(slots=True)
class ModelObserver:
    client: Any
    model: str

    def observe(self, image: Image) -> str:
        msg = [
            {
                "role": "user",
                "content": [
                    Text("Describe visible damage on this product factually. Do not guess causes."),
                    image,
                ],
            }
        ]
        return str(self.client.chat.create(model=self.model, messages=msg).text)


@dataclass(slots=True)
class DecisionsJudge:
    """Calibrated yes-probability from `/llm/decisions/judge`.

    `run_id` is derived from the case, rubric and inputs, so a retry replays the stored
    result instead of paying twice (the key must change when the inputs change).
    """

    client: Any
    rubric_version: str
    replay_guard: Any = None  # rolit.durable.ReplayWindowGuard; kept untyped to avoid a layer cycle
    instructions: str = (
        "Is the described damage consistent with the customer's claim and a covered defect, "
        "and not caused by misuse?"
    )

    def judge(self, ctx: CaseContext) -> Judgment:
        state = {
            "claim": ctx.case.claim_text,
            "fields": ctx.fields,
            "observations": ctx.observations,
        }
        run_id = f"{ctx.case.case_id}:{self.rubric_version}:{digest(state)[7:23]}"
        new_spend = False
        if self.replay_guard is not None:
            resolved = self.replay_guard.resolve(run_id)
            run_id, new_spend = resolved.run_id, resolved.new_spend
        out = self.client.decisions.judge(
            questions={"consistent": {"type": "noul", "instructions": self.instructions}},
            rows=[{"id": ctx.case.case_id, "state": state}],
            run_id=run_id,
        )
        answer = (
            out.results[0].answers["consistent"] if out.results and out.results[0].answers else None
        )
        score = answer.yes if answer is not None and answer.yes is not None else 0.0
        return Judgment(
            score=score, rubric_version=self.rubric_version, run_id=run_id, new_spend=new_spend
        )
