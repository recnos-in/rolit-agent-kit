"""Rolit tools for LangGraph (`pip install rolit-agent-kit[langgraph]`).

They are plain LangChain tools, so a `ToolNode` runs them. State and history stay with the
graph: the tools see only their arguments and return only their result.
"""

from __future__ import annotations

from typing import Any

from rolit.adapters.core import ExtractArgs, RetrieveArgs, Toolkit


def structured_tools(toolkit: Toolkit) -> list[Any]:
    try:
        from langchain_core.tools import StructuredTool
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ImportError("install rolit-agent-kit[langgraph]") from exc

    tools: list[Any] = [
        StructuredTool.from_function(
            func=lambda document_id, prompt="": toolkit.extract(
                ExtractArgs(document_id=document_id, prompt=prompt)
            ).as_json(),
            name="rolit_extract",
            description="Extract text from a document the host made available. Returns JSON "
            "with evidence.",
            args_schema=ExtractArgs,
        )
    ]
    if toolkit.retriever is not None:
        tools.append(
            StructuredTool.from_function(
                func=lambda query, k=5: toolkit.retrieve(RetrieveArgs(query=query, k=k)).as_json(),
                name="rolit_retrieve",
                description="Search the host's documents. Every passage carries a source "
                "reference.",
                args_schema=RetrieveArgs,
            )
        )
    return tools
