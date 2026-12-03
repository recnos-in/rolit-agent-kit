"""Framework adapters, retrieval and MCP, offline: fake client, in-process servers."""

import json
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from rolit.adapters.core import DirectoryResolver, ExtractArgs, Toolkit, native_tools
from rolit.adapters.retrieval import LocalRetriever, MissingSourceError, Passage, retrieve
from rolit.agents import Agent, ModelToolCall, ModelTurn, Policy, Runner
from rolit.modal import Document


class FakeClient:
    def __init__(self):
        self.calls = []
        self.extractions = SimpleNamespace(extract=self._extract)

    def _extract(self, media, prompt=""):
        self.calls.append((media.digest, prompt))
        return SimpleNamespace(text="Serial: ABC123", usage={"tokens": 7})


@pytest.fixture
def docs(tmp_path):
    (tmp_path / "receipt.txt").write_text(
        "Serial: ABC123\n\nWarranty lasts twelve months.\n\nReturns need a receipt."
    )
    return tmp_path


@pytest.fixture
def toolkit(docs):
    retr = LocalRetriever([Document.from_path(docs / "receipt.txt")])
    return Toolkit(FakeClient(), DirectoryResolver(docs), retr)


# ---- resolver
def test_resolver_refuses_paths_outside_root(docs):
    r = DirectoryResolver(docs)
    for bad in ("../x", "/etc/passwd", "missing.txt"):
        with pytest.raises(ValueError):
            r(bad)


