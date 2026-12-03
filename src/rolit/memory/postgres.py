"""PostgreSQL adapter for production. Standard connection, TLS via the DSN, no vendor API."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from rolit.audit import AuditSink
from rolit.memory.sql_store import SqlSessionStore
from rolit.memory.store import Retention, StoreCapabilities


class PostgresBackend:
    capabilities = StoreCapabilities(persistent_writes=True, event_replay=True, fenced_leases=True)

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def __repr__(self) -> str:  # the DSN carries credentials
        return "PostgresBackend(dsn=<redacted>)"

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        import psycopg

        with psycopg.connect(self._dsn) as cx:  # commits on success, rolls back on error
            yield cx

    @staticmethod
    def sql(statement: str) -> str:
        return statement.replace("?", "%s")

    @staticmethod
    def is_unique_violation(exc: Exception) -> bool:
        import psycopg.errors

        return isinstance(exc, psycopg.errors.UniqueViolation)


class PostgresSessionStore(SqlSessionStore):
    def __init__(
        self, dsn: str, retention: Retention | None = None, audit: AuditSink | None = None
    ) -> None:
        super().__init__(PostgresBackend(dsn), retention, audit)

    @classmethod
    def from_env(
        cls, var: str = "ROLIT_POSTGRES_DSN", retention: Retention | None = None
    ) -> PostgresSessionStore:
        """Secret-backed configuration: the DSN comes from the environment, never from code."""
        dsn = os.environ.get(var)
        if not dsn:
            raise ValueError(f"environment variable {var} is not set")
        return cls(dsn, retention)
