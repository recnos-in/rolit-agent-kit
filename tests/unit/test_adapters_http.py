import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from test_runner import Args, Scripted, agent, call, turn

from rolit.adapters.evidence import ticket_evidence
from rolit.adapters.http import HttpConnector, HttpConnectorConfig
from rolit.agents import ModelTurn, SideEffect, Tool
from rolit.durable import (
    ActionState,
    DurableRunner,
    SqliteRunStore,
)
from rolit.memory import Scope

BASE = "https://hooks.test"
WORKFLOW = Path(__file__).parents[2] / "templates" / "n8n-ticketing" / "workflow.json"


def cfg(**kw):
    base = {
        "name": "tickets",
        "base_url": BASE,
        "allowed_hosts": ("hooks.test",),
        "token_env": "TOK",
    }
    return HttpConnectorConfig(**{**base, **kw})


def connector(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    return HttpConnector(cfg(**kw), {"TOK": "secret-token-value"}, client)


# ---- declarations and safety
def test_declares_what_the_downstream_supports():
    full = connector(lambda r: httpx.Response(200))
    assert full.supports_idempotency and full.supports_lookup
    bare = connector(lambda r: httpx.Response(200), idempotency_header=None, lookup_path=None)
    assert not bare.supports_idempotency and not bare.supports_lookup


def test_destination_must_be_https_and_explicitly_allowed():
    with pytest.raises(ValueError, match="https"):
        cfg(base_url="http://hooks.test")
    with pytest.raises(ValueError, match="allowed_hosts"):
        cfg(base_url="https://evil.test")
    cfg(base_url="http://hooks.test", allow_insecure=True)  # explicit opt-in for local tests


def test_sends_idempotency_key_body_key_and_credential_without_leaking_it():
    seen = {}

    def handler(req):
        seen.update(headers=dict(req.headers), body=json.loads(req.content))
        return httpx.Response(201, json={"id": "T-1", "secret_internal": "x"})

    res = connector(handler).execute("key-1", {"subject": "s"})
    assert seen["headers"]["idempotency-key"] == "key-1" and seen["body"]["external_key"] == "key-1"
    assert seen["headers"]["authorization"] == "Bearer secret-token-value"
    assert res.external_id == "T-1" and res.data == {"ticket_id": "T-1"}  # nothing else retained


def test_missing_credential_is_not_executed_and_names_only_the_variable():
    from rolit.durable import NotExecuted

    c = HttpConnector(
        cfg(), {}, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    )
    with pytest.raises(NotExecuted, match="TOK"):
        c.execute("k", {})


@pytest.mark.parametrize("status", [400, 401, 403, 422, 429])
def test_rejections_prove_nothing_executed(status):
    from rolit.durable import NotExecuted

    with pytest.raises(NotExecuted):
        connector(lambda r: httpx.Response(status)).execute("k", {})


@pytest.mark.parametrize("status", [500, 502, 503, 409])
def test_server_errors_and_conflicts_are_ambiguous_not_rejections(status):
    from rolit.durable import NotExecuted

    with pytest.raises(httpx.HTTPStatusError) as ei:
        connector(lambda r: httpx.Response(status, request=r)).execute("k", {})
    assert not isinstance(ei.value, NotExecuted)


def test_redirects_are_not_followed():
    def handler(req):
        return httpx.Response(302, headers={"location": "https://evil.test/steal"}, request=req)

    with pytest.raises(httpx.HTTPStatusError):
        connector(handler).execute("k", {})


def test_connection_failure_before_send_is_not_executed():
    from rolit.durable import NotExecuted

    def handler(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(NotExecuted):
        connector(handler).execute("k", {})


def test_lookup_found_missing_and_unanswerable():
    store = {"a": {"id": "T-9"}}

    def handler(req):
        key = req.url.params["external_key"]
        return httpx.Response(200, json=store[key]) if key in store else httpx.Response(404)

    c = connector(handler, lookup_path="/lookup?external_key={key}")
    assert c.lookup("a").external_id == "T-9" and c.lookup("zzz") is None
    with pytest.raises(httpx.HTTPStatusError):  # a 500 is not "not found": do not guess
        connector(lambda r: httpx.Response(500, request=r), lookup_path="/l/{key}").lookup("a")
    assert connector(lambda r: httpx.Response(200), lookup_path=None).lookup("a") is None


def test_one_evidence_schema_for_every_connector():
    a = ticket_evidence("n8n", "sha256:x", "T-1")
    b = ticket_evidence("zendesk-like", "sha256:x", "T-1")
    assert (
        a.citation_type == b.citation_type == "ticket" and a.locator.kind == b.locator.kind == "job"
    )
    assert a.value == b.value and a.digest == b.digest


# ---- the n8n template's own JavaScript, run under Node, against the connector
NODE = shutil.which("node")
HARNESS = r"""
const fs = require('fs');
const wf = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const code = n => wf.nodes.find(x => x.name === n).parameters.jsCode;
const state = process.argv[4] && fs.existsSync(process.argv[4]) ? JSON.parse(fs.readFileSync(process.argv[4])) : {};
const input = JSON.parse(process.argv[5]);
const fn = new Function('$getWorkflowStaticData', '$input',
  code(process.argv[3]));
const out = fn(() => state, { first: () => ({ json: input }) });
fs.writeFileSync(process.argv[4], JSON.stringify(state));
console.log(JSON.stringify(out[0].json));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_connector_against_the_n8n_workflow_code(tmp_path):
    from rolit.durable import NotExecuted

    harness, state = tmp_path / "h.js", tmp_path / "state.json"
    harness.write_text(HARNESS)

    def run(node, request):
        out = subprocess.run(
            [NODE, str(harness), str(WORKFLOW), node, str(state), json.dumps(request)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return json.loads(out)

    def handler(req):
        if req.method == "POST":
            r = run(
                "Create once per key",
                {
                    "headers": {k.lower(): v for k, v in req.headers.items()},
                    "body": json.loads(req.content),
                },
            )
        else:
            r = run("Find by key", {"query": dict(req.url.params)})
        return httpx.Response(r["status"], json=r["body"])

    c = connector(
        handler,
        create_path="/webhook/rolit-ticket",
        lookup_path="/webhook/rolit-ticket-lookup?external_key={key}",
    )
    first = c.execute("act-1", {"subject": "broken"})
    again = c.execute("act-1", {"subject": "broken"})  # a retry after a lost response
    assert first.external_id == again.external_id == "T-1"
    assert c.execute("act-2", {"subject": "other"}).external_id == "T-2"
    assert c.lookup("act-1").external_id == "T-1" and c.lookup("nope") is None
    with pytest.raises(NotExecuted):  # no key at all: the workflow answers 400
        connector(handler, create_path="/webhook/rolit-ticket", idempotency_header=None).execute(
            "", {"subject": "x"}
        )


def test_workflow_json_is_importable_shape():
    wf = json.loads(WORKFLOW.read_text())
    names = {n["name"] for n in wf["nodes"]}
    assert {
        n
        for conns in wf["connections"].values()
        for lst in conns["main"]
        for c in lst
        for n in [c["node"]]
    } <= names
    assert {
        n["parameters"].get("path")
        for n in wf["nodes"]
        if "webhook" in n["type"].split(".")[-1].lower() and n["type"].endswith("webhook")
    } == {"rolit-ticket", "rolit-ticket-lookup"}


# ---- full durable flow: lost response, recovery by lookup, one ticket
def test_lost_response_is_recovered_by_lookup_through_the_durable_runner(tmp_path):
    tickets, calls = {}, {"post": 0}

    def handler(req):
        if req.method == "POST":
            calls["post"] += 1
            body = json.loads(req.content)
            tickets.setdefault(body["external_key"], {"id": f"T-{len(tickets) + 1}"})
            if calls["post"] == 1:
                raise httpx.ReadError("connection reset after the server accepted the write")
            return httpx.Response(201, json=tickets[body["external_key"]])
        key = req.url.params["external_key"]
        return httpx.Response(200, json=tickets[key]) if key in tickets else httpx.Response(404)

    conn = connector(handler, lookup_path="/lookup?external_key={key}")
    tool = Tool(
        "create_ticket",
        "d",
        Args,
        lambda a: {},
        scope="s",
        side_effect=SideEffect.WRITE,
        connector=conn,
    )
    store = SqliteRunStore(tmp_path / "r.db")
    store.migrate()
    a = agent(tool)
    r1 = DurableRunner(
        Scripted([turn(call("create_ticket", {"n": 1}))]), store, Scope("t"), worker_id="w1"
    ).run(a, mode="live")
    assert r1.status.value == "waiting_external"
    r2 = DurableRunner(
        Scripted([ModelTurn(text="done")]), store, Scope("t"), worker_id="w2"
    ).resume(a, r1.run_id)
    assert r2.status.value == "succeeded" and len(tickets) == 1 and calls["post"] == 1
    intent = store.intents(Scope("t"), r1.run_id)[0]
    assert intent.state is ActionState.CONFIRMED and intent.external_id == "T-1"
