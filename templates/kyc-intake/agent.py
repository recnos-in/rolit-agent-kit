"""KYC intake. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule, day

DOCUMENT_TYPES = {"passport", "national_id", "driving_licence"}
MIN_AGE = 18


def _name_mismatch(f, today):
    if f["full_name"].casefold().split() != f["name_on_document"].casefold().split():
        return "name_mismatch"


def _unsupported_document(f, today):
    if f["document_type"].lower() not in DOCUMENT_TYPES:
        return f"unsupported_document_type:{f['document_type']}"


def _risk_flag(f, today):
    if f.get("risk_flag"):
        return f"escalation:risk_flag:{f['risk_flag']}"


def _expired(f, today):
    if day(f, "document_expiry") < today:
        return "document_expired"


def _under_age(f, today):
    born = day(f, "date_of_birth")
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if age < MIN_AGE:
        return f"under_minimum_age:{MIN_AGE}"


SPEC = IntakeSpec(
    workflow="kyc-intake",
    policy_version="kyc-v1",
    fields=(
        FieldSpec("applicant_id"), FieldSpec("full_name"), FieldSpec("name_on_document"),
        FieldSpec("date_of_birth"), FieldSpec("document_type"), FieldSpec("document_expiry"),
        FieldSpec("risk_flag", required=False),
    ),
    rules=(
        Rule("name_mismatch", "review", _name_mismatch),
        Rule("unsupported_document", "review", _unsupported_document),
        Rule("risk_flag", "review", _risk_flag),
        Rule("expired", "reject", _expired),
        Rule("under_age", "reject", _under_age),
    ),
    accept_route="forward_to_verification",
    reject_route="return_to_applicant",
    approve_min_score=1.0,
    calibrated_from="not-applicable-no-model-judgment",
    judge_question="unused",
    judge_required=False,  # identity is never scored by a model
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
