"""`rolit-kit doctor`: read-only checks. It never calls a paid route."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK
from rolit.cli.project import load_spec, read_config
from rolit.client.errors import AuthenticationError, RolitAPIError
from rolit.client.keys import ApiKeyInfo, KeyAdmin
from rolit.resources.models import Limits

CHAT_ONLY = {"chat"}


@dataclass(frozen=True, slots=True)
class KeyInfo:
    """What is known about the key. Capabilities come from `GET /llm/limits`, or from
    `--capabilities` when given. `allowed_models` is not published, so it is always a flag."""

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


EXPIRY_WARN = timedelta(days=7)
LONG_LIVED = timedelta(days=90)


def hygiene_findings(key: ApiKeyInfo, report: Report, now: datetime | None = None) -> None:
    """Short expiry for agent deployments; flag a key that never expires or expires soon."""
    now = now or datetime.now(UTC)
    label = key.name or key.key_prefix or key.id
    if key.expires_at is None:
        report.add(
            "warn",
            "key.expiry",
            f"{label} never expires: give agent deployment keys a short expiry and rotate "
            "by create-then-revoke",
        )
    elif key.expires_at - now < EXPIRY_WARN:
        report.add("warn", "key.expiry", f"{label} expires {key.expires_at:%Y-%m-%d}: rotate now")
    elif key.created_at is not None and key.expires_at - key.created_at > LONG_LIVED:
        report.add("info", "key.expiry", f"{label} lives over 90 days: prefer shorter expiry")


def rotation_findings(
    keys: list[ApiKeyInfo],
    old_ref: str | None,
    new: str | ApiKeyInfo | None,
    report: Report,
    now: datetime | None = None,
) -> None:
    """Create-then-revoke: revoke the predecessor only once the successor carries traffic."""
    now = now or datetime.now(UTC)
    old = next((k for k in keys if old_ref and k.matches(old_ref)), None)
    succ = (
        new
        if isinstance(new, ApiKeyInfo)
        else next((k for k in keys if new and k.matches(new)), None)
    )
    if old_ref is None or old is None:
        report.add("error", "key.rotation", f"predecessor {old_ref or '?'} not found")
        return
    if succ is None:
        report.add("error", "key.rotation", "successor not found: pass --rotate-to")
        return
    if succ.id == old.id:
        report.add("error", "key.rotation", "successor and predecessor are the same key")
        return
    if old.revoked_at is not None:
        report.add("info", "key.rotation", f"{old.name or old.id} is already revoked")
        return
    if not succ.active(now):
        report.add("error", "key.rotation", f"successor {succ.name or succ.id} is not active")
        return
    lost = sorted(old.capabilities - succ.capabilities)
    if lost:
        report.add("warn", "key.rotation", f"successor lacks {lost}, which the predecessor holds")
    if succ.last_used_at is None:
        report.add(
            "error",
            "key.rotation",
            "no traffic on the successor yet (last_used_at is empty): keep the predecessor",
        )
    elif old.last_used_at is not None and old.last_used_at > succ.last_used_at:
        report.add(
            "warn",
            "key.rotation",
            f"the predecessor was used after the successor ({old.last_used_at:%Y-%m-%d %H:%M} "
            "UTC): some callers have not moved; keep the overlap",
        )
    else:
        report.add(
            "ok",
            "key.rotation",
            f"successor in use since {succ.last_used_at:%Y-%m-%d %H:%M} UTC: "
            f"safe to revoke {old.name or old.id}",
        )


class DoctorCommand:
    name, help = "doctor", "Read-only checks of configuration, key and catalog"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("--capabilities", help="comma list the key holds (overrides discovery)")
        p.add_argument("--allowed-models", action="store_true", help="the key sets allowed_models")
        p.add_argument(
            "--rotate-from", metavar="KEY", help="predecessor key ID or prefix being retired"
        )
        p.add_argument(
            "--rotate-to", metavar="KEY", help="successor key ID or prefix (default: this key)"
        )
        p.add_argument("--workspace", help="workspace ID, for organization keys")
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
        discovered = self._connectivity(ctx, report)
        used = self._used(args, spec)
        keys = self._keys(ctx, args, report)
        secret = ctx.env.get("ROLIT_API_KEY") or ""
        current = next((k for k in keys or [] if secret and k.is_key(secret)), None)
        if current is not None:
            hygiene_findings(current, report)
        if args.rotate_from or args.rotate_to:
            if keys is None:
                report.add(
                    "error",
                    "key.rotation",
                    "rotation needs key metadata: set ROLIT_SESSION_TOKEN (key listing is "
                    "session-authenticated, not available to rk- keys)",
                )
            else:
                rotation_findings(keys, args.rotate_from, args.rotate_to or current, report)
        allowed_models = args.allowed_models or bool(current and current.allowed_models)
        held: frozenset[str] | None = None
        if args.capabilities is not None:
            held = frozenset(x.strip() for x in args.capabilities.split(",") if x.strip())
        elif discovered is not None:
            held = discovered.held
            ineligible = sorted((discovered.held - discovered.eligible) & used)
            if ineligible:
                report.add(
                    "error",
                    "key.eligibility",
                    f"the key holds {ineligible} but the plan or account cannot use them",
                )
        if held is not None:
            key_findings(KeyInfo(held, allowed_models), used, report)
        else:
            report.add(
                "info",
                "key.capabilities",
                "key capabilities unknown without network: pass --capabilities to compare",
            )
        ctx.out.result(
            {"ok": report.ok, "findings": [asdict(f) for f in report.findings]},
            "\n".join(f"[{f.level:5}] {f.check}: {f.message}" for f in report.findings),
        )
        return EXIT_OK if report.ok else EXIT_FAILED

    @staticmethod
    def _keys(ctx: AppContext, args: argparse.Namespace, report: Report) -> list[ApiKeyInfo] | None:
        """Key metadata, read with a session token when one is configured. Read-only."""
        token = ctx.env.get("ROLIT_SESSION_TOKEN")
        if not token:
            report.add(
                "info",
                "key.metadata",
                "ROLIT_SESSION_TOKEN is not set: skipping expiry and rotation checks",
            )
            return None
        admin = KeyAdmin(token, base_url=ctx.env.get("ROLIT_BASE_URL"))
        try:
            keys = admin.list(workspace_id=args.workspace)
        except RolitAPIError as exc:
            report.add("error", "key.metadata", f"cannot list keys ({exc.code or exc.status})")
            return None
        except Exception as exc:  # noqa: BLE001
            report.add("error", "key.metadata", f"cannot list keys: {type(exc).__name__}")
            return None
        finally:
            admin.close()
        report.add("ok", "key.metadata", f"{len(keys)} keys listed")
        return keys

    @staticmethod
    def _used(args: argparse.Namespace, spec: Any) -> set[str]:
        if args.uses:
            return {x.strip() for x in args.uses.split(",") if x.strip()}
        return {"chat"} if spec is not None and spec.agent is not None else set()

    @staticmethod
    def _connectivity(ctx: AppContext, report: Report) -> Limits | None:
        """Read-only and free: model discovery, then limits discovery. Returns the limits."""
        if not ctx.env.get("ROLIT_API_KEY") and ctx.client_factory is None:
            report.add("warn", "credentials", "ROLIT_API_KEY is not set: skipping network checks")
            return None
        client = ctx.client()
        try:
            models = client.models.list()
        except AuthenticationError as exc:
            report.add("error", "credentials", f"the key was rejected ({exc.code})")
            return None
        except RolitAPIError as exc:
            report.add("error", "ingress", f"{exc.code or 'error'} ({exc.status})")
            return None
        except Exception as exc:  # noqa: BLE001
            report.add("error", "ingress", f"cannot reach the API: {type(exc).__name__}")
            return None
        report.add("ok", "ingress", "API reachable")
        report.add("ok", "catalog", f"{len(models.data)} models eligible for this key")
        try:
            limits: Limits = client.limits.get()
        except Exception as exc:  # noqa: BLE001 - an older backend lacks /llm/limits
            code = getattr(exc, "code", None) or type(exc).__name__
            report.add("warn", "limits", f"limits discovery unavailable ({code})")
            return None
        report.add(
            "ok",
            "limits",
            f"plan {limits.plan or '?'}, key holds {sorted(limits.held) or 'nothing'}",
        )
        return limits
