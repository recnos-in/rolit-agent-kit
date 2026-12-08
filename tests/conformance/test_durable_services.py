"""Webhooks, scheduler and replay-window recovery on every `RunStore`."""

import json

import pytest

from rolit.agents.workflows.warranty import DecisionsJudge
from rolit.durable import (
    Checkpoint,
    Concurrency,
    Every,
    FireState,
    InvalidSignature,
    MalformedWebhook,
    Outcome,
    ReplayWindowGuard,
    Scheduler,
    SignatureScheme,
    StaleTimestamp,
    Trigger,
    UnknownTenant,
    WebhookReceiver,
    WebhookVerifier,
)
from rolit.memory import Scope

SCHEME = SignatureScheme()
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
PREVIOUS = "whsec_cHJldmlvdXMtc2VjcmV0LWtleS0zMi1ieXRlcyE="
WRONG = "whsec_d3Jvbmctc2VjcmV0LWtleS0zMi1ieXRlcyEhIQ=="


def signed(body: dict, clock, event_id="evt-1", secret=SECRET, ts=None):
    raw = json.dumps(body).encode()
    ts = int(clock()) if ts is None else ts
    return {
        "Webhook-Id": event_id,
        "Webhook-Timestamp": str(ts),
        "Webhook-Signature": SCHEME.sign(secret, event_id, ts, raw),
    }, raw


@pytest.fixture
def hook(runs, tenant, clock):
    applied = []
    receiver = WebhookReceiver(
        WebhookVerifier([SECRET, PREVIOUS], tolerance_seconds=300, clock=clock),
        runs,
        lambda ev: tenant if ev.data.get("tenant") == "mine" else None,
        lambda scope, ev: applied.append((scope, ev.id)),
    )
    return receiver, applied


BODY = {"type": "generation.completed", "data": {"tenant": "mine", "job": "img_1"}}


# ---- webhooks (4.4)
def test_valid_delivery_is_applied_once_and_replay_is_acknowledged_not_applied(hook, clock):
    rx, applied = hook
    h, raw = signed(BODY, clock)
    assert rx.handle(h, raw) is Outcome.APPLIED
    assert rx.handle(h, raw) is Outcome.DUPLICATE
    assert len(applied) == 1


def test_bad_signature_rejected_and_nothing_applied(hook, clock):
    rx, applied = hook
    h, raw = signed(BODY, clock, secret=WRONG)
    with pytest.raises(InvalidSignature):
        rx.handle(h, raw)
    h, raw = signed(BODY, clock)
    with pytest.raises(InvalidSignature):
        rx.handle(h, raw + b" ")  # body tampered after signing
    h, raw = signed(BODY, clock)
    with pytest.raises(InvalidSignature):
        rx.handle({**h, "Webhook-Id": "evt-other"}, raw)  # the event id is signed too
    assert applied == []


def test_signature_matches_the_backend_signer(clock):
    """Vector produced by `Rolit-Backend` `WebhookSigner.header` with both rotation secrets."""
    raw = b'{"id":"evt_01HZX","type":"generation.completed","data":{"id":"gen_1"}}'
    header = (
        "v1,OoZNH3/syL0M2zbQn3c9Y4Jb58ZrQok3EMAVg6uxwk0= "
        "v1,AluvSFckJoufm1uN2EZSQ7x9waR3XoKrGmNdUX6JUtU="
    )
    assert SCHEME.sign(SECRET, "evt_01HZX", 1764979200, raw) == header.split()[0]
    assert SCHEME.sign(PREVIOUS, "evt_01HZX", 1764979200, raw) == header.split()[1]
    headers = {"webhook-id": "evt_01HZX", "webhook-timestamp": "1764979200"}
    for secrets in ([SECRET], [PREVIOUS]):  # either secret alone verifies the dual header
        ev = WebhookVerifier(secrets, clock=lambda: 1764979200.0).verify(
            {**headers, "webhook-signature": header}, raw
        )
        assert (ev.id, ev.type, ev.data) == ("evt_01HZX", "generation.completed", {"id": "gen_1"})


def test_stale_timestamp_rejected_even_with_valid_signature(hook, clock):
    rx, applied = hook
    h, raw = signed(BODY, clock, ts=int(clock()) - 301)
    with pytest.raises(StaleTimestamp):
        rx.handle(h, raw)
    assert applied == []


def test_rotation_overlap_accepts_previous_secret(hook, clock):
    rx, _ = hook
    h, raw = signed(BODY, clock, secret=PREVIOUS)
    assert rx.handle(h, raw) is Outcome.APPLIED


def test_unknown_tenant_rejected_before_applying(hook, clock):
    rx, applied = hook
    h, raw = signed({"type": "x", "data": {"tenant": "someone"}}, clock)
    with pytest.raises(UnknownTenant):
        rx.handle(h, raw)
    assert applied == []


def test_missing_headers_malformed(hook):
    rx, _ = hook
    with pytest.raises(MalformedWebhook):
        rx.handle({}, b"{}")


def test_failed_apply_releases_the_event_so_the_sender_retry_succeeds(runs, tenant, clock):
    calls = []

    def flaky(scope, ev):
        calls.append(ev.id)
        if len(calls) == 1:
            raise RuntimeError("db down")

    rx = WebhookReceiver(WebhookVerifier([SECRET], clock=clock), runs, lambda e: tenant, flaky)
    h, raw = signed(BODY, clock)
    with pytest.raises(RuntimeError):
        rx.handle(h, raw)
    assert rx.handle(h, raw) is Outcome.APPLIED and len(calls) == 2


