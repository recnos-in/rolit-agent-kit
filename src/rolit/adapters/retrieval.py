"""Retrieval with mandatory source references. A passage without one is rejected."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from rolit.adapters.core import ToolOutput
from rolit.modal.evidence import Evidence, Locator
from rolit.modal.media import Document


class MissingSourceError(ValueError):
    """A retrieval result had no usable source reference."""


@dataclass(frozen=True, slots=True)
class SourceRef:
    source_id: str
    digest: str
    locator: Locator


@dataclass(frozen=True, slots=True)
class Passage:
    text: str
    source: SourceRef | None


class Retriever(Protocol):
    def search(self, query: str, k: int) -> Sequence[Passage]: ...


def retrieve(retriever: Retriever, query: str, k: int = 5) -> ToolOutput:
    passages = list(retriever.search(query, k))
    for i, p in enumerate(passages):
        if p.source is None or not p.source.source_id or not p.source.digest:
            raise MissingSourceError(f"result {i} has no source reference; refusing all results")
    evidence = tuple(
        Evidence(
            p.source.source_id, p.source.digest, p.source.locator, "retrieval", p.text, "retrieve"
        )
        for p in passages
        if p.source is not None
    )
    return ToolOutput("\n\n".join(p.text for p in passages), evidence)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 2}


class LocalRetriever:
    """Keyword retrieval over locally parsed documents. Free; locators are exact page spans."""

    def __init__(self, documents: Sequence[Document]) -> None:
        self._chunks: list[tuple[set[str], Passage]] = []
        for doc in documents:
            parsed = doc.parse_locally()
            for page in parsed.pages:
                for m in re.finditer(r"\S[\s\S]*?(?=\n\s*\n|\Z)", page.text):
                    text = m.group(0).strip()
                    start = m.start()
                    ref = SourceRef(
                        parsed.source_id,
                        parsed.digest,
                        Locator.page_span(page.page, start, start + len(m.group(0).rstrip())),
                    )
                    self._chunks.append((_tokens(text), Passage(text, ref)))

    def search(self, query: str, k: int) -> list[Passage]:
        q = _tokens(query)
        scored = [(len(q & toks), p) for toks, p in self._chunks]
        ranked = sorted((s, i, p) for i, (s, p) in enumerate(scored) if s > 0)
        ranked.sort(key=lambda t: (-t[0], t[1]))
        return [p for _, _, p in ranked[:k]]
