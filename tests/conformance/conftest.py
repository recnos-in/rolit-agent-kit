import os
import uuid

import pytest

from rolit.memory import SqliteSessionStore
from rolit.memory.postgres import PostgresSessionStore


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path):
    if request.param == "sqlite":
        s = SqliteSessionStore(tmp_path / "s.db")
    else:
        dsn = os.environ.get("ROLIT_TEST_POSTGRES_DSN")
        if not dsn:
            pytest.skip("set ROLIT_TEST_POSTGRES_DSN to run the PostgreSQL conformance suite")
        s = PostgresSessionStore(dsn)
    s.migrate()
    return s


@pytest.fixture
def tenant():
    """Unique tenant per test so a shared PostgreSQL database needs no cleanup."""
    from rolit.memory import Scope

    return Scope(f"t-{uuid.uuid4().hex[:8]}", "p1")


class FakeClock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture(params=["sqlite", "postgres"])
def runs(request, tmp_path, clock):
    from rolit.durable import PostgresRunStore, SqliteRunStore

    if request.param == "sqlite":
        s = SqliteRunStore(tmp_path / "runs.db", clock)
    else:
        dsn = os.environ.get("ROLIT_TEST_POSTGRES_DSN")
        if not dsn:
            pytest.skip("set ROLIT_TEST_POSTGRES_DSN to run the PostgreSQL conformance suite")
        s = PostgresRunStore(dsn, clock)
    s.migrate()
    return s
