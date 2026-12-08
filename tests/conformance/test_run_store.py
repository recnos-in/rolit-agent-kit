"""Durability conformance: every `RunStore` adapter must pass all of this."""

import threading

import pytest

from rolit.agents.canonical import digest
from rolit.audit import MemoryAuditSink
from rolit.durable import (
    ActionJournal,
    ActionState,
    AmbiguousAction,
    Checkpoint,
    CommitRequest,
    ConnectorResult,
    EventType,
    IntentConflict,
    LeaseHeld,
    LeaseLost,
    NewRunEvent,
    NotExecuted,
    ReconciliationRequired,
    RevisionConflict,
    RunActive,
    RunExists,
    RunNotFound,
    RunTerminal,
    action_key,
)
from rolit.memory import Retention, Scope


def cp(step=0, **kw):
    return Checkpoint(next_step=step, config_version="cfg-1", **kw)


def commit(runs, scope, run_id, rev, status="running", step=0, events=(), lease=None):
    return runs.commit(scope, run_id, CommitRequest(rev, status, cp(step), events), lease)


@pytest.fixture
def run(runs, tenant):
    runs.create_run(tenant, "r1", cp())
    return runs, tenant


# ---- run states
def test_terminal_state_is_immutable(run):
    runs, t = run
    commit(runs, t, "r1", 0, status="succeeded")
    with pytest.raises(RunTerminal):
        commit(runs, t, "r1", 1, status="running", step=9)
    rec = runs.load_run(t, "r1")
    assert rec.status == "succeeded" and rec.checkpoint.next_step == 0 and rec.revision == 1


def test_revision_conflict_writes_nothing(run):
    runs, t = run
    commit(runs, t, "r1", 0, events=[NewRunEvent("text", {"t": "a"})])
    with pytest.raises(RevisionConflict):
        commit(runs, t, "r1", 0, events=[NewRunEvent("text", {"t": "b"})])
    assert len(runs.events_after(t, "r1")) == 1


