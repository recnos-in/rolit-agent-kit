"""`rolit-kit run`: emit structured events (fixture) or run for real (live, gated)."""

from __future__ import annotations

import argparse

from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK, ConfigError
from rolit.cli.project import fixture_eval_passed, load_spec
from rolit.evals.harness import EvalContext


class RunCommand:
    name, help = "run", "Run the project's cases and emit events"

    def configure(self, p: argparse.ArgumentParser) -> None:
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--fixture", action="store_true", help="no paid calls (default)")
        mode.add_argument(
            "--live", action="store_true", help="real calls with explicit credentials"
        )
        p.add_argument("--case", help="run only this case id")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        if args.live:  # gate first: do not even load project code for a refused live run
            ok, reason = fixture_eval_passed(ctx.cwd)
            if not ok:
                raise ConfigError(f"run --live refused: {reason}")
        spec = load_spec(ctx.cwd)
        cases = [c for c in spec.suite.cases if not args.case or c.id == args.case]
        if not cases:
            raise ConfigError(f"no case {args.case!r}")
        if args.live:
            return self._live(spec, cases, ctx)
        for case in cases:
            res = spec.fixture_target(case, EvalContext("fixture"))
            ctx.out.event(
                {
                    "event": "case",
                    "mode": "fixture",
                    "case_id": case.id,
                    "output": res.output,
                    "evidence": list(res.evidence_refs),
                }
            )
        return EXIT_OK

    def _live(self, spec, cases, ctx: AppContext) -> int:  # type: ignore[no-untyped-def]
        if spec.live_target is None:
            raise ConfigError("this project defines no live target")
        if not ctx.env.get("ROLIT_API_KEY"):
            raise ConfigError("run --live needs an explicit ROLIT_API_KEY")
        notes = self._write_policy(spec.agent)
        client = ctx.client()
        failed = 0
        for case in cases:
            try:
                res = spec.live_target(case, EvalContext("live", client, draft_only=bool(notes)))
                ctx.out.event(
                    {
                        "event": "case",
                        "mode": "live",
                        "case_id": case.id,
                        "status": "ok",
                        "output": res.output,
                        "usage": res.usage,
                        "cost": res.cost,
                        "cost_state": res.cost_state,
                        "evidence": list(res.evidence_refs),
                        "write_policy": notes,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - report the failure as an event
                failed += 1
                ctx.out.event(
                    {
                        "event": "case",
                        "mode": "live",
                        "case_id": case.id,
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        return EXIT_FAILED if failed else EXIT_OK

    @staticmethod
    def _write_policy(agent) -> list[str]:  # type: ignore[no-untyped-def]
        """External writes are enabled only for connectors that can be reconciled safely."""
        if agent is None:
            return []
        from rolit.agents.tools import SideEffect

        notes = []
        for tool in agent.tools:
            if tool.side_effect not in (SideEffect.WRITE, SideEffect.EXTERNAL):
                continue
            c = tool.connector
            if c is None or not (c.supports_idempotency or c.supports_lookup):
                notes.append(
                    f"{tool.id}: writes kept in draft: the connector supports neither "
                    "idempotency nor lookup, so an ambiguous write could not be reconciled"
                )
        return notes
