"""Sales qualification and callbacks. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import BadValue, FieldSpec, IntakeSpec, Rule, num

MIN_BUDGET = 5000
STRATEGIC_BUDGET = 250000


def _no_consent(f, today):
    if f["consent_to_contact"].strip().lower() not in {"yes", "true"}:
        return "no_consent"


def _small_budget(f, today):
    if num(f, "budget_usd") < MIN_BUDGET:
        return f"below_minimum_budget:{MIN_BUDGET}"


def _after_hours(f, today):
    try:
        hour = int(f["callback_time"].split(":")[0])
    except ValueError:
        raise BadValue("callback_time") from None
    if not 9 <= hour < 17:
        return f"callback_outside_business_hours:{f['callback_time']}"


def _strategic(f, today):
    if num(f, "budget_usd") >= STRATEGIC_BUDGET:
        return "escalation:strategic_account"


SPEC = IntakeSpec(
    workflow="sales-qualification",
    policy_version="qualify-v1",
    fields=(
        FieldSpec("lead_id"), FieldSpec("company"), FieldSpec("budget_usd"),
        FieldSpec("timeline_days"), FieldSpec("consent_to_contact"), FieldSpec("callback_time"),
    ),
    rules=(
        Rule("after_hours", "review", _after_hours),
        Rule("strategic", "review", _strategic),
        Rule("no_consent", "reject", _no_consent),
        Rule("small_budget", "reject", _small_budget),
    ),
    accept_route="qualify_and_propose_callback",
    reject_route="disqualify",
    approve_min_score=0.8,
    calibrated_from="UNCALIBRATED-template-default",
    judge_question="Does the lead's stated need match what we sell?",
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