def test_concurrent_commits_exactly_one_wins(run):
    runs, t = run
    out, barrier = [], threading.Barrier(2)

    def go(i):
        barrier.wait()
        try:
            commit(runs, t, "r1", 0, step=i)
            out.append("ok")
        except RevisionConflict:
            out.append("conflict")

    ts = [threading.Thread(target=go, args=(i,)) for i in (1, 2)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert sorted(out) == ["conflict", "ok"]


def test_tenant_isolation(run):
    runs, t = run
    other = Scope("someone-else", t.project_id)
    with pytest.raises(RunNotFound):
        runs.load_run(other, "r1")
    with pytest.raises(RunNotFound):
        runs.acquire_lease(other, "r1", "w", 10)


# ---- leases and fencing
def test_expired_lease_cannot_commit_and_newer_token_wins(run, clock):
    runs, t = run
    old = runs.acquire_lease(t, "r1", "worker-a", ttl=10)
    clock.advance(11)  # worker-a stalls past its lease
    new = runs.acquire_lease(t, "r1", "worker-b", ttl=10)
    assert new.token > old.token
    with pytest.raises(LeaseLost):
        commit(runs, t, "r1", 0, step=1, lease=old)  # the stale worker is fenced out
    commit(runs, t, "r1", 0, step=2, lease=new)
    assert runs.load_run(t, "r1").checkpoint.next_step == 2


def test_expired_lease_with_no_successor_still_cannot_commit(run, clock):
    runs, t = run
    lease = runs.acquire_lease(t, "r1", "a", ttl=5)
    clock.advance(6)
    with pytest.raises(LeaseLost):
        commit(runs, t, "r1", 0, lease=lease)


def test_live_lease_blocks_second_holder_and_unleased_writes(run, clock):
    runs, t = run
    lease = runs.acquire_lease(t, "r1", "a", ttl=10)
    with pytest.raises(LeaseHeld):
        runs.acquire_lease(t, "r1", "b", ttl=10)
    with pytest.raises(LeaseLost):
        commit(runs, t, "r1", 0)  # no lease presented while another worker holds one
    renewed = runs.renew_lease(t, lease, ttl=10)
    clock.advance(9)
    commit(runs, t, "r1", 0, lease=renewed)


def test_cannot_renew_after_expiry(run, clock):
    runs, t = run
    lease = runs.acquire_lease(t, "r1", "a", ttl=5)
    clock.advance(6)
    with pytest.raises(LeaseLost):
        runs.renew_lease(t, lease, ttl=5)


def test_cannot_lease_terminal_run(run):
    runs, t = run
    commit(runs, t, "r1", 0, status="cancelled")
    with pytest.raises(RunTerminal):
        runs.acquire_lease(t, "r1", "a", 5)


# ---- events and cursors
def test_events_are_ordered_redacted_and_replay_from_cursor(run):
    runs, t = run
    commit(
        runs,
        t,
        "r1",
        0,
        events=[
            NewRunEvent("lifecycle", {"s": "running"}, step_id="s0"),
            NewRunEvent("tool", {"note": "Bearer rk-abc123 https://x/y?sig=SECRET"}),
        ],
    )
    commit(runs, t, "r1", 1, events=[NewRunEvent("text", {"t": "hi"})])
    evs = runs.events_after(t, "r1", 0)
    assert [e.seq for e in evs] == [1, 2, 3] and evs[0].step_id == "s0"
    blob = str(evs[1].payload)
    assert "rk-abc123" not in blob and "SECRET" not in blob
    assert [e.seq for e in runs.events_after(t, "r1", 2)] == [3]  # reconnect: each later event once
    assert (
        evs[0].run_id == "r1"
        and evs[0].schema_version == 1
        and evs[0].created_at.endswith("+00:00")
    )


def test_unknown_event_type_is_tolerated_and_cursor_advances(run):
    runs, t = run
    commit(runs, t, "r1", 0, events=[NewRunEvent("hologram", {"x": 1}), NewRunEvent("text", {})])
    evs = runs.events_after(t, "r1")
    assert [e.known for e in evs] == [False, True] and evs[-1].seq == 2
    assert EventType.TEXT.value in {e.type for e in evs}


def test_checkpoint_roundtrip_keeps_unknown_fields(run):
    runs, t = run
    newer = Checkpoint(
        next_step=3,
        config_version="cfg-1",
        external_ids={"job": "j-1"},
        consumed_cursor=7,
        outstanding_approvals=({"a": 1},),
        extra={"added_in_v2": {"k": "v"}},
    )
    runs.commit(t, "r1", CommitRequest(0, "running", newer))
    got = runs.load_run(t, "r1").checkpoint
    assert got == newer and got.to_dict()["added_in_v2"] == {"k": "v"}


# ---- action journal
class Conn:
    def __init__(self, idem=False, lookup=False, accept_then_crash=False, not_executed=False):
        self.name, self.supports_idempotency, self.supports_lookup = "ticket", idem, lookup
        self.effects, self.calls = {}, 0
        self.accept_then_crash, self.not_executed = accept_then_crash, not_executed

    def execute(self, key, payload):
        self.calls += 1
        if self.not_executed:
            raise NotExecuted
        if key in self.effects and self.supports_idempotency:
            return ConnectorResult(self.effects[key])
        self.effects.setdefault(key, f"T-{len(self.effects) + 1}")
        if self.accept_then_crash:
            self.accept_then_crash = False
            raise ConnectionError("lost after the provider accepted the write")
        return ConnectorResult(self.effects[key], {"ok": True})

    def lookup(self, key):
        return ConnectorResult(self.effects[key]) if key in self.effects else None


def journal(runs, t):
    return ActionJournal(runs, t, "r1")


def test_intent_is_stored_before_the_connector_runs(run):
    runs, t = run
    seen = {}

    class Spy(Conn):
        def execute(self, key, payload):
            seen["state"] = runs.intents(t, "r1")[0].state
            return super().execute(key, payload)

    journal(runs, t).execute("create_ticket", Spy(), {"n": 1}, None)
    assert seen["state"] is ActionState.SENT  # durable before the effect


def test_failure_after_provider_acceptance_is_recovered_without_repeating(run):
    runs, t = run
    conn = Conn(lookup=True, accept_then_crash=True)
    j = journal(runs, t)
    with pytest.raises(AmbiguousAction):
        j.execute("create_ticket", conn, {"n": 1}, None)
    assert conn.calls == 1 and len(conn.effects) == 1
    # a fresh process recovers: finds the pending intent, looks up the effect
    needs_human = journal(runs, t).recover({"ticket": conn}, None)
    done = runs.intents(t, "r1")[0]
    assert needs_human == [] and done.state is ActionState.CONFIRMED
    assert conn.calls == 1 and len(conn.effects) == 1  # never repeated
    assert done.external_id == "T-1"


def test_confirmed_action_replays_without_calling_the_connector(run):
    runs, t = run
    conn = Conn()
    j = journal(runs, t)
    first = j.execute("create_ticket", conn, {"n": 1}, None)
    again = j.execute("create_ticket", conn, {"n": 1}, None)
    assert conn.calls == 1 and again.external_id == first.external_id


def test_idempotent_connector_is_safely_resent_with_the_same_key(run):
    runs, t = run
    conn = Conn(idem=True, accept_then_crash=True)
    with pytest.raises(AmbiguousAction):
        journal(runs, t).execute("create_ticket", conn, {"n": 1}, None)
    out = journal(runs, t).execute("create_ticket", conn, {"n": 1}, None)
    assert out.state is ActionState.CONFIRMED and len(conn.effects) == 1  # deduped downstream


def test_unreconcilable_connector_requires_explicit_reconciliation(run):
    runs, t = run
    conn = Conn(accept_then_crash=True)  # neither idempotent nor lookup
    j = journal(runs, t)
    with pytest.raises(AmbiguousAction):
        j.execute("create_ticket", conn, {"n": 1}, None)
    with pytest.raises(ReconciliationRequired) as ei:  # a retry must not resend
        j.execute("create_ticket", conn, {"n": 1}, None)
    assert conn.calls == 1 and ei.value.request.run_id == "r1"
    requests = journal(runs, t).recover({"ticket": conn}, None)
    assert len(requests) == 1
    j.resolve_manually(requests[0].action_key, happened=True, external_id="T-1", lease=None)
    assert runs.intents(t, "r1")[0].state is ActionState.CONFIRMED


def test_provably_not_executed_may_be_attempted_again(run):
    runs, t = run
    conn = Conn(not_executed=True)
    out = journal(runs, t).execute("create_ticket", conn, {"n": 1}, None)
    assert out.state is ActionState.FAILED
    conn.not_executed = False
    assert (
        journal(runs, t).execute("create_ticket", conn, {"n": 1}, None).state
        is ActionState.CONFIRMED
    )


def test_same_key_with_different_payload_conflicts(run):
    runs, t = run
    key = action_key(t.tenant_id, "r1", "create_ticket")
    runs.record_intent(t, "r1", key, "ticket", digest({"n": 1}))
    with pytest.raises(IntentConflict):
        runs.record_intent(t, "r1", key, "ticket", digest({"n": 2}))
    assert (
        runs.record_intent(t, "r1", key, "ticket", digest({"n": 1})).state is ActionState.INTENDED
    )


def test_stale_worker_cannot_write_the_journal(run, clock):
    runs, t = run
    old = runs.acquire_lease(t, "r1", "a", 5)
    clock.advance(6)
    runs.acquire_lease(t, "r1", "b", 5)
    with pytest.raises(LeaseLost):
        runs.record_intent(t, "r1", "k", "ticket", "d", lease=old)


def test_in_flight_effect_stays_reconcilable_after_cancel(run):
    runs, t = run
    conn = Conn(lookup=True, accept_then_crash=True)
    with pytest.raises(AmbiguousAction):
        journal(runs, t).execute("create_ticket", conn, {"n": 1}, None)
    commit(runs, t, "r1", 0, status="cancelled")
    assert [i.state for i in runs.intents(t, "r1")] == [ActionState.AMBIGUOUS]  # evidence kept
    journal(runs, t).recover({"ticket": conn}, None)
    assert runs.intents(t, "r1")[0].state is ActionState.CONFIRMED


def test_crash_between_provider_acceptance_and_persistence(run):
    """The connector succeeds, then the process dies before CONFIRMED is stored."""
    runs, t = run
    conn = Conn(lookup=True)

    class DiesBeforePersisting:
        """Store proxy: the CONFIRMED write never lands (simulated process death)."""

        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def update_intent(self, scope, run_id, key, state, *a, **kw):
            if state is ActionState.CONFIRMED:
                raise KeyboardInterrupt("process died")
            return self._inner.update_intent(scope, run_id, key, state, *a, **kw)

    with pytest.raises(KeyboardInterrupt):
        ActionJournal(DiesBeforePersisting(runs), t, "r1").execute(
            "create_ticket", conn, {"n": 1}, None
        )
    assert conn.calls == 1 and runs.intents(t, "r1")[0].state is ActionState.SENT
    ActionJournal(runs, t, "r1").recover({"ticket": conn}, None)  # restart
    assert runs.intents(t, "r1")[0].state is ActionState.CONFIRMED
    assert conn.calls == 1  # the ticket was created once


# ---- retention (8.4)
def _finished_with_effects(runs, t, run_id="r1"):
    journal(runs, t).execute("create_ticket", Conn(), {"n": 1}, None)
    commit(runs, t, run_id, 0, events=[NewRunEvent("text", {"t": "a"})])
    commit(runs, t, run_id, 1, status="succeeded", step=3)


def test_delete_run_removes_content_and_leaves_a_terminal_tombstone(run):
    runs, t = run
    sink = MemoryAuditSink()
    runs.audit = sink
    _finished_with_effects(runs, t)
    assert runs.delete_run(t, "r1") is True
    rec = runs.load_run(t, "r1")
    assert rec.deleted and rec.status == "succeeded" and rec.checkpoint.next_step == 0
    assert runs.events_after(t, "r1") == [] and runs.intents(t, "r1") == []
    # the tombstone keeps the id taken: no re-create, no resume, so effects cannot re-run
    with pytest.raises(RunExists):
        runs.create_run(t, "r1", cp())
    with pytest.raises(RunTerminal):
        runs.acquire_lease(t, "r1", "w", 30)
    assert runs.delete_run(t, "r1") is False  # idempotent, recorded once
    assert [(r.kind, r.outcome, r.detail["run_id"]) for r in sink.records()] == [
        ("deletion", "deleted", "r1")
    ]


def test_active_run_cannot_be_deleted(run):
    runs, t = run
    with pytest.raises(RunActive):
        runs.delete_run(t, "r1")
    assert not runs.load_run(t, "r1").deleted


def test_delete_is_tenant_scoped(run):
    runs, t = run
    commit(runs, t, "r1", 0, status="succeeded")
    with pytest.raises(RunNotFound):
        runs.delete_run(Scope(f"{t.tenant_id}-other", "p1"), "r1")
    assert not runs.load_run(t, "r1").deleted


def test_purge_expires_only_terminal_runs_past_retention(run, clock):
    runs, t = run
    sink = MemoryAuditSink()
    runs.audit = sink
    assert runs.purge_expired() == 0  # no retention configured: keep everything
    runs.retention = Retention(max_age_seconds=3600)
    _finished_with_effects(runs, t)  # r1: terminal
    runs.create_run(t, "r2", cp())  # r2: still running
    clock.advance(1800)
    runs.create_run(t, "r3", cp())
    commit(runs, t, "r3", 0, status="failed")  # r3: terminal, but recent
    runs.purge_expired()
    assert runs.load_run(t, "r1").deleted is False  # 30 minutes: within retention
    clock.advance(1801)
    runs.purge_expired()
    assert runs.load_run(t, "r1").deleted and runs.intents(t, "r1") == []
    assert not runs.load_run(t, "r2").deleted and not runs.load_run(t, "r3").deleted
    clock.advance(10_000)
    runs.purge_expired()
    assert runs.load_run(t, "r3").deleted and not runs.load_run(t, "r2").deleted
    mine = [r.detail["run_id"] for r in sink.records() if r.tenant_id == t.tenant_id]
    assert mine == ["r1", "r3"]  # a tombstone is never purged (or recorded) twice
