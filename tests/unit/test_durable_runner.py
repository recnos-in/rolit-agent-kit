import pytest
from test_runner import Args, Scripted, agent, call, turn

from rolit.agents import ApprovalResponse, RunStatus, SideEffect, Tool
from rolit.durable import (
    ActionState,
    ConnectorResult,
    DurableRunner,
    LeaseLost,
    RunTerminal,
    SqliteRunStore,
)
from rolit.durable.journal import ActionJournal
from rolit.memory import Scope


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class Conn:
    name = "ticket"

    def __init__(self, lookup=True, idem=False, crash_once=False):
        self.supports_lookup, self.supports_idempotency = lookup, idem
        self.effects, self.calls, self.crash_once = {}, 0, crash_once

    def execute(self, key, payload):
        self.calls += 1
        self.effects.setdefault(key, f"T-{len(self.effects) + 1}")
        if self.crash_once:
            self.crash_once = False
            raise ConnectionError("lost after acceptance")
        return ConnectorResult(self.effects[key], {"ticket": self.effects[key]})

    def lookup(self, key):
        return (
            ConnectorResult(self.effects[key], {"ticket": self.effects[key]})
            if key in self.effects
            else None
        )


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    store = SqliteRunStore(tmp_path / "d.db", clock)
    store.migrate()
    return store, Scope("t1"), clock


def writer(conn):
    return Tool(
        "t",
        "d",
        Args,
        lambda a: {"unused": 1},
        scope="s",
        side_effect=SideEffect.WRITE,
        connector=conn,
    )


def worker(port, env, name="w1", ttl=30.0):
    store, scope, _ = env
    return DurableRunner(port, store, scope, worker_id=name, lease_ttl=ttl)


def test_run_commits_checkpoints_and_ordered_events(env):
    store, scope, _ = env
    port = Scripted([turn(call("t", {"n": 1})), turn(text="done")])
    r = worker(port, env).run(agent(writer(Conn())), mode="live")
    rec = store.load_run(scope, r.run_id)
    assert r.status is RunStatus.SUCCEEDED and rec.status == "succeeded"
    seqs = [e.seq for e in store.events_after(scope, r.run_id)]
    assert seqs == sorted(seqs) and len(seqs) >= 4 and seqs[0] == 1
    with pytest.raises(RunTerminal):  # terminal is immutable
        store.acquire_lease(scope, r.run_id, "late", 5)


def test_hard_crash_mid_run_then_another_worker_resumes_after_lease_expiry(env, monkeypatch):
    store, scope, clock = env
    a = agent(writer(Conn()))

    class Dies(Scripted):
        def complete(self, model, messages, tools, timeout):
            if not self.turns:
                raise KeyboardInterrupt("worker killed")
            return super().complete(model, messages, tools, timeout)

    monkeypatch.setattr(store, "release_lease", lambda *a, **k: None)  # a crash releases nothing
    with pytest.raises(KeyboardInterrupt):
        worker(Dies([turn(call("t", {"n": 1}))]), env, "w1", ttl=30).run(a, mode="live")
    run_id = _only_run(store, scope)
    rec = store.load_run(scope, run_id)
    assert rec.status == "running" and rec.checkpoint.next_step == 1  # checkpointed after step 1
    clock.now += 31  # worker 1's lease lapses
    out = worker(Scripted([turn(text="finished")]), env, "w2").resume(a, run_id)
    assert out.status is RunStatus.SUCCEEDED and out.output == "finished"
    assert out.usage.steps == 2  # step 1 was not redone


def _only_run(store, scope):
    with store._tx() as cx:
        return cx.execute("SELECT run_id FROM rolit_runs").fetchone()[0]


def test_ambiguous_effect_is_recovered_by_lookup_and_never_repeated(env):
    _store, _scope, _ = env
    conn = Conn(lookup=True, crash_once=True)
    a = agent(writer(conn))
    r1 = worker(Scripted([turn(call("t", {"n": 1}))]), env).run(a, mode="live")
    assert r1.status is RunStatus.WAITING_EXTERNAL and conn.calls == 1
    r2 = worker(Scripted([turn(text="ok")]), env, "w2").resume(a, r1.run_id)
    assert r2.status is RunStatus.SUCCEEDED and conn.calls == 1 and len(conn.effects) == 1
    tool_msgs = [m for m in r2.state.messages if m["role"] == "tool"]
    assert "T-1" in tool_msgs[0]["content"]  # the model sees the real outcome


def test_unreconcilable_effect_waits_for_a_human_then_completes(env):
    store, scope, _ = env
    conn = Conn(lookup=False, idem=False, crash_once=True)
    a = agent(writer(conn))
    r1 = worker(Scripted([turn(call("t", {"n": 1}))]), env).run(a, mode="live")
    r2 = worker(Scripted([]), env, "w2").resume(a, r1.run_id)  # nothing may resend
    assert r2.status is RunStatus.AWAITING_APPROVAL and r2.state.reconciliations
    assert conn.calls == 1
    info = r2.state.reconciliations[0]
    ActionJournal(store, scope, r1.run_id).resolve_manually(
        info["action_key"], happened=True, external_id="T-1", lease=None
    )
    r3 = worker(Scripted([turn(text="ok")]), env, "w3").resume(a, r1.run_id)
    assert r3.status is RunStatus.SUCCEEDED and conn.calls == 1
    assert store.intents(scope, r1.run_id)[0].state is ActionState.CONFIRMED


def test_stale_worker_is_fenced_out_of_checkpointing(env):
    store, scope, clock = env
    a = agent(writer(Conn()))

    class SlowThenOther(Scripted):
        """While worker A is 'stalled' in the model call, worker B takes over the run."""

        def complete(self, model, messages, tools, timeout):
            if not getattr(self, "taken", False):
                self.taken = True
                clock.now += 31
                run_id = _only_run(store, scope)
                store.acquire_lease(scope, run_id, "w2", 30)
            return super().complete(model, messages, tools, timeout)

    with pytest.raises(LeaseLost):
        worker(SlowThenOther([turn(text="x")]), env, "w1", ttl=30).run(a, mode="live")
    run_id = _only_run(store, scope)
    assert store.load_run(scope, run_id).status == "running"  # A's result never landed


def test_approval_survives_worker_change(env):
    _store, _scope, _ = env
    ran = []
    ext = Tool(
        "t",
        "d",
        Args,
        lambda a: ran.append(a.n) or {"sent": a.n},
        scope="s",
        side_effect=SideEffect.EXTERNAL,
    )
    a = agent(ext)
    r1 = worker(Scripted([turn(call("t", {"n": 1}))]), env).run(a, mode="live")
    assert r1.status is RunStatus.AWAITING_APPROVAL and not ran
    req = r1.approvals[0]
    r2 = worker(Scripted([turn(text="done")]), env, "w2").resume(
        a, r1.run_id, [ApprovalResponse(req.action_id, True, "rev", req.payload_digest)]
    )
    assert r2.status is RunStatus.SUCCEEDED and ran == [1]
