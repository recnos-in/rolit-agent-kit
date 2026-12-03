"""Claims intake. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule, day, num

AUTO_LIMIT = 10000


def _future_loss(f, today):
    if day(f, "loss_date") > today:
        return "loss_date_in_future"


def _above_limit(f, today):
    if num(f, "claim_amount") > AUTO_LIMIT:
        return f"escalation:above_auto_limit:{AUTO_LIMIT}"


def _before_policy(f, today):
    if day(f, "loss_date") < day(f, "policy_start"):
        return "loss_before_policy_start"


SPEC = IntakeSpec(
    workflow="claims-intake",
    policy_version="claims-v1",
    fields=(
        FieldSpec("claim_id"), FieldSpec("policy_number"), FieldSpec("policy_start"),
        FieldSpec("loss_date"), FieldSpec("claim_amount"), FieldSpec("description"),
    ),
    rules=(
        Rule("future_loss", "review", _future_loss),
        Rule("above_limit", "review", _above_limit),
        Rule("before_policy", "reject", _before_policy),
    ),
    accept_route="fast_track_draft",
    reject_route="decline_draft",
    approve_min_score=0.85,
    calibrated_from="UNCALIBRATED-template-default",
    judge_question="Is the described loss consistent with a covered peril?",
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
