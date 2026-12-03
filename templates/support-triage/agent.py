"""Support triage. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule

CATEGORIES = {"billing", "bug", "access", "how_to"}


def _enterprise_sev1(f, today):
    if f["customer_tier"].lower() == "enterprise" and f["severity"].lower() == "sev1":
        return "escalation:enterprise_sev1"


def _unknown_category(f, today):
    if f["category"].lower() not in CATEGORIES:
        return f"unknown_category:{f['category']}"


def _duplicate(f, today):
    if f.get("duplicate_of"):
        return f"duplicate_of:{f['duplicate_of']}"


SPEC = IntakeSpec(
    workflow="support-triage",
    policy_version="triage-v1",
    fields=(
        FieldSpec("ticket_id"), FieldSpec("customer_tier"), FieldSpec("category"),
        FieldSpec("severity"), FieldSpec("subject"), FieldSpec("duplicate_of", required=False),
    ),
    rules=(
        Rule("enterprise_sev1", "review", _enterprise_sev1),
        Rule("unknown_category", "review", _unknown_category),
        Rule("duplicate", "reject", _duplicate),
    ),
    accept_route="route_to_queue",
    reject_route="close_as_duplicate",
    approve_min_score=0.8,
    # Replace with a threshold calibrated against YOUR labeled tickets before relying on it.
    calibrated_from="UNCALIBRATED-template-default",
    judge_question="Does the ticket's stated category match what the customer is asking for?",
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