def test_dedup_is_tenant_scoped(runs, tenant, clock):
    # Derived from the per-test tenant so the Postgres run leaves no fixed-tenant claim
    # behind: a second run against the same database must start clean.
    other = Scope(f"{tenant.tenant_id}-other", "p1")
    seen = []
    rx = WebhookReceiver(
        WebhookVerifier([SECRET], clock=clock),
        runs,
        lambda e: tenant if e.data["t"] == 1 else other,
        lambda s, e: seen.append(s.tenant_id),
    )
    for t in (1, 2):
        h, raw = signed({"type": "x", "data": {"t": t}}, clock)
        assert rx.handle(h, raw) is Outcome.APPLIED  # same event id, different tenants
    assert len(seen) == 2


# ---- scheduler (4.5)
@pytest.fixture
def sched(runs, tenant, clock):
    runs.create_run(tenant, "active-run", Checkpoint(config_version="c"))
    started, active = [], set()

    def launch(trigger, fire):
        run_id = f"run-{len(started)}"
        started.append(run_id)
        active.add(run_id)
        return run_id

    s = Scheduler(runs, tenant, launch, lambda rid: rid in active)
    return s, started, active


def every(**kw):
    return Trigger(
        "nightly", Every(seconds=60, start=1000, max_fires=kw.pop("max_fires", 10)), **kw
    )


def test_schedule_must_be_bounded():
    with pytest.raises(ValueError):
        Every(seconds=60, start=0)


def test_fires_once_per_scheduled_time_even_when_ticked_repeatedly(sched):
    s, started, _active = sched
    t = every(concurrency=Concurrency.ALLOW)
    s.tick(t, now=1000)
    s.tick(t, now=1000)
    s.tick(t, now=1001)
    assert len(started) == 1


def test_overlap_under_skip_policy_records_the_skip_and_starts_nothing(sched):
    s, started, active = sched
    t = every(concurrency=Concurrency.SKIP)
    s.tick(t, now=1000)
    s.tick(t, now=1060)  # previous run still active
    assert len(started) == 1 and s.status(t) == {"started": 1, "skipped": 1}
    active.clear()
    s.tick(t, now=1120)
    assert len(started) == 2


def test_queue_policy_holds_one_and_starts_it_when_the_run_finishes(sched):
    s, started, active = sched
    t = every(concurrency=Concurrency.QUEUE)
    s.tick(t, now=1000)
    s.tick(t, now=1060)
    s.tick(t, now=1120)
    assert len(started) == 1 and s.status(t)["queued"] == 2
    active.clear()
    s.tick(t, now=1121)
    assert len(started) == 2 and s.status(t)["skipped"] == 1  # older queued fire superseded


def test_launch_failure_is_observable_not_silent(runs, tenant):
    def boom(trigger, fire):
        raise RuntimeError("no worker")

    s = Scheduler(runs, tenant, boom, lambda r: False)
    t = every(concurrency=Concurrency.ALLOW)
    fires = s.tick(t, now=1000)
    assert fires[0].state is FireState.FAILED and "no worker" in fires[0].error
    assert s.status(t) == {"failed": 1}


def test_bounded_schedule_stops_and_catch_up_is_limited(sched):
    s, started, _active = sched
    t = every(concurrency=Concurrency.ALLOW, max_fires=3)
    s.tick(t, now=1000 + 60 * 50)  # a long stall: 3 missed fires, only the newest starts
    s.tick(t, now=1000 + 60 * 60)  # nothing more is due: the schedule is exhausted
    assert len(started) == 1 and s.status(t) == {"skipped": 2, "started": 1}


def test_two_scheduler_processes_start_a_fire_once(runs, tenant):
    started = []
    mk = lambda: Scheduler(
        runs, tenant, lambda tr, f: started.append(1) or f"r{len(started)}", lambda r: False
    )
    t = every(concurrency=Concurrency.ALLOW)
    mk().tick(t, now=1000)
    mk().tick(t, now=1000)
    assert len(started) == 1


# ---- replay window (4.7)
def test_resume_after_eight_days_issues_new_run_id_and_records_visible_spend(runs, tenant, clock):
    spends = []
    guard = ReplayWindowGuard(runs, tenant, clock=clock, on_new_spend=spends.append)
    first = guard.resolve("case-1:rubric:abc")
    assert first.run_id == "case-1:rubric:abc" and not first.new_spend
    clock.advance(2 * 86400)
    assert guard.resolve("case-1:rubric:abc") == first  # inside the window: a safe replay
    clock.advance(6 * 86400)  # eight days after the first judgment
    late = guard.resolve("case-1:rubric:abc")
    assert late.new_spend and late.run_id.endswith(":w1") and late.run_id != first.run_id
    assert len(spends) == 1 and spends[0].age_seconds >= 7 * 86400
    again = guard.resolve("case-1:rubric:abc")
    assert again.run_id == late.run_id and not again.new_spend and len(spends) == 1


def test_judge_uses_the_guarded_run_id(runs, tenant, clock):
    ids = []

    class Decisions:
        @staticmethod
        def judge(questions, rows, run_id):
            ids.append(run_id)
            ans = type("A", (), {"yes": 0.9})()
            return type(
                "R", (), {"results": [type("Row", (), {"answers": {"consistent": ans}})()]}
            )()

    client = type("C", (), {"decisions": Decisions})()
    guard = ReplayWindowGuard(runs, tenant, clock=clock)
    judge = DecisionsJudge(client, "r1", replay_guard=guard)

    class Ctx:
        case = type("K", (), {"case_id": "c", "claim_text": "x"})()
        fields, observations = {"a": "b"}, []

    first = judge.judge(Ctx())
    clock.advance(8 * 86400)
    late = judge.judge(Ctx())
    assert not first.new_spend and late.new_spend and ids[0] != ids[1]
