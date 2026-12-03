"""MCP: consume servers as permissioned tools, and expose a scoped Rolit server.

Consuming: every tool is declared up front with an explicit input schema and a scope. An
undeclared tool, a missing permission or invalid arguments are refused before anything is
sent to the server. Only read-only tools are supported: an MCP server cannot take part in
Rolit's journal and reconciliation, so a side-effecting tool is refused at declaration.

Serving: `build_server` exposes only the tools whose scope the caller was granted. The tool
shapes are `contract_schemas()`; they are pinned at the contract freeze (task 1.13).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from pydantic import BaseModel

from rolit.adapters.core import ExtractArgs, MediaResolver, Toolkit
from rolit.agents.tools import SideEffect, Tool
from rolit.modal.media import Document

CONTRACT_VERSION = "1.0.0-pre-freeze"


class McpPermissionError(PermissionError):
    """Refused locally; nothing was sent to the MCP server."""


@dataclass(frozen=True, slots=True)
class McpToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    scope: str
    read_only: bool = True

    def __post_init__(self) -> None:
        if not self.read_only:
            raise ValueError(f"MCP tool {self.name!r}: only read-only MCP tools are supported")


class McpCaller(Protocol):
    def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


class McpClientCaller:
    """Synchronous caller over `mcp.Client`. One connection per call; do not use it from
    inside a running event loop. `target` is anything `mcp.Client` accepts (URL, stdio)."""

    def __init__(self, target: Any) -> None:
        self.target = target

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        return asyncio.run(self._call(name, arguments))

    async def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        from mcp import Client

        async with Client(self.target) as client:
            result = await client.call_tool(name, arguments)
        if result.is_error:
            raise RuntimeError(f"MCP tool {name!r} reported an error")
        if result.structured_content is not None:
            return result.structured_content
        return "\n".join(getattr(c, "text", "") for c in result.content)


class McpGateway:
    def __init__(self, server: str, specs: Collection[McpToolSpec], caller: McpCaller) -> None:
        self.server = server
        self._specs = {s.name: s for s in specs}
        self._caller = caller

    def call(self, name: str, arguments: Mapping[str, Any], granted: Collection[str]) -> Any:
        spec = self._specs.get(name)
        if spec is None:
            raise McpPermissionError(f"MCP tool {name!r} is not declared")
        if spec.scope not in granted:
            raise McpPermissionError(f"scope {spec.scope!r} is not granted for {name!r}")
        valid = spec.input_model.model_validate(dict(arguments))  # before leaving the process
        return self._caller.call(name, valid.model_dump())

    def _handler(self, name: str) -> Callable[[Any], Any]:
        return lambda a: self._caller.call(name, a.model_dump())

    def tools(self) -> tuple[Tool, ...]:
        """Runner tools. The runner enforces `scope` against the agent's permissions."""
        return tuple(
            Tool(
                f"{self.server}__{s.name}",
                s.description,
                s.input_model,
                self._handler(s.name),
                scope=s.scope,
                side_effect=SideEffect.READ,
            )
            for s in self._specs.values()
        )


class RouteArgs(BaseModel):
    workflow: str
    case_id: str
    document_id: str


def contract_schemas() -> dict[str, Any]:
    """The frozen-at-1.13 input shapes of the scoped server's tools."""
    return {
        "version": CONTRACT_VERSION,
        "tools": {
            "rolit_extract": {"scope": "extract", "input": ExtractArgs.model_json_schema()},
            "rolit_route": {"scope": "route", "input": RouteArgs.model_json_schema()},
        },
    }


def build_server(
    toolkit: Toolkit,
    *,
    scopes: Collection[str],
    routers: Mapping[str, Any] | None = None,
    resolve: MediaResolver | None = None,
    today: Any = None,
) -> Any:
    """Scoped MCP server. A tool whose scope is not granted is not registered at all.

    `rolit_route` returns a routing *draft* from an `IntakeWorkflow`; it writes nothing.
    """
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("rolit", version=CONTRACT_VERSION)
    granted = set(scopes)
    if "extract" in granted:

        @server.tool(name="rolit_extract")
        def rolit_extract(document_id: str, prompt: str = "") -> dict[str, Any]:
            """Extract text from a document the host made available, with evidence."""
            return toolkit.extract(ExtractArgs(document_id=document_id, prompt=prompt)).as_dict()

    if "route" in granted:
        flows = dict(routers or {})
        resolver = resolve or toolkit.resolve

        @server.tool(name="rolit_route")
        def rolit_route(workflow: str, case_id: str, document_id: str) -> dict[str, Any]:
            """Draft a routing decision for a document. Never writes to an external system."""
            flow = flows.get(workflow)
            if flow is None:
                raise ValueError(f"unknown workflow {workflow!r}")
            doc = resolver(document_id)
            if not isinstance(doc, Document):
                raise TypeError("routing needs a document")
            out = flow.run(case_id, doc, today=today or date.today())
            return dict(out.as_output())

    return server
