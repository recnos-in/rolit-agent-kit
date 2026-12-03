"""Run store migrations (component `run_store`), portable across SQLite and PostgreSQL."""

MIGRATIONS: list[tuple[int, list[str]]] = [
    (
        1,
        [
            """CREATE TABLE rolit_runs (
            tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, run_id TEXT NOT NULL,
            revision BIGINT NOT NULL, status TEXT NOT NULL, config_version TEXT NOT NULL,
            checkpoint TEXT NOT NULL, last_seq BIGINT NOT NULL,
            lease_owner TEXT, lease_token BIGINT NOT NULL, lease_expires DOUBLE PRECISION,
            created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, run_id))""",
            """CREATE TABLE rolit_run_events (
            tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, run_id TEXT NOT NULL,
            seq BIGINT NOT NULL, schema_version INTEGER NOT NULL, type TEXT NOT NULL,
            step_id TEXT, payload TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY (tenant_id, project_id, run_id, seq))""",
            """CREATE TABLE rolit_actions (
            tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, run_id TEXT NOT NULL,
            action_key TEXT NOT NULL, tool TEXT NOT NULL, payload_digest TEXT NOT NULL,
            state TEXT NOT NULL, external_id TEXT, result TEXT,
            created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, run_id, action_key))""",
        ],
    ),
    (
        2,
        [
            # Generic first-writer-wins claims: webhook event IDs, judgment replay windows.
            """CREATE TABLE rolit_claims (
            tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, namespace TEXT NOT NULL,
            claim_key TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, namespace, claim_key))""",
            """CREATE TABLE rolit_fires (
            tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, trigger_name TEXT NOT NULL,
            fire_key TEXT NOT NULL, scheduled_at DOUBLE PRECISION NOT NULL, state TEXT NOT NULL,
            run_id TEXT, error TEXT, updated_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (tenant_id, project_id, trigger_name, fire_key))""",
        ],
    ),
]
LATEST = MIGRATIONS[-1][0]
COMPONENT = "run_store"
