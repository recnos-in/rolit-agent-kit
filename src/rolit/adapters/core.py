"""Framework-neutral tool core. Every adapter and the native runner call these functions, so
evidence and usage are the same whichever framework hosts the call.

The model never supplies bytes or paths: it names a `document_id`, and the host-supplied
resolver decides what that means. Nothing here reads or writes conversation history.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from rolit.agents.tools import SideEffect, Tool
from rolit.modal.evidence import Evidence, Locator
from rolit.modal.media import Document, Media

MediaResolver = Callable[[str], Media]


class ExtractArgs(BaseModel):
    document_id: str = Field(description="ID of a document the host has made available")
    prompt: str = Field(default="", description="What to extract; empty means a transcription")


class RetrieveArgs(BaseModel):
    query: str
    k: int = Field(default=5, ge=1, le=20)


@dataclass(frozen=True, slots=True)
class ToolOutput:
    text: str
    evidence: tuple[Evidence, ...]
    usage: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "evidence": [asdict(e) for e in self.evidence],
            "usage": self.usage,
        }

    def as_json(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True)


class DirectoryResolver:
    """Resolve IDs to files under one root. `..` and symlinks out of the root are refused."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def __call__(self, document_id: str) -> Media:
        path = (self.root / document_id).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError(f"unknown document {document_id!r}")
        return Document.from_path(path)


class Toolkit:
    """Bundle of a client, a resolver and an optional retriever."""

    def __init__(self, client: Any, resolve: MediaResolver, retriever: Any = None) -> None:
        self.client = client
        self.resolve = resolve
        self.retriever = retriever

    def extract(self, args: ExtractArgs) -> ToolOutput:
        media = self.resolve(args.document_id)
        out = self.client.extractions.extract(media, prompt=args.prompt)
        evidence = Evidence(
            media.name or media.digest,
            media.digest,
            Locator.from_extraction_route(),  # the route returns text only: never a guessed span
            "extraction",
            out.text,
            "extract",
        )
        return ToolOutput(out.text, (evidence,), out.usage)

    def retrieve(self, args: RetrieveArgs) -> ToolOutput:
        from rolit.adapters.retrieval import retrieve

        if self.retriever is None:
            raise ValueError("no retriever configured")
        return retrieve(self.retriever, args.query, args.k)


def native_tools(toolkit: Toolkit) -> tuple[Tool, ...]:
    """The same operations as runner `Tool`s (scopes `extract` and `retrieve`)."""
    tools = [
        Tool(
            "rolit_extract",
            "Extract text from a document the host made available.",
            ExtractArgs,
            lambda a: toolkit.extract(a).as_dict(),
            scope="extract",
            side_effect=SideEffect.READ,
        )
    ]
    if toolkit.retriever is not None:
        tools.append(
            Tool(
                "rolit_retrieve",
                "Search the host's documents; every result carries a source reference.",
                RetrieveArgs,
                lambda a: toolkit.retrieve(a).as_dict(),
                scope="retrieve",
                side_effect=SideEffect.READ,
            )
        )
    return tuple(tools)
