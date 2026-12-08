"""SQLite and PostgreSQL `RunStore` adapters. Only the backend differs."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from rolit.audit import AuditSink
from rolit.durable.sql_store import SqlRunStore
from rolit.memory.postgres import PostgresBackend
from rolit.memory.sqlite import SqliteBackend
from rolit.memory.store import Retention


class SqliteRunStore(SqlRunStore):
    def __init__(
        self,
        path: str | Path,
        clock: Callable[[], float] = time.time,
        retention: Retention | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        super().__init__(SqliteBackend(path), clock, retention, audit)


class PostgresRunStore(SqlRunStore):
    def __init__(
        self,
        dsn: str,
        clock: Callable[[], float] = time.time,
        retention: Retention | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        super().__init__(PostgresBackend(dsn), clock, retention, audit)
