"""Context assembly within a token budget.

Priority: verified facts, then the stored summary, then the most recent complete turns.
Older turns are summarized (if a summarizer is supplied) into a *new* `Summary` the caller
may persist; originals are never modified or deleted by this module.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from rolit.memory.types import Event, Fact, Summary

TokenCounter = Callable[[str], int]
Summarizer = Callable[[Sequence["Turn"], "Summary | None"], str]

USER, ASSISTANT = "user_message", "assistant_message"


def approx_tokens(text: str) -> int:
    """Cheap, deterministic estimate (~4 chars per token). Swap in a real tokenizer if needed."""
    return max(1, (len(text) + 3) // 4)


@dataclass(frozen=True, slots=True)
class Turn:
    events: tuple[Event, ...]

    @property
    def complete(self) -> bool:
        return any(e.type == ASSISTANT for e in self.events)

    @property
    def last_seq(self) -> int:
        return self.events[-1].seq


@dataclass(frozen=True, slots=True)
class Context:
    summary: Summary | None
    facts: dict[str, Fact]
    turns: tuple[Turn, ...]
    new_summary: Summary | None = None  # persist via the store if you want the compaction kept
    dropped_turns: int = 0
    tokens: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)


def group_turns(events: Sequence[Event]) -> list[Turn]:
    """A turn starts at a user message and runs until the next one."""
    turns: list[list[Event]] = []
    for ev in events:
        if ev.type == USER or not turns:
            turns.append([])
        turns[-1].append(ev)
    return [Turn(tuple(t)) for t in turns]


@dataclass(slots=True)
class ContextBuilder:
    token_budget: int
    count: TokenCounter = approx_tokens
    summarizer: Summarizer | None = None
    max_payload_tokens: int = 500

    def build(
        self, events: Sequence[Event], facts: dict[str, Fact], summary: Summary | None = None
    ) -> Context:
        covered = summary.covers_through_seq if summary else 0
        turns = [t for t in group_turns([e for e in events if e.seq > covered]) if t.complete]
        used = sum(self.count(self._fact_text(k, f)) for k, f in facts.items() if f.verified)
        used += self.count(summary.text) if summary else 0
        kept: list[Turn] = []
        for turn in reversed(turns):  # newest first
            cost = sum(self.count(self._event_text(e)) for e in turn.events)
            if used + cost > self.token_budget:
                break  # facts and summary always stay; turns fill what is left
            kept.append(turn)
            used += cost
        kept.reverse()
        older = turns[: len(turns) - len(kept)]
        new_summary = None
        if older and self.summarizer is not None:
            text = self.summarizer(older, summary)
            new_summary = Summary((summary.version if summary else 0) + 1, text, older[-1].last_seq)
        return Context(
            summary=new_summary or summary,
            facts=facts,
            turns=tuple(kept),
            new_summary=new_summary,
            dropped_turns=len(older),
            tokens=used,
            messages=self._messages(new_summary or summary, facts, kept),
        )

    def _event_text(self, ev: Event) -> str:
        """Large payloads become references: the original stays in the store."""
        text = str(ev.payload.get("text", ev.payload))
        ref = ev.payload.get("artifact_ref")
        if ref is not None:
            return f"[artifact {ref}]"
        if self.count(text) > self.max_payload_tokens:
            return f"[payload of event {ev.seq} omitted: {self.count(text)} tokens]"
        return text

    @staticmethod
    def _fact_text(key: str, fact: Fact) -> str:
        return f"{key}: {fact.value} (evidence: {', '.join(fact.evidence_refs) or 'none'})"

    def _messages(
        self, summary: Summary | None, facts: dict[str, Fact], turns: Sequence[Turn]
    ) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        verified = [self._fact_text(k, f) for k, f in facts.items() if f.verified]
        if verified:
            msgs.append({"role": "system", "content": "Verified facts:\n" + "\n".join(verified)})
        if summary:
            msgs.append(
                {"role": "system", "content": "Earlier conversation summary:\n" + summary.text}
            )
        for turn in turns:
            for ev in turn.events:
                role = {USER: "user", ASSISTANT: "assistant"}.get(ev.type)
                if role:
                    msgs.append({"role": role, "content": self._event_text(ev)})
        return msgs
