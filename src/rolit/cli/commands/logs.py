"""`rolit-kit logs`: committed events from the configured `RunStore`."""

from __future__ import annotations

import argparse
from typing import Any

from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_OK, ConfigError
from rolit.cli.project import ProjectConfig, read_config
from rolit.memory.types import Scope


def open_run_store(cfg: ProjectConfig, ctx: AppContext) -> Any:
    from rolit.durable import PostgresRunStore, SqliteRunStore

    if cfg.store_kind == "sqlite":
        path = ctx.cwd / cfg.store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        return SqliteRunStore(path)
    if cfg.store_kind == "postgres":
        dsn = ctx.env.get(cfg.store_dsn_env)
        if not dsn:
            raise ConfigError(f"environment variable {cfg.store_dsn_env} is not set")
        return PostgresRunStore(dsn)
    raise ConfigError(f"unknown store kind {cfg.store_kind!r}")


class LogsCommand:
    name, help = "logs", "Show committed events for a run"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("run_id")
        p.add_argument("--after", type=int, default=0, help="cursor: only events after this seq")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        cfg = read_config(ctx.cwd)
        store = open_run_store(cfg, ctx)
        events = store.events_after(Scope(cfg.tenant), args.run_id, args.after)
        data = [
            {
                "seq": e.seq,
                "type": e.type,
                "step": e.step_id,
                "at": e.created_at,
                "payload": e.payload,
            }
            for e in events
        ]
        ctx.out.result(
            {"run_id": args.run_id, "events": data},
            "\n".join(f"{e['seq']:>4} {e['at']} {e['type']:<9} {e['payload']}" for e in data)
            or "no events",
        )
        return EXIT_OK
