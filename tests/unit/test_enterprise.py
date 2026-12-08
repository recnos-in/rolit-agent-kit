"""Enterprise controls: audit trail, tenant boundaries, deletion records, trace export."""

import json

import pytest
from pydantic import BaseModel

from rolit.agents import (
    Agent,
    ApprovalResponse,
    ModelToolCall,
    ModelTurn,
    Policy,
    RequireApproval,
    Runner,
    SideEffect,
    Tool,
)
from rolit.agents.result import RunStatus
from rolit.audit import JsonlAuditSink, MemoryAuditSink, export_run
from rolit.durable.checkpoint import from_checkpoint, to_checkpoint
from rolit.memory import Retention, Scope, SqliteSessionStore

SECRET = "customer-secret-value-123"


class Args(BaseModel):
    note: str


class Port:
    def __init__(self, turns):
        self.turns = list(turns)

    def available_models(self):
        return {"m"}

    def complete(self, *_):
        return self.turns.pop(0)


class Gateway:
    def __init__(self):
        self.performed = []

    def perform(self, tool, action, args):
        self.performed.append(action)
        return {"ticket": "T-1"}


def _agent(sent):
    tool = Tool(
        "send",
        "d",
        Args,
        lambda a: sent.append(a.note) or {"ok": True},
        scope="tickets",
        side_effect=SideEffect.EXTERNAL,
    )
    return Agent(
        "a", "1", "m", tools=(tool,), policy=Policy(frozenset({"tickets"}), RequireApproval())
    )


def _awaiting(tenant="acme", sink=None):
    sent = []
    agent = _agent(sent)
    turns = [
        ModelTurn(tool_calls=(ModelToolCall("c1", "send", {"note": SECRET}),)),
        ModelTurn(text="done"),
    ]
    runner = Runner(Port(turns), tenant_id=tenant, audit=sink)
    first = runner.run(agent, mode="live")
    assert first.status is RunStatus.AWAITING_APPROVAL
    return runner, agent, first, sent


def test_audit_export_lists_approval_with_reviewer_digest_and_time():
    sink = MemoryAuditSink()
    runner, agent, first, sent = _awaiting(sink=sink)
    req = first.approvals[0]
    runner.resume(
        agent,
        first.state,
        [ApprovalResponse(req.action_id, True, "alice", req.payload_digest, tenant_id="acme")],
    )
    rows = export_run(sink, first.run_id, tenant_id="acme")
    approved = [r for r in rows if r["kind"] == "approval" and r["outcome"] == "approved"]
    assert len(approved) == 1
    a = approved[0]
    assert a["reviewer"] == "alice" and a["payload_digest"] == req.payload_digest and a["at"] > 0
    assert any(r["kind"] == "tool_call" and r["outcome"] == "executed" for r in rows)
    assert sent == [SECRET]


def test_audit_records_never_contain_content():
    sink = MemoryAuditSink()
    runner, agent, first, _ = _awaiting(sink=sink)
    req = first.approvals[0]
    runner.resume(
        agent,
        first.state,
        [ApprovalResponse(req.action_id, True, "alice", req.payload_digest, tenant_id="acme")],
    )
    assert SECRET not in json.dumps(export_run(sink, first.run_id))


def test_external_effect_is_audited_with_digest():
    sink = MemoryAuditSink()
    gw = Gateway()
    tool = Tool(
        "send",
        "d",
        Args,
        lambda a: None,
        scope="tickets",
        side_effect=SideEffect.WRITE,
        connector=object(),
    )
    agent = Agent("a", "1", "m", tools=(tool,), policy=Policy(frozenset({"tickets"})))
    turns = [
        ModelTurn(tool_calls=(ModelToolCall("c1", "send", {"note": "x"}),)),
        ModelTurn(text="ok"),
    ]
    res = Runner(Port(turns), effects=gw, tenant_id="acme", audit=sink).run(agent, mode="live")
    effects = [r for r in export_run(sink, res.run_id) if r["kind"] == "external_effect"]
    assert gw.performed == ["c1"]
    assert [e["outcome"] for e in effects] == ["settled"] and effects[0]["payload_digest"]


def test_cross_tenant_approval_is_rejected_and_audited():
    sink = MemoryAuditSink()
    runner, agent, first, sent = _awaiting("acme", sink)
    req = first.approvals[0]
    out = runner.resume(
        agent,
        first.state,
        [ApprovalResponse(req.action_id, True, "mallory", req.payload_digest, tenant_id="other")],
    )
    assert sent == [] and out.status is RunStatus.AWAITING_APPROVAL
    assert any(
        r.outcome == "denied_cross_tenant" and r.reviewer == "mallory" for r in sink.records()
    )
    # No tenant claim at all is also refused for a tenant-bound run.
    runner.resume(
        agent, first.state, [ApprovalResponse(req.action_id, True, "mallory", req.payload_digest)]
    )
    assert sent == []


