"""SQL `RunStore` shared by SQLite and PostgreSQL.

Every write passes one conditional UPDATE on `rolit_runs`. The WHERE clause is the whole
safety argument: it checks the revision, that the run is not terminal, and the fence, so a
stale worker, a late update and a lost race all fail the same atomic statement.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from rolit.audit import AuditRecord, AuditSink
from rolit.client.redaction import redact_value
from rolit.durable import errors, migrations
from rolit.durable.store import PROTOCOL_VERSION, TERMINAL, CommitRequest
from rolit.durable.types import (
    EVENT_SCHEMA_VERSION,
    ActionIntent,
    ActionState,
    Checkpoint,
    CommitResult,
    Fire,
    FireState,
    Lease,
    RunEvent,
    RunRecord,
)
from rolit.memory.migrations import VERSION_TABLE
from rolit.memory.sql_store import Backend
from rolit.memory.store import Retention
from rolit.memory.types import Scope

_TERMINAL_SQL = ",".join(f"'{s}'" for s in TERMINAL)


# What remains of a deleted run. Keeping the row, content-free, means a deleted run stays
# terminal: it cannot be re-created under the same id or resumed, so its effects cannot re-run.
_TOMBSTONE = json.dumps(Checkpoint(extra={"deleted": True}).to_dict())


class SqlRunStore:
    protocol_version = PROTOCOL_VERSION

    def __init__(
        self,
        backend: Backend,
        clock: Callable[[], float] = time.time,
        retention: Retention | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        self._b = backend
        self._now = clock
        self.capabilities = backend.capabilities
        # Retention counts from a run's last update, and only terminal runs expire. Deletion
        # records go to `audit` (ids only), outside the schema, like session deletions.
        self.retention = retention or Retention()
        self.audit = audit

    # ---- schema
    def migrate(self) -> int:
        with self._b.transaction() as cx:
            cx.execute(VERSION_TABLE)
            current = self._version(cx)
            for version, statements in migrations.MIGRATIONS:
                if version > current:
                    for stmt in statements:
                        cx.execute(stmt)
                    if current == 0:
                        cx.execute(
                            self._b.sql("INSERT INTO rolit_schema_version VALUES (?, ?)"),
                            (migrations.COMPONENT, version),
                        )
                    else:
                        cx.execute(
                            self._b.sql(
                                "UPDATE rolit_schema_version SET version = ? WHERE component = ?"
                            ),
                            (version, migrations.COMPONENT),
                        )
                    current = version
        return current

    def _version(self, cx: Any) -> int:
        row = cx.execute(
            self._b.sql("SELECT version FROM rolit_schema_version WHERE component = ?"),
            (migrations.COMPONENT,),
        ).fetchone()
        return int(row[0]) if row else 0

    @contextmanager
    def _tx(self) -> Any:
        with self._b.transaction() as cx:
            try:
                version = self._version(cx)
            except Exception as exc:
                raise errors.SchemaNotMigrated("run store.migrate() before use") from exc
            if version != migrations.LATEST:
                raise errors.SchemaNotMigrated(
                    f"run store schema is at {version}, need {migrations.LATEST}: run store.migrate()"
                )
            yield cx

    # ---- runs
    def create_run(
        self, scope: Scope, run_id: str, checkpoint: Checkpoint, status: str = "queued"
    ) -> RunRecord:
        now = self._now()
        with self._tx() as cx:
            try:
                cx.execute(
                    self._b.sql(
                        "INSERT INTO rolit_runs VALUES (?, ?, ?, 0, ?, ?, ?, 0, NULL, 0, NULL, ?, ?)"
                    ),
                    (
                        scope.tenant_id,
                        scope.project_id,
                        run_id,
                        status,
                        checkpoint.config_version,
                        json.dumps(checkpoint.to_dict()),
                        now,
                        now,
                    ),
                )
            except Exception as exc:
                if self._b.is_unique_violation(exc):
                    raise errors.RunExists(run_id) from exc
                raise
            return self._load(cx, scope, run_id)

    def load_run(self, scope: Scope, run_id: str) -> RunRecord:
        with self._tx() as cx:
            return self._load(cx, scope, run_id)

    def _load(self, cx: Any, scope: Scope, run_id: str) -> RunRecord:
        row = cx.execute(
            self._b.sql(
                "SELECT status, revision, last_seq, checkpoint, lease_owner, lease_token, "
                "lease_expires, created_at, updated_at FROM rolit_runs "
                "WHERE tenant_id = ? AND project_id = ? AND run_id = ?"
            ),
            (scope.tenant_id, scope.project_id, run_id),
        ).fetchone()
        if row is None:
            raise errors.RunNotFound(run_id)
        return RunRecord(
            run_id,
            row[0],
            int(row[1]),
            int(row[2]),
            Checkpoint.from_dict(json.loads(row[3])),
            row[4],
            int(row[5]),
            None if row[6] is None else float(row[6]),
            float(row[7]),
            float(row[8]),
        )

    # ---- retention
    def delete_run(self, scope: Scope, run_id: str) -> bool:
        """Delete a terminal run's checkpoint, events and action journal, leaving a tombstone.

        Returns False if it was already deleted. Raises `RunActive` for a run that can still
        change (cancel it first) and `RunNotFound` for an unknown or other tenant's run.
        """
        with self._tx() as cx:
            rec = self._load(cx, scope, run_id)
            if rec.deleted:
                return False
            if rec.status not in TERMINAL:
                raise errors.RunActive(f"{run_id} is {rec.status}: cancel it before deleting")
            self._scrub(cx, (scope.tenant_id, scope.project_id, run_id))
        self._record_deletion(scope.tenant_id, scope.project_id, run_id, "deleted")
        return True

    def purge_expired(self, now: float | None = None) -> int:
        """Delete terminal runs last updated before the retention cutoff, across tenants."""
        age = self.retention.max_age_seconds
        if age is None:
            return 0
        cutoff = (self._now() if now is None else now) - age
        with self._tx() as cx:
            doomed = cx.execute(
                self._b.sql(
                    "SELECT tenant_id, project_id, run_id FROM rolit_runs "
                    f"WHERE status IN ({_TERMINAL_SQL}) AND updated_at < ? AND checkpoint <> ?"
                ),
                (cutoff, _TOMBSTONE),
            ).fetchall()
            for key in doomed:
                self._scrub(cx, tuple(key))
        for tenant, project, run_id in doomed:
            self._record_deletion(tenant, project, run_id, "expired")
        return len(doomed)

    def _scrub(self, cx: Any, key: tuple[Any, ...]) -> None:
        # `updated_at` is left alone: the tombstone keeps the time the run last changed.
        for table in ("rolit_run_events", "rolit_actions"):
            cx.execute(
                self._b.sql(
                    f"DELETE FROM {table} WHERE tenant_id = ? AND project_id = ? AND run_id = ?"
                ),
                key,
            )
        cx.execute(
            self._b.sql(
                "UPDATE rolit_runs SET checkpoint = ?, config_version = '', lease_owner = NULL "
                "WHERE tenant_id = ? AND project_id = ? AND run_id = ?"
            ),
            (_TOMBSTONE, *key),
        )

    def _record_deletion(self, tenant: str, project: str, run_id: str, outcome: str) -> None:
        if self.audit is not None:
            self.audit.write(
                AuditRecord(
                    "deletion",
                    outcome,
                    tenant_id=tenant,
                    detail={"run_id": run_id, "project_id": project},
                )
            )

    # ---- leases
    def acquire_lease(self, scope: Scope, run_id: str, owner: str, ttl: float) -> Lease:
        now = self._now()
        with self._tx() as cx:
            cur = cx.execute(
                self._b.sql(
                    "UPDATE rolit_runs SET lease_token = lease_token + 1, lease_owner = ?, "
                    "lease_expires = ? WHERE tenant_id = ? AND project_id = ? AND run_id = ? "
                    f"AND status NOT IN ({_TERMINAL_SQL}) "
                    "AND (lease_expires IS NULL OR lease_expires <= ?)"
                ),
                (owner, now + ttl, scope.tenant_id, scope.project_id, run_id, now),
            )
            if cur.rowcount != 1:
                rec = self._load(cx, scope, run_id)  # raises RunNotFound
                if rec.status in TERMINAL:
                    raise errors.RunTerminal(run_id)
                raise errors.LeaseHeld(f"{run_id} is leased by {rec.lease_owner}")
            rec = self._load(cx, scope, run_id)
        return Lease(run_id, owner, rec.lease_token, now + ttl)

    def renew_lease(self, scope: Scope, lease: Lease, ttl: float) -> Lease:
        now = self._now()
        with self._tx() as cx:
            cur = cx.execute(
                self._b.sql(
                    "UPDATE rolit_runs SET lease_expires = ? WHERE tenant_id = ? AND project_id = ? "
                    "AND run_id = ? AND lease_token = ? AND lease_owner = ? AND lease_expires > ?"
                ),
                (
                    now + ttl,
                    scope.tenant_id,
                    scope.project_id,
                    lease.run_id,
                    lease.token,
                    lease.owner,
                    now,
                ),
            )
            if cur.rowcount != 1:
                raise errors.LeaseLost(f"lease {lease.token} on {lease.run_id} is no longer valid")
        return Lease(lease.run_id, lease.owner, lease.token, now + ttl)

    def release_lease(self, scope: Scope, lease: Lease) -> None:
        """Give the lease back so the next worker need not wait out the TTL. Idempotent."""
        with self._tx() as cx:
            cx.execute(
                self._b.sql(
                    "UPDATE rolit_runs SET lease_expires = ? WHERE tenant_id = ? AND project_id = ? "
                    "AND run_id = ? AND lease_token = ? AND lease_owner = ?"
                ),
                (
                    self._now(),
                    scope.tenant_id,
                    scope.project_id,
                    lease.run_id,
                    lease.token,
                    lease.owner,
                ),
            )

    def _fence(self, lease: Lease | None, now: float) -> tuple[str, tuple[Any, ...]]:
        if lease is None:  # unleased writes are only allowed while nobody holds a live lease
            return "(lease_expires IS NULL OR lease_expires <= ?)", (now,)
        return "lease_token = ? AND lease_expires > ?", (lease.token, now)

    # ---- commit
    def commit(
        self, scope: Scope, run_id: str, request: CommitRequest, lease: Lease | None = None
    ) -> CommitResult:
        now = self._now()
        fence_sql, fence_args = self._fence(lease, now)
        key = (scope.tenant_id, scope.project_id, run_id)
        with self._tx() as cx:
            current = self._load(cx, scope, run_id)
            cur = cx.execute(
                self._b.sql(
                    "UPDATE rolit_runs SET revision = revision + 1, status = ?, config_version = ?, "
                    "checkpoint = ?, last_seq = last_seq + ?, updated_at = ? "
                    "WHERE tenant_id = ? AND project_id = ? AND run_id = ? AND revision = ? "
                    f"AND status NOT IN ({_TERMINAL_SQL}) AND {fence_sql}"
                ),
                (
                    request.status,
                    request.checkpoint.config_version,
                    json.dumps(request.checkpoint.to_dict()),
                    len(request.events),
                    now,
                    *key,
                    request.expected_revision,
                    *fence_args,
                ),
            )
            if cur.rowcount != 1:
                raise self._why_rejected(cx, scope, run_id, request.expected_revision, lease, now)
            stamp = datetime.fromtimestamp(now, UTC).isoformat()
            for offset, ev in enumerate(request.events, start=1):
                payload = redact_value(ev.payload)
                cx.execute(
                    self._b.sql("INSERT INTO rolit_run_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"),
                    (
                        *key,
                        current.last_seq + offset,
                        EVENT_SCHEMA_VERSION,
                        ev.type,
                        ev.step_id,
                        json.dumps(payload, sort_keys=True),
                        stamp,
                    ),
                )
        return CommitResult(request.expected_revision + 1, current.last_seq + len(request.events))

    def _why_rejected(
        self, cx: Any, scope: Scope, run_id: str, expected: int, lease: Lease | None, now: float
    ) -> Exception:
        rec = self._load(cx, scope, run_id)
        if rec.status in TERMINAL:
            return errors.RunTerminal(f"{run_id} is {rec.status}")
        live = rec.lease_expires_at is not None and rec.lease_expires_at > now
        if lease is None and live:
            return errors.LeaseLost(f"{run_id} is leased by {rec.lease_owner}")
        if lease is not None and (rec.lease_token != lease.token or not live):
            return errors.LeaseLost(f"lease {lease.token} on {run_id} expired or was superseded")
        return errors.RevisionConflict(expected, rec.revision)

    def events_after(
        self, scope: Scope, run_id: str, cursor: int = 0, limit: int = 1000
    ) -> list[RunEvent]:
        with self._tx() as cx:
            self._load(cx, scope, run_id)
            rows = cx.execute(
                self._b.sql(
                    "SELECT seq, schema_version, type, step_id, payload, created_at FROM "
                    "rolit_run_events WHERE tenant_id = ? AND project_id = ? AND run_id = ? "
                    "AND seq > ? ORDER BY seq LIMIT ?"
                ),
                (scope.tenant_id, scope.project_id, run_id, cursor, limit),
            ).fetchall()
        return [
            RunEvent(int(r[1]), run_id, int(r[0]), r[5], r[2], r[3], json.loads(r[4])) for r in rows
        ]

    # ---- action journal
    def record_intent(
        self,
        scope: Scope,
        run_id: str,
        action_key: str,
        tool: str,
        payload_digest: str,
        lease: Lease | None = None,
    ) -> ActionIntent:
        now = self._now()
        with self._tx() as cx:
            self._require_fence(cx, scope, run_id, lease, now)
            existing = self._intent(cx, scope, run_id, action_key)
            if existing is not None:
                if existing.payload_digest != payload_digest:
                    raise errors.IntentConflict(
                        f"action {action_key} already recorded with a different payload"
                    )
                return existing
            cx.execute(
                self._b.sql(
                    "INSERT INTO rolit_actions VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)"
                ),
                (
                    scope.tenant_id,
                    scope.project_id,
                    run_id,
                    action_key,
                    tool,
                    payload_digest,
                    ActionState.INTENDED.value,
                    now,
                    now,
                ),
            )
        return ActionIntent(run_id, action_key, tool, payload_digest, ActionState.INTENDED)

    def update_intent(
        self,
        scope: Scope,
        run_id: str,
        action_key: str,
        state: ActionState,
        external_id: str | None = None,
        result: dict[str, Any] | None = None,
        lease: Lease | None = None,
    ) -> ActionIntent:
        now = self._now()
        with self._tx() as cx:
            self._require_fence(cx, scope, run_id, lease, now)
            existing = self._intent(cx, scope, run_id, action_key)
            if existing is None:
                raise errors.RunStoreError(f"no intent {action_key}")
            if existing.state is ActionState.CONFIRMED and state is not ActionState.CONFIRMED:
                return existing  # a confirmed effect never regresses
            cx.execute(
                self._b.sql(
                    "UPDATE rolit_actions SET state = ?, external_id = ?, result = ?, updated_at = ? "
                    "WHERE tenant_id = ? AND project_id = ? AND run_id = ? AND action_key = ?"
                ),
                (
                    state.value,
                    external_id or existing.external_id,
                    json.dumps(redact_value(result)) if result is not None else None,
                    now,
                    scope.tenant_id,
                    scope.project_id,
                    run_id,
                    action_key,
                ),
            )
            return self._intent(cx, scope, run_id, action_key)  # type: ignore[return-value]

    def intents(
        self, scope: Scope, run_id: str, states: Sequence[ActionState] | None = None
    ) -> list[ActionIntent]:
        with self._tx() as cx:
            self._load(cx, scope, run_id)
            rows = cx.execute(
                self._b.sql(
                    "SELECT action_key FROM rolit_actions WHERE tenant_id = ? AND project_id = ? "
                    "AND run_id = ? ORDER BY created_at, action_key"
                ),
                (scope.tenant_id, scope.project_id, run_id),
            ).fetchall()
            found = [self._intent(cx, scope, run_id, r[0]) for r in rows]
        return [i for i in found if i is not None and (states is None or i.state in states)]

    def _intent(self, cx: Any, scope: Scope, run_id: str, action_key: str) -> ActionIntent | None:
        row = cx.execute(
            self._b.sql(
                "SELECT tool, payload_digest, state, external_id, result FROM rolit_actions "
                "WHERE tenant_id = ? AND project_id = ? AND run_id = ? AND action_key = ?"
            ),
            (scope.tenant_id, scope.project_id, run_id, action_key),
        ).fetchone()
        if row is None:
            return None
        return ActionIntent(
            run_id,
            action_key,
            row[0],
            row[1],
            ActionState(row[2]),
            row[3],
            json.loads(row[4]) if row[4] else None,
        )

    def _require_fence(
        self, cx: Any, scope: Scope, run_id: str, lease: Lease | None, now: float
    ) -> None:
        """Journal writes honor the fence, but remain possible on a terminal run so that an
        effect already in flight can still be reconciled after a cancel."""
        rec = self._load(cx, scope, run_id)
        live = rec.lease_expires_at is not None and rec.lease_expires_at > now
        if lease is None and live:
            raise errors.LeaseLost(f"{run_id} is leased by {rec.lease_owner}")
        if lease is not None and (rec.lease_token != lease.token or not live):
            raise errors.LeaseLost(f"lease {lease.token} on {run_id} expired or was superseded")

    # ---- claims and fires
    def claim_key(self, scope: Scope, namespace: str, key: str) -> bool:
        """True for the first caller only. Used for webhook event IDs and replay windows."""
        with self._tx() as cx:
            try:
                cx.execute(
                    self._b.sql("INSERT INTO rolit_claims VALUES (?, ?, ?, ?, ?)"),
                    (scope.tenant_id, scope.project_id, namespace, key, self._now()),
                )
            except Exception as exc:
                if self._b.is_unique_violation(exc):
                    return False
                raise
        return True

    def claimed_at(self, scope: Scope, namespace: str, key: str) -> float | None:
        with self._tx() as cx:
            row = cx.execute(
                self._b.sql(
                    "SELECT created_at FROM rolit_claims WHERE tenant_id = ? AND project_id = ? "
                    "AND namespace = ? AND claim_key = ?"
                ),
                (scope.tenant_id, scope.project_id, namespace, key),
            ).fetchone()
        return None if row is None else float(row[0])

    def release_key(self, scope: Scope, namespace: str, key: str) -> None:
        with self._tx() as cx:
            cx.execute(
                self._b.sql(
                    "DELETE FROM rolit_claims WHERE tenant_id = ? AND project_id = ? "
                    "AND namespace = ? AND claim_key = ?"
                ),
                (scope.tenant_id, scope.project_id, namespace, key),
            )

    def upsert_fire(self, scope: Scope, fire: Fire) -> bool:
        """Insert a new fire (True) or update the state of an existing one (False)."""
        now = self._now()
        with self._tx() as cx:
            cur = cx.execute(
                self._b.sql(
                    "UPDATE rolit_fires SET state = ?, run_id = ?, error = ?, updated_at = ? "
                    "WHERE tenant_id = ? AND project_id = ? AND trigger_name = ? AND fire_key = ?"
                ),
                (
                    fire.state.value,
                    fire.run_id,
                    fire.error,
                    now,
                    scope.tenant_id,
                    scope.project_id,
                    fire.trigger,
                    fire.fire_key,
                ),
            )
            if cur.rowcount == 1:
                return False
            try:
                cx.execute(
                    self._b.sql("INSERT INTO rolit_fires VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"),
                    (
                        scope.tenant_id,
                        scope.project_id,
                        fire.trigger,
                        fire.fire_key,
                        fire.scheduled_at,
                        fire.state.value,
                        fire.run_id,
                        fire.error,
                        now,
                    ),
                )
            except Exception as exc:
                if self._b.is_unique_violation(exc):
                    return False  # another scheduler process created it first
                raise
        return True

    def fires(
        self, scope: Scope, trigger: str, states: Sequence[FireState] | None = None
    ) -> list[Fire]:
        with self._tx() as cx:
            rows = cx.execute(
                self._b.sql(
                    "SELECT fire_key, scheduled_at, state, run_id, error FROM rolit_fires "
                    "WHERE tenant_id = ? AND project_id = ? AND trigger_name = ? "
                    "ORDER BY scheduled_at, fire_key"
                ),
                (scope.tenant_id, scope.project_id, trigger),
            ).fetchall()
        out = [Fire(trigger, r[0], float(r[1]), FireState(r[2]), r[3], r[4]) for r in rows]
        return [f for f in out if states is None or f.state in states]