# ---- base install does not import frameworks
def test_base_import_does_not_import_frameworks():
    code = (
        "import sys, rolit, rolit.adapters, rolit.adapters.core; "
        "bad=[m for m in ('langgraph','agents','langchain_core','mcp') if m in sys.modules]; "
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


# ---- OpenAI Agents SDK
async def test_openai_agents_tool_returns_same_evidence_as_native(toolkit):
    from agents.tool_context import ToolContext

    from rolit.adapters.openai_agents_tools import function_tools

    tools = {t.name: t for t in function_tools(toolkit)}
    args = json.dumps({"document_id": "receipt.txt"})
    ctx = ToolContext(
        context=None, tool_name="rolit_extract", tool_call_id="c1", tool_arguments=args
    )
    out = await tools["rolit_extract"].on_invoke_tool(ctx, args)
    native = native_tools(toolkit)[0].handler(ExtractArgs(document_id="receipt.txt"))
    assert json.loads(out) == json.loads(json.dumps(native))
    assert json.loads(out)["usage"] == {"tokens": 7}
    assert set(tools) == {"rolit_extract", "rolit_retrieve"}


# ---- LangGraph
def test_langgraph_node_keeps_history_with_the_host(toolkit):
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    from rolit.adapters.langgraph_tools import structured_tools

    g = StateGraph(MessagesState)
    g.add_node("tools", ToolNode(structured_tools(toolkit)))
    g.add_edge(START, "tools")
    call = AIMessage(
        "",
        tool_calls=[{"name": "rolit_extract", "args": {"document_id": "receipt.txt"}, "id": "c1"}],
    )
    start = [HumanMessage("hi"), call]
    out = g.compile().invoke({"messages": start})["messages"]
    assert len(out) == 3 and out[2].type == "tool"  # the adapter added exactly its result
    native = native_tools(toolkit)[0].handler(ExtractArgs(document_id="receipt.txt"))
    assert json.loads(out[2].content) == json.loads(json.dumps(native))


# ---- retrieval
def test_retrieval_returns_source_refs_usable_as_evidence(toolkit):
    out = toolkit.retrieve(SimpleNamespace(query="warranty months", k=3))
    assert out.evidence and "twelve months" in out.text
    ev = out.evidence[0]
    assert ev.locator.kind == "page_span" and ev.digest.startswith("sha256:")
    start, end = ev.locator.char_span
    page = (
        Document.from_bytes(
            b"Serial: ABC123\n\nWarranty lasts twelve months.\n\nReturns need a receipt.",
            "text/plain",
        )
        .parse_locally()
        .pages[0]
        .text
    )
    assert page[start:end] == ev.value  # the span is exact, not inferred


class _Bad:
    def search(self, q, k):
        return [Passage("orphan", None)]


def test_result_without_source_is_rejected():
    with pytest.raises(MissingSourceError):
        retrieve(_Bad(), "q")


# ---- MCP
def _server(toolkit, scopes, **kw):
    pytest.importorskip("mcp")
    from rolit.adapters.mcp import build_server

    return build_server(toolkit, scopes=scopes, **kw)


async def _tool_names(server):
    from mcp import Client

    async with Client(server) as c:
        return {t.name for t in (await c.list_tools()).tools}


async def test_server_exposes_only_granted_scopes(toolkit):
    assert await _tool_names(_server(toolkit, {"extract"})) == {"rolit_extract"}
    assert await _tool_names(_server(toolkit, set())) == set()


def test_mcp_gateway_refuses_before_leaving_the_process(toolkit):
    from rolit.adapters.mcp import McpGateway, McpPermissionError, McpToolSpec

    class Spy:
        calls = 0

        def call(self, name, args):
            Spy.calls += 1
            return {}

    class Args(BaseModel):
        q: str

    gw = McpGateway("srv", [McpToolSpec("search", "d", Args, scope="mcp:search")], Spy())
    with pytest.raises(McpPermissionError):
        gw.call("search", {"q": "x"}, granted=set())
    with pytest.raises(McpPermissionError):
        gw.call("undeclared", {"q": "x"}, granted={"mcp:search"})
    with pytest.raises(ValueError):  # invalid arguments never reach the server either
        gw.call("search", {}, granted={"mcp:search"})
    assert Spy.calls == 0
    gw.call("search", {"q": "x"}, granted={"mcp:search"})
    assert Spy.calls == 1


def test_mcp_side_effecting_tools_are_refused_at_declaration():
    from rolit.adapters.mcp import McpToolSpec

    class A(BaseModel):
        pass

    with pytest.raises(ValueError):
        McpToolSpec("write", "d", A, scope="s", read_only=False)


def test_runner_denies_unpermitted_mcp_tool_without_calling_server(toolkit):
    from rolit.adapters.mcp import McpGateway, McpToolSpec

    class Spy:
        calls = 0

        def call(self, name, args):
            Spy.calls += 1

    class Args(BaseModel):
        q: str

    gw = McpGateway("srv", [McpToolSpec("search", "d", Args, scope="mcp:search")], Spy())
    agent = Agent("a", "1", "m", tools=gw.tools(), policy=Policy(frozenset()))
    turns = [
        ModelTurn(tool_calls=(ModelToolCall("c1", "srv__search", {"q": "x"}),)),
        ModelTurn(text="done"),
    ]

    class Port:
        def available_models(self):
            return {"m"}

        def complete(self, *_):
            return turns.pop(0)

    res = Runner(Port()).run(agent, mode="live")
    assert Spy.calls == 0 and res.status.value == "succeeded"


def test_round_trip_through_a_real_mcp_client(toolkit):
    from rolit.adapters.mcp import McpClientCaller, McpGateway, McpToolSpec

    class Args(BaseModel):
        document_id: str
        prompt: str = ""

    server = _server(toolkit, {"extract"})
    gw = McpGateway(
        "rolit", [McpToolSpec("rolit_extract", "d", Args, scope="extract")], McpClientCaller(server)
    )
    out = gw.call("rolit_extract", {"document_id": "receipt.txt"}, granted={"extract"})
    assert out["text"] == "Serial: ABC123" and out["evidence"][0]["citation_type"] == "extraction"


def test_route_tool_returns_a_draft(toolkit, tmp_path):
    from mcp import Client

    from rolit.adapters.mcp import build_server
    from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, IntakeWorkflow

    spec = IntakeSpec(
        "w", "p1", (FieldSpec("serial"),), (), "ok", "no", 0.8, "x", "q", judge_required=False
    )
    server = build_server(
        toolkit, scopes={"route"}, routers={"w": IntakeWorkflow(spec)}, today=date(2026, 6, 1)
    )
    import asyncio

    async def go():
        async with Client(server) as c:
            return await c.call_tool(
                "rolit_route", {"workflow": "w", "case_id": "c1", "document_id": "receipt.txt"}
            )

    res = asyncio.run(go())
    assert res.structured_content["draft"]["route"] == "ok"


def test_contract_schemas_are_stable():
    from rolit.adapters.mcp import CONTRACT_VERSION, contract_schemas

    s = contract_schemas()
    assert s["version"] == CONTRACT_VERSION
    assert s["tools"]["rolit_extract"]["input"]["required"] == ["document_id"]
    assert s["tools"]["rolit_route"]["input"]["required"] == ["workflow", "case_id", "document_id"]
