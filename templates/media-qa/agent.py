"""Media QA and regression. Edit the policy, thresholds and fixtures; keep `build()`."""

from datetime import date
from pathlib import Path

from rolit.cli.intake_project import intake_project

from rolit.agents.workflows.intake import FieldSpec, IntakeSpec, Rule, num

MIN_WIDTH, MIN_HEIGHT = 1920, 1080
LOUDNESS_RANGE = (-16.0, -12.0)  # LUFS
MAX_DURATION_DRIFT = 0.05


def _resolution(f, today):
    if num(f, "width") < MIN_WIDTH or num(f, "height") < MIN_HEIGHT:
        return f"below_min_resolution:{f['width']}x{f['height']}"


def _loudness(f, today):
    lufs = num(f, "loudness_lufs")
    if not LOUDNESS_RANGE[0] <= lufs <= LOUDNESS_RANGE[1]:
        return f"loudness_out_of_range:{lufs}"


def _duration_regression(f, today):
    base = num(f, "baseline_duration_s")
    if base <= 0 or abs(num(f, "duration_s") - base) / base > MAX_DURATION_DRIFT:
        return f"duration_regression:{f['duration_s']}vs{f['baseline_duration_s']}"


SPEC = IntakeSpec(
    workflow="media-qa",
    policy_version="media-qa-v1",
    fields=(
        FieldSpec("asset_id"), FieldSpec("width"), FieldSpec("height"),
        FieldSpec("duration_s"), FieldSpec("baseline_duration_s"), FieldSpec("loudness_lufs"),
    ),
    rules=(
        Rule("duration_regression", "review", _duration_regression),
        Rule("resolution", "reject", _resolution),
        Rule("loudness", "reject", _loudness),
    ),
    accept_route="pass_qa",
    reject_route="fail_qa",
    approve_min_score=0.8,
    calibrated_from="UNCALIBRATED-template-default",
    judge_question="Is the asset free of visible or audible artifacts?",
)

HERE = Path(__file__).parent
TODAY = date(2026, 6, 1)  # fixed so fixture runs are deterministic


def build():
    return intake_project(SPEC, HERE, TODAY)
