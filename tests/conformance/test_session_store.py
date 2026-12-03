"""Conformance suite: every `SessionStore` adapter must pass all of this."""

import threading

import pytest

from rolit.memory import (
    Fact,
    MissingCapabilityError,
    NewEvent,
    Retention,
    RevisionConflict,
    SchemaNotMigrated,
    Scope,
    SessionExists,
    SessionNotFound,
    SqliteSessionStore,
    Summary,
    require_capabilities,
)


def msg(text, type="user_message"):
    return NewEvent(type, {"text": text})


def test_create_load_roundtrip(store, tenant):
    s = store.create_session(tenant, "s1")
    assert s.revision == 0 and store.load_session(tenant, "s1").facts == {}
    with pytest.raises(SessionExists):
        store.create_session(tenant, "s1")


def test_append_orders_events_and_replays_from_cursor(store, tenant):
    store.create_session(tenant, "s1")
    r1 = store.append(tenant, "s1", op_id="a", expected_revision=0, events=[msg("1"), msg("2")])
    r2 = store.append(tenant, "s1", op_id="b", expected_revision=r1.revision, events=[msg("3")])
    assert (r1.last_seq, r2.last_seq, r2.revision) == (2, 3, 2)
    assert [e.seq for e in store.events_after(tenant, "s1", 0)] == [1, 2, 3]
    assert [e.payload["text"] for e in store.events_after(tenant, "s1", 2)] == ["3"]


def test_facts_and_summary_update_atomically_with_events(store, tenant):
    store.create_session(tenant, "s1")
    store.append(
        tenant,
        "s1",
        op_id="a",
        expected_revision=0,
        events=[msg("x")],
        facts={"serial": Fact("ABC", ("art-1",), True)},
        summary=Summary(1, "so far", 1),
    )
    s = store.load_session(tenant, "s1")
    assert s.facts["serial"] == Fact("ABC", ("art-1",), True)
    assert s.summary == Summary(1, "so far", 1)


def test_stale_revision_conflicts_and_writes_nothing(store, tenant):
    store.create_session(tenant, "s1")
    store.append(tenant, "s1", op_id="a", expected_revision=0, events=[msg("1")])
    with pytest.raises(RevisionConflict) as ei:
        store.append(tenant, "s1", op_id="b", expected_revision=0, events=[msg("2")])
    assert ei.value.actual == 1 and len(store.events_after(tenant, "s1")) == 1


def test_concurrent_writers_exactly_one_wins(store, tenant):
    store.create_session(tenant, "s1")
    outcomes, barrier = [], threading.Barrier(2)

    def writer(op):
        barrier.wait()
        try:
            store.append(tenant, "s1", op_id=op, expected_revision=0, events=[msg(op)])
            outcomes.append("ok")
        except RevisionConflict:
            outcomes.append("conflict")

    threads = [threading.Thread(target=writer, args=(f"op{i}",)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["conflict", "ok"]
    assert len(store.events_after(tenant, "s1")) == 1


def test_repeated_operation_id_records_event_once(store, tenant):
    store.create_session(tenant, "s1")
    first = store.append(tenant, "s1", op_id="same", expected_revision=0, events=[msg("1")])
    again = store.append(tenant, "s1", op_id="same", expected_revision=0, events=[msg("1")])
    assert again.deduplicated and again.revision == first.revision
    assert len(store.events_after(tenant, "s1")) == 1


def test_tenant_isolation_reveals_nothing(store, tenant):
    store.create_session(tenant, "s1")
    store.append(tenant, "s1", op_id="a", expected_revision=0, events=[msg("secret")])
    other = Scope("someone-else", "p1")
    for call in (
        lambda: store.load_session(other, "s1"),
        lambda: store.events_after(other, "s1"),
        lambda: store.append(other, "s1", op_id="x", expected_revision=0, events=[msg("y")]),
    ):
        with pytest.raises(SessionNotFound):
            call()
    assert store.delete_session(other, "s1") is False
    assert len(store.events_after(tenant, "s1")) == 1  # untouched
    wrong_project = Scope(tenant.tenant_id, "p2")
    with pytest.raises(SessionNotFound):
        store.load_session(wrong_project, "s1")


def test_delete_removes_session_events_and_operations(store, tenant):
    store.create_session(tenant, "s1")
    store.append(tenant, "s1", op_id="a", expected_revision=0, events=[msg("1")])
    assert store.delete_session(tenant, "s1") is True
    with pytest.raises(SessionNotFound):
        store.load_session(tenant, "s1")
    store.create_session(tenant, "s1")  # a recreated session starts clean
    assert store.events_after(tenant, "s1") == []
    assert (
        store.append(tenant, "s1", op_id="a", expected_revision=0, events=[msg("n")]).last_seq == 1
    )


def test_retention_purges_only_expired(store, tenant):
    store.retention = Retention(max_age_seconds=10)
    store.create_session(tenant, "old")
    assert store.purge_expired(now=0) == 0
    import time

    purged = store.purge_expired(now=time.time() + 3600)
    assert purged >= 1
    with pytest.raises(SessionNotFound):
        store.load_session(tenant, "old")


def test_unmigrated_schema_fails_clearly(tmp_path):
    with pytest.raises(SchemaNotMigrated):
        SqliteSessionStore(tmp_path / "fresh.db").load_session(Scope("t"), "s")


def test_capability_check_names_the_missing_capability(tmp_path):
    sqlite = SqliteSessionStore(tmp_path / "c.db")
    require_capabilities(sqlite, "persistent_writes", "event_replay")
    with pytest.raises(MissingCapabilityError, match="fenced_leases"):
        require_capabilities(sqlite, "fenced_leases")


def test_restart_recovery_sees_prior_writes(tmp_path):
    path = tmp_path / "r.db"
    a = SqliteSessionStore(path)
    a.migrate()
    scope = Scope("t")
    a.create_session(scope, "s")
    a.append(
        scope,
        "s",
        op_id="o",
        expected_revision=0,
        events=[msg("hi")],
        facts={"k": Fact(1, (), True)},
    )
    b = SqliteSessionStore(path)  # a new process would do exactly this
    assert b.load_session(scope, "s").facts["k"].value == 1
    assert len(b.events_after(scope, "s")) == 1
