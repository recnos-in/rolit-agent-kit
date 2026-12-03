"""SQLite adapter for development and CI."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from rolit.audit import AuditSink
from rolit.memory.sql_store import SqlSessionStore
from rolit.memory.store import Retention, StoreCapabilities


class SqliteBackend:
    capabilities = StoreCapabilities(persistent_writes=True, event_replay=True, fenced_leases=False)

    def __init__(self, path: str | Path) -> None:
        if str(path) == ":memory:":
            raise ValueError("use a file path: each transaction opens its own connection")
        self._path = str(path)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        cx = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        try:
            cx.execute("BEGIN IMMEDIATE")  # take the write lock up front: no lost updates
            yield cx
            cx.execute("COMMIT")
        except BaseException:
            if cx.in_transaction:
                cx.execute("ROLLBACK")
            raise
        finally:
            cx.close()

    @staticmethod
    def sql(statement: str) -> str:
        return statement

    @staticmethod
    def is_unique_violation(exc: Exception) -> bool:
        return isinstance(exc, sqlite3.IntegrityError)


class SqliteSessionStore(SqlSessionStore):
    def __init__(
        self, path: str | Path, retention: Retention | None = None, audit: AuditSink | None = None
    ) -> None:
        super().__init__(SqliteBackend(path), retention, audit)
