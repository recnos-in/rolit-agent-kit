"""`rolit-kit doctor`: read-only checks. It never calls a paid route."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from typing import Any

from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK
from rolit.cli.project import load_spec, read_config
from rolit.client.errors import AuthenticationError, RolitAPIError

CHAT_ONLY = {"chat"}


@dataclass(frozen=True, slots=True)
class KeyInfo:
    """What is known about the key. The public API does not report this yet (backend task 1.10),
    so it comes from the caller (`--capabilities`, `--allowed-models`) until discovery exists."""

    capabilities: frozenset[str]
    allowed_models: bool = False


@dataclass(slots=True)
class Finding:
    level: str  # ok | warn | error | info
    check: str
    message: str


@dataclass(slots=True)
class Report:
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: str, check: str, message: str) -> None:
        self.findings.append(Finding(level, check, message))

    @property
    def ok(self) -> bool:
        return not any(f.level == "error" for f in self.findings)


def key_findings(key: KeyInfo, used: set[str], report: Report) -> None:
    """Compare what the key holds with what the agent declares it will call."""
    if key.allowed_models:
        blocked = sorted((key.capabilities - CHAT_ONLY) & (used | key.capabilities))
        if blocked:
            report.add(
                "error",
                "key.allowed_models",
                f"the key restricts models (allowed_models) and also holds {blocked}: "
                "such a key is rejected for non-chat capabilities, so these calls will "
                "fail with scope_not_allowed. Use a separate key without allowed_models.",
            )
    missing = sorted(used - key.capabilities)
    if missing:
        report.add("error", "key.capabilities", f"the agent needs {missing} but the key lacks them")
    unused = sorted(key.capabilities - used)
    if unused:
        report.add(
            "warn",
            "key.least_capability",
            f"the key holds {unused} which the agent never calls: remove them",
        )


class DoctorCommand:
    name, help = "doctor", "Read-only checks of configuration, key and catalog"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("--capabilities", help="comma list the key holds (until discovery exists)")
        p.add_argument("--allowed-models", action="store_true", help="the key sets allowed_models")
        p.add_argument(
            "--uses", help="comma list of capabilities the agent calls (default: inferred)"
        )

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        report = Report()
        try:
            cfg = read_config(ctx.cwd)
            report.add("ok", "config", f"{cfg.name} ({cfg.template or 'custom'})")
            spec = load_spec(ctx.cwd)
            report.add("ok", "project", f"{len(spec.suite.cases)} eval cases load")
        except Exception as exc:  # noqa: BLE001 - doctor reports, it does not crash
            report.add("error", "config", str(exc))
            spec = None
        self._connectivity(ctx, report)
        used = self._used(args, spec)
        if args.capabilities is not None:
            held = frozenset(x.strip() for x in args.capabilities.split(",") if x.strip())
            key_findings(KeyInfo(held, args.allowed_models), used, report)
        else:
            report.add(
                "info",
                "key.capabilities",
                "key capabilities are not discoverable yet: pass --capabilities to compare",
            )
        ctx.out.result(
            {"ok": report.ok, "findings": [asdict(f) for f in report.findings]},
            "\n".join(f"[{f.level:5}] {f.check}: {f.message}" for f in report.findings),
        )
        return EXIT_OK if report.ok else EXIT_FAILED

    @staticmethod
    def _used(args: argparse.Namespace, spec: Any) -> set[str]:
        if args.uses:
            return {x.strip() for x in args.uses.split(",") if x.strip()}
        return {"chat"} if spec is not None and spec.agent is not None else set()

    @staticmethod
    def _connectivity(ctx: AppContext, report: Report) -> None:
        if not ctx.env.get("ROLIT_API_KEY") and ctx.client_factory is None:
            report.add("warn", "credentials", "ROLIT_API_KEY is not set: skipping network checks")
            return
        try:
            models = ctx.client().models.list()  # a read-only call
        except AuthenticationError as exc:
            report.add("error", "credentials", f"the key was rejected ({exc.code})")
        except RolitAPIError as exc:
            report.add("error", "ingress", f"{exc.code or 'error'} ({exc.status})")
        except Exception as exc:  # noqa: BLE001
            report.add("error", "ingress", f"cannot reach the API: {type(exc).__name__}")
        else:
            report.add("ok", "ingress", "API reachable")
            report.add("ok", "catalog", f"{len(models.data)} models eligible for this key")
