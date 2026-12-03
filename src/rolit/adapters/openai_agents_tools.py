"""Rolit tools for the OpenAI Agents SDK (`pip install rolit-agent-kit[openai-agents]`).

The host agent keeps its own conversation history; these tools receive only their arguments.
"""

from __future__ import annotations

from typing import Any

from rolit.adapters.core import ExtractArgs, RetrieveArgs, Toolkit


def function_tools(toolkit: Toolkit) -> list[Any]:
    try:
        from agents import function_tool
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ImportError("install rolit-agent-kit[openai-agents]") from exc

    @function_tool(name_override="rolit_extract")
    def rolit_extract(document_id: str, prompt: str = "") -> str:
        """Extract text from a document the host made available. Returns JSON with evidence."""
        return toolkit.extract(ExtractArgs(document_id=document_id, prompt=prompt)).as_json()

    tools: list[Any] = [rolit_extract]
    if toolkit.retriever is not None:

        @function_tool(name_override="rolit_retrieve")
        def rolit_retrieve(query: str, k: int = 5) -> str:
            """Search the host's documents. Every passage carries a source reference."""
            return toolkit.retrieve(RetrieveArgs(query=query, k=k)).as_json()

        tools.append(rolit_retrieve)
    return tools
