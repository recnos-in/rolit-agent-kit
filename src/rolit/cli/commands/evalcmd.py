"""`rolit-kit eval`: run a project's cases in fixture or live mode."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from rolit.cli.context import AppContext
from rolit.cli.errors import ConfigError, UsageError
from rolit.cli.project import fixture_eval_passed, load_spec, record_eval
from rolit.evals import EvalHarness, exit_code, find_regressions
from rolit.evals.report import EvalReport


class EvalCommand:
    name, help = "eval", "Run eval cases"

    def configure(self, p: argparse.ArgumentParser) -> None:
        mode = p.add_mutually_exclusive_group()
        mode.add_argument(
            "--fixture", action="store_true", help="no network, no paid calls (default)"
        )
        mode.add_argument("--live", action="store_true", help="real calls; needs --budget")
        p.add_argument("--budget", type=float, help="stop a live run at this cost")
        p.add_argument("--baseline", help="JSON {case_id: score}; regressions exit nonzero")
        p.add_argument("--margin", type=float, default=0.05)
        p.add_argument("--update-baseline", action="store_true")
        p.add_argument("--report-json")
        p.add_argument("--junit")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        spec = load_spec(ctx.cwd)
        live = bool(args.live)
        if live:
            if args.budget is None:
                raise UsageError("--live needs --budget so spend is bounded")
            ok, reason = fixture_eval_passed(ctx.cwd)
            if not ok:
                raise ConfigError(f"live eval refused: {reason}")
            target = spec.live_target
            if target is None:
                raise ConfigError("this project defines no live target")
            harness = EvalHarness(target, "live", ctx.client(), args.budget)
            names = sorted({g.name for c in spec.suite.cases for g in c.graders if g.remote})
            ctx.out.info(
                f"live eval; budget {args.budget}; remote graders: {', '.join(names) or 'none'}"
            )
        else:
            harness = EvalHarness(spec.fixture_target, "fixture")
        report = harness.run(spec.suite)
        if not live:
            record_eval(ctx.cwd, passed=not report.failed)
        base_path = self._path(ctx, args.baseline)
        baseline = self._baseline(base_path)
        self._write(report, self._path(ctx, args.report_json), self._path(ctx, args.junit))
        if args.update_baseline and base_path:
            base_path.write_text(
                json.dumps({r.case_id: r.score for r in report.results}, indent=2, sort_keys=True)
            )
        regs = find_regressions(report, baseline, args.margin)
        ctx.out.result(
            {**report.to_dict(), "regressions": [asdict(r) for r in regs]},
            self._summary(report, regs),
        )
        return exit_code(report, baseline, args.margin)

    @staticmethod
    def _path(ctx: AppContext, value: str | None) -> Path | None:
        return (
            None if not value else (Path(value) if Path(value).is_absolute() else ctx.cwd / value)
        )

    @staticmethod
    def _baseline(path: Path | None) -> dict[str, float]:
        return json.loads(path.read_text()) if path and path.is_file() else {}

    @staticmethod
    def _write(report: EvalReport, json_path: Path | None, junit_path: Path | None) -> None:
        if json_path:
            json_path.write_text(report.to_json())
        if junit_path:
            junit_path.write_text(report.to_junit())

    @staticmethod
    def _summary(report: EvalReport, regs: list) -> str:  # type: ignore[type-arg]
        lines = [
            (
                f"{report.suite} ({report.mode}): {len(report.results) - len(report.failed)}"
                f"/{len(report.results)} passed, spent {report.spent}"
            )
        ]
        lines += [
            f"  FAIL {r.case_id}: "
            + (r.error or "; ".join(g.detail for g in r.grades if not g.passed))
            for r in report.failed
        ]
        lines += [f"  REGRESSION {r.case_id}: {r.baseline:.2f} -> {r.score:.2f}" for r in regs]
        if report.not_run:
            lines.append("  not run (budget): " + ", ".join(report.not_run))
        return "\n".join(lines)
