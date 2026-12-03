"""Content production. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule, num

BANNED = ("guaranteed", "risk-free", "miracle")
REGULATED_CHANNELS = {"press", "legal"}


def _banned(f, today):
    hits = [w for w in BANNED if w in f["draft"].lower()]
    if hits:
        return "banned_term:" + ",".join(hits)


def _over_length(f, today):
    if num(f, "word_count") > num(f, "word_limit"):
        return f"over_length:{f['word_count']}>{f['word_limit']}"


def _regulated(f, today):
    if f["channel"].lower() in REGULATED_CHANNELS:
        return f"escalation:regulated_channel:{f['channel']}"


SPEC = IntakeSpec(
    workflow="content-production",
    policy_version="content-v1",
    fields=(
        FieldSpec("brief_id"), FieldSpec("channel"), FieldSpec("word_count"),
        FieldSpec("word_limit"), FieldSpec("draft"),
    ),
    rules=(
        Rule("over_length", "review", _over_length),
        Rule("regulated", "review", _regulated),
        Rule("banned", "reject", _banned),
    ),
    accept_route="ready_for_editor",
    reject_route="block_draft",
    approve_min_score=0.8,
    calibrated_from="UNCALIBRATED-template-default",
    judge_question="Does the draft match the brief's audience and tone?",
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
