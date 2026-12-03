import json

from test_runner import Scripted, agent, call, tool, turn

from rolit.agents import ApprovalResponse, Runner, RunStatus, SideEffect
from rolit.durable import (
    Checkpoint,
    CommitRequest,
    NewRunEvent,
    SqliteRunStore,
    from_checkpoint,
    to_checkpoint,
)
from rolit.memory import Scope


def test_crash_while_awaiting_approval_then_another_worker_resumes(tmp_path):
    scope, ran = Scope("t1"), []
    a = agent(tool(effect=SideEffect.EXTERNAL, fn=lambda x: ran.append(x.n) or {"sent": x.n}))
    port = Scripted([turn(call("t", {"n": 1})), turn(text="done")])

    # worker A: runs to the approval gate, commits a checkpoint, then "crashes"
    store = SqliteRunStore(tmp_path / "d.db")
    store.migrate()
    first = Runner(port).run(a, mode="live")
    assert first.status is RunStatus.AWAITING_APPROVAL
    store.create_run(scope, first.run_id, Checkpoint(config_version=a.content_hash()))
    lease_a = store.acquire_lease(scope, first.run_id, "worker-a", ttl=30)
    cp = to_checkpoint(first.state, a.content_hash())
    json.dumps(cp.to_dict())  # must be plainly serializable
    store.commit(
        scope,
        first.run_id,
        CommitRequest(
            0,
            "awaiting_approval",
            cp,
            [NewRunEvent("approval", {"action": first.approvals[0].action_id})],
        ),
        lease_a,
    )
    assert not ran

    # worker B: a new process, new store handle, reads only what was committed
    store_b = SqliteRunStore(tmp_path / "d.db")
    rec = store_b.load_run(scope, first.run_id)
    state = from_checkpoint(rec.checkpoint)
    req = state.approvals[0]
    resumed = Runner(port).resume(
        a, state, [ApprovalResponse(req.action_id, True, "reviewer", req.payload_digest)]
    )
    assert resumed.status is RunStatus.SUCCEEDED and ran == [1]  # effect ran exactly once


def test_checkpoint_contains_no_api_key():
    a = agent(tool())
    r = Runner(Scripted([turn(text="x")])).run(a, mode="live")
    blob = json.dumps(to_checkpoint(r.state, "v").to_dict())
    assert "rk-" not in blob and "Authorization" not in blob
