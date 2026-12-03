"""Explicit, versioned schema migrations. Portable DDL shared by SQLite and PostgreSQL."""

from __future__ import annotations

MIGRATIONS: list[tuple[int, list[str]]] = [
    (
        1,
        [
            """CREATE TABLE rolit_sessions (
            tenant_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            revision BIGINT NOT NULL,
            last_seq BIGINT NOT NULL,
            facts TEXT NOT NULL,
            summary TEXT,
            created_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, session_id))""",
            """CREATE TABLE rolit_events (
            tenant_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            seq BIGINT NOT NULL,
            type TEXT NOT NULL,
            payload TEXT NOT NULL,
            op_id TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, session_id, seq))""",
            """CREATE TABLE rolit_operations (
            tenant_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            op_id TEXT NOT NULL,
            revision BIGINT NOT NULL,
            last_seq BIGINT NOT NULL,
            PRIMARY KEY (tenant_id, project_id, session_id, op_id))""",
        ],
    ),
]
LATEST = MIGRATIONS[-1][0]
VERSION_TABLE = (
    "CREATE TABLE IF NOT EXISTS rolit_schema_version (component TEXT PRIMARY KEY, "
    "version INTEGER NOT NULL)"
)