def test_another_tenants_runner_cannot_resume_the_run():
    sink = MemoryAuditSink()
    _, agent, first, sent = _awaiting("acme", sink)
    intruder = Runner(Port([]), tenant_id="other", audit=sink)
    req = first.approvals[0]
    with pytest.raises(PermissionError):
        intruder.resume(
            agent,
            first.state,
            [
                ApprovalResponse(
                    req.action_id, True, "mallory", req.payload_digest, tenant_id="other"
                )
            ],
        )
    with pytest.raises(PermissionError):
        intruder.continue_run(agent, first.state)
    assert sent == [] and any(r.outcome == "denied_cross_tenant_run" for r in sink.records())


def test_export_filters_by_tenant():
    sink = MemoryAuditSink()
    _, _, first, _ = _awaiting("acme", sink)
    assert export_run(sink, first.run_id, tenant_id="acme")
    assert export_run(sink, first.run_id, tenant_id="other") == []


def test_tenant_survives_checkpoint_and_old_checkpoints_still_load():
    _, _, first, _ = _awaiting("acme")
    cp = to_checkpoint(first.state, "v1")
    assert from_checkpoint(cp).tenant_id == "acme"
    del cp.state["tenant_id"]  # a checkpoint written before tenant binding existed
    assert from_checkpoint(cp).tenant_id is None


def test_jsonl_sink_round_trips(tmp_path):
    sink = JsonlAuditSink(tmp_path / "audit.jsonl")
    _awaiting("acme", sink)
    assert [r.kind for r in sink.records()].count("approval") == 1


# ---- retention
def test_deletion_leaves_a_record_without_changing_the_schema(tmp_path):
    sink = MemoryAuditSink()
    store = SqliteSessionStore(tmp_path / "s.db", Retention(max_age_seconds=10), audit=sink)
    store.migrate()
    scope = Scope("acme", "p1")
    store.create_session(scope, "s1")
    store.create_session(scope, "s2")
    assert store.delete_session(scope, "s1")
    assert store.purge_expired(now=9_999_999_999) == 1
    rows = [(r.outcome, r.detail["session_id"], r.tenant_id) for r in sink.records()]
    assert rows == [("deleted", "s1", "acme"), ("expired", "s2", "acme")]


# ---- OpenTelemetry
def test_otel_export_omits_detail_unless_opted_in():
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from rolit.audit import AuditRecord
    from rolit.audit.otel import OtelAuditSink

    exp = InMemorySpanExporter()
    prov = TracerProvider()
    prov.add_span_processor(SimpleSpanProcessor(exp))
    rec = AuditRecord(
        "approval",
        "approved",
        "r1",
        "acme",
        reviewer="alice",
        detail={"note": "token rk-abcdef123456 here"},
    )
    OtelAuditSink(prov.get_tracer("t")).write(rec)
    OtelAuditSink(prov.get_tracer("t"), include_detail=True).write(rec)
    plain, detailed = exp.get_finished_spans()
    assert plain.attributes["rolit.reviewer"] == "alice"
    assert not any(k.startswith("rolit.detail") for k in plain.attributes)
    d = detailed.attributes["rolit.detail.note"]
    assert "rk-abcdef" not in d


# ---- organization keys and service identities (8.1)
def test_org_key_identity_is_named_on_audit_records_and_results():
    from rolit.audit import KeyIdentity

    sink = MemoryAuditSink()
    ident = KeyIdentity("ws-1", "svc-claims")
    turns = [
        ModelTurn(tool_calls=(ModelToolCall("c1", "send", {"note": "x"}),)),
        ModelTurn(text="done"),
    ]
    runner = Runner(Port(turns), tenant_id="acme", audit=sink, identity=ident)
    result = runner.run(_agent([]), mode="live")
    assert result.identity == ident
    rows = export_run(sink, result.run_id, tenant_id="acme")
    assert rows and all(
        r["organization_id"] == "ws-1" and r["service_identity_id"] == "svc-claims" for r in rows
    )


def test_key_identity_from_env():
    from rolit.audit import KeyIdentity

    assert KeyIdentity.from_env({}) is None
    env = {"ROLIT_ORGANIZATION_ID": "ws-1"}
    assert KeyIdentity.from_env(env) == KeyIdentity("ws-1", None)


def test_jsonl_audit_reads_records_with_unknown_fields(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"kind": "run", "outcome": "ok", "added_later": 1}\n')
    assert JsonlAuditSink(path).records()[0].outcome == "ok"
