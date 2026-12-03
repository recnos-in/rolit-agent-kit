"""One SQL implementation of `SessionStore`; SQLite and PostgreSQL differ only in a `Backend`.

The conditional `UPDATE ... WHERE revision = ?` is the single atomic gate: of two writers
holding the same expected revision exactly one matches a row.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Protocol

from rolit.audit import AuditRecord, AuditSink
from rolit.memory import migrations
from rolit.memory.store import (
    PROTOCOL_VERSION,
    Retention,
    RevisionConflict,
    SchemaNotMigrated,
    SessionExists,
    SessionNotFound,
    StoreCapabilities,
)
from rolit.memory.types import (
    AppendResult,
    Event,
    Fact,
    NewEvent,
    Scope,
    Session,
    Summary,
)

COMPONENT = "session_store"


class Backend(Protocol):
    """What differs between databases: how to open a transaction and the SQL dialect."""

    capabilities: StoreCapabilities

    def transaction(self) -> Any: ...  # context manager yielding a DB-API-like connection
    def sql(self, statement: str) -> str: ...  # adapt `?` placeholders
    def is_unique_violation(self, exc: Exception) -> bool: ...


def _facts_to_json(facts: Mapping[str, Fact]) -> str:
    return json.dumps(
        {
            k: {"value": f.value, "evidence_refs": list(f.evidence_refs), "verified": f.verified}
            for k, f in facts.items()
        },
        sort_keys=True,
    )


def _facts_from_json(raw: str) -> dict[str, Fact]:
    return {
        k: Fact(v["value"], tuple(v["evidence_refs"]), v["verified"])
        for k, v in json.loads(raw).items()
    }


def _summary_from_json(raw: str | None) -> Summary | None:
    if not raw:
        return None
    d = json.loads(raw)
    return Summary(d["version"], d["text"], d["covers_through_seq"])


class SqlSessionStore:
    protocol_version = PROTOCOL_VERSION

    def __init__(
        self, backend: Backend, retention: Retention | None = None, audit: AuditSink | None = None
    ) -> None:
        # Deletions leave a record in `audit` (ids only). It lives outside the database
        # schema on purpose: a schema change would stop the previous release reading it.
        self.audit = audit
        self._b = backend
        self.capabilities = backend.capabilities
        self.retention = retention or Retention()

    # ---- schema
    def migrate(self) -> int:
        """Apply pending migrations. Always explicit; no operation migrates implicitly."""
        with self._b.transaction() as cx:
            cx.execute(migrations.VERSION_TABLE)
            current = self._version(cx)
            for version, statements in migrations.MIGRATIONS:
                if version > current:
                    for stmt in statements:
                        cx.execute(stmt)
                    self._set_version(cx, version, current)
                    current = version
        return current

    def _version(self, cx: Any) -> int:
        cur = cx.execute(
            self._b.sql("SELECT version FROM rolit_schema_version WHERE component = ?"),
            (COMPONENT,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0

    def _set_version(self, cx: Any, version: int, previous: int) -> None:
        if previous == 0:
            cx.execute(
                self._b.sql("INSERT INTO rolit_schema_version VALUES (?, ?)"), (COMPONENT, version)
            )
        else:
            cx.execute(
                self._b.sql("UPDATE rolit_schema_version SET version = ? WHERE component = ?"),
                (version, COMPONENT),
            )

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with self._b.transaction() as cx:
            try:
                version = self._version(cx)
            except Exception as exc:  # table missing
                raise SchemaNotMigrated("run store.migrate() before use") from exc
            if version != migrations.LATEST:
                raise SchemaNotMigrated(
                    f"schema is at version {version}, need {migrations.LATEST}: run store.migrate()"
                )
            yield cx

    # ---- sessions
    def create_session(self, scope: Scope, session_id: str) -> Session:
        now = time.time()
        with self._tx() as cx:
            try:
                cx.execute(
                    self._b.sql("INSERT INTO rolit_sessions VALUES (?, ?, ?, 0, 0, '{}', NULL, ?)"),
                    (scope.tenant_id, scope.project_id, session_id, now),
                )
            except Exception as exc:
                if self._b.is_unique_violation(exc):
                    raise SessionExists(session_id) from exc
                raise
        return Session(session_id, scope, 0, 0, {}, None, now)

    def load_session(self, scope: Scope, session_id: str) -> Session:
        with self._tx() as cx:
            return self._load(cx, scope, session_id)

    def _load(self, cx: Any, scope: Scope, session_id: str) -> Session:
        row = cx.execute(
            self._b.sql(
                "SELECT revision, last_seq, facts, summary, created_at FROM rolit_sessions "
                "WHERE tenant_id = ? AND project_id = ? AND session_id = ?"
            ),
            (scope.tenant_id, scope.project_id, session_id),
        ).fetchone()
        if row is None:
            raise SessionNotFound(session_id)  # same error for "missing" and "not yours"
        return Session(
            session_id,
            scope,
            int(row[0]),
            int(row[1]),
            _facts_from_json(row[2]),
            _summary_from_json(row[3]),
            float(row[4]),
        )

    def delete_session(self, scope: Scope, session_id: str) -> bool:
        key = (scope.tenant_id, scope.project_id, session_id)
        with self._tx() as cx:
            for table in ("rolit_events", "rolit_operations"):
                cx.execute(
                    self._b.sql(
                        f"DELETE FROM {table} WHERE tenant_id = ? "
                        "AND project_id = ? AND session_id = ?"
                    ),
                    key,
                )
            cur = cx.execute(
                self._b.sql(
                    "DELETE FROM rolit_sessions WHERE tenant_id = ? AND project_id = ? "
                    "AND session_id = ?"
                ),
                key,
            )
            deleted = bool(cur.rowcount)
        if deleted:
            self._record_deletion(scope.tenant_id, scope.project_id, session_id, "deleted")
        return deleted

    def _record_deletion(self, tenant: str, project: str, session_id: str, outcome: str) -> None:
        if self.audit is not None:
            self.audit.write(
                AuditRecord(
                    "deletion",
                    outcome,
                    tenant_id=tenant,
                    detail={"session_id": session_id, "project_id": project},
                )
            )

    def events_after(
        self, scope: Scope, session_id: str, cursor: int = 0, limit: int = 1000
    ) -> list[Event]:
        with self._tx() as cx:
            self._load(cx, scope, session_id)  # enforces tenant scope first
            rows = cx.execute(
                self._b.sql(
                    "SELECT seq, type, payload, op_id, created_at FROM rolit_events "
                    "WHERE tenant_id = ? AND project_id = ? AND session_id = ? AND seq > ? "
                    "ORDER BY seq LIMIT ?"
                ),
                (scope.tenant_id, scope.project_id, session_id, cursor, limit),
            ).fetchall()
        return [Event(int(r[0]), r[1], json.loads(r[2]), r[3], float(r[4])) for r in rows]

    def append(
        self,
        scope: Scope,
        session_id: str,
        *,
        op_id: str,
        expected_revision: int,
        events: Sequence[NewEvent] = (),
        facts: Mapping[str, Fact] | None = None,
        summary: Summary | None = None,
    ) -> AppendResult:
        now = time.time()
        key = (scope.tenant_id, scope.project_id, session_id)
        with self._tx() as cx:
            session = self._load(cx, scope, session_id)
            done = self._operation(cx, key, op_id)
            if done is not None:  # retry of a completed operation: record exactly once
                return AppendResult(done[0], done[1], deduplicated=True)
            if session.revision != expected_revision:
                raise RevisionConflict(expected_revision, session.revision)
            merged = {**session.facts, **(facts or {})}
            cur = cx.execute(
                self._b.sql(
                    "UPDATE rolit_sessions SET revision = revision + 1, last_seq = last_seq + ?, "
                    "facts = ?, summary = ? WHERE tenant_id = ? AND project_id = ? "
                    "AND session_id = ? AND revision = ?"
                ),
                (
                    len(events),
                    _facts_to_json(merged),
                    self._summary_json(summary or session.summary),
                    *key,
                    expected_revision,
                ),
            )
            if cur.rowcount != 1:  # lost the race to a concurrent writer
                done = self._operation(cx, key, op_id)  # ...which may have been this very op
                if done is not None:
                    return AppendResult(done[0], done[1], deduplicated=True)
                raise RevisionConflict(expected_revision, self._actual(cx, key))
            for offset, ev in enumerate(events, start=1):
                cx.execute(
                    self._b.sql("INSERT INTO rolit_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)"),
                    (
                        *key,
                        session.last_seq + offset,
                        ev.type,
                        json.dumps(ev.payload, sort_keys=True),
                        op_id,
                        now,
                    ),
                )
            revision, last_seq = expected_revision + 1, session.last_seq + len(events)
            cx.execute(
                self._b.sql("INSERT INTO rolit_operations VALUES (?, ?, ?, ?, ?, ?)"),
                (*key, op_id, revision, last_seq),
            )
        return AppendResult(revision, last_seq)

    def purge_expired(self, now: float | None = None) -> int:
        age = self.retention.max_age_seconds
        if age is None:
            return 0
        cutoff = (time.time() if now is None else now) - age
        with self._tx() as cx:
            doomed = cx.execute(
                self._b.sql(
                    "SELECT tenant_id, project_id, session_id FROM rolit_sessions "
                    "WHERE created_at < ?"
                ),
                (cutoff,),
            ).fetchall()
            for key in doomed:
                for table in ("rolit_events", "rolit_operations", "rolit_sessions"):
                    cx.execute(
                        self._b.sql(
                            f"DELETE FROM {table} WHERE tenant_id = ? "
                            "AND project_id = ? AND session_id = ?"
                        ),
                        tuple(key),
                    )
        for tenant, project, session_id in doomed:
            self._record_deletion(tenant, project, session_id, "expired")
        return len(doomed)

    # ---- helpers
    def _operation(self, cx: Any, key: tuple[str, str, str], op_id: str) -> tuple[int, int] | None:
        row = cx.execute(
            self._b.sql(
                "SELECT revision, last_seq FROM rolit_operations WHERE tenant_id = ? "
                "AND project_id = ? AND session_id = ? AND op_id = ?"
            ),
            (*key, op_id),
        ).fetchone()
        return (int(row[0]), int(row[1])) if row else None

    def _actual(self, cx: Any, key: tuple[str, str, str]) -> int:
        row = cx.execute(
            self._b.sql(
                "SELECT revision FROM rolit_sessions WHERE tenant_id = ? AND project_id = ? "
                "AND session_id = ?"
            ),
            key,
        ).fetchone()
        return int(row[0]) if row else -1

    @staticmethod
    def _summary_json(summary: Summary | None) -> str | None:
        if summary is None:
            return None
        return json.dumps(
            {
                "version": summary.version,
                "text": summary.text,
                "covers_through_seq": summary.covers_through_seq,
            }
        )
