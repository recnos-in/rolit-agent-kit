"""Document back office. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule, day, num

APPROVAL_LIMIT = 25000
MAX_AGE_DAYS = 90


def _future_dated(f, today):
    if day(f, "invoice_date") > today:
        return "invoice_date_in_future"


def _total_mismatch(f, today):
    if abs(num(f, "total") - num(f, "po_total")) > 0.01:
        return f"total_mismatch:invoice={f['total']},po={f['po_total']}"


def _above_limit(f, today):
    if num(f, "total") > APPROVAL_LIMIT:
        return f"escalation:above_approval_limit:{APPROVAL_LIMIT}"


def _stale(f, today):
    if (today - day(f, "invoice_date")).days > MAX_AGE_DAYS:
        return f"stale_invoice:older_than_{MAX_AGE_DAYS}_days"


SPEC = IntakeSpec(
    workflow="document-back-office",
    policy_version="backoffice-v1",
    fields=(
        FieldSpec("doc_id"), FieldSpec("vendor"), FieldSpec("invoice_number"),
        FieldSpec("invoice_date"), FieldSpec("total"), FieldSpec("po_number"),
        FieldSpec("po_total"),
    ),
    rules=(
        Rule("future_dated", "review", _future_dated),
        Rule("total_mismatch", "review", _total_mismatch),
        Rule("above_limit", "review", _above_limit),
        Rule("stale", "reject", _stale),
    ),
    accept_route="post_draft_to_ledger",
    reject_route="return_to_vendor",
    approve_min_score=1.0,
    calibrated_from="not-applicable-no-model-judgment",
    judge_question="unused",
    judge_required=False,  # amounts and dates are matched deterministically
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
