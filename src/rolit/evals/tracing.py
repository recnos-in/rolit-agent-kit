"""OpenTelemetry export (optional extra). Case IDs go on spans, never on metric labels."""

from __future__ import annotations

from typing import Any

from rolit.evals.report import EvalReport


def export_spans(report: EvalReport, tracer: Any) -> None:
    """One span per case. High-cardinality values (case ID, run IDs) are attributes."""
    with tracer.start_as_current_span("rolit.eval.suite") as root:
        root.set_attribute("rolit.eval.suite", report.suite)
        root.set_attribute("rolit.eval.mode", report.mode)
        for r in report.results:
            with tracer.start_as_current_span("rolit.eval.case") as span:
                span.set_attribute("rolit.case_id", r.case_id)
                span.set_attribute("rolit.eval.score", r.score)
                span.set_attribute("rolit.eval.passed", r.passed)
                span.set_attribute("rolit.cost_state", r.cost_state)
                for g in r.grades:
                    if g.judgment_run_id:
                        span.set_attribute("rolit.judgment_run_id", g.judgment_run_id)


def record_metrics(report: EvalReport, meter: Any) -> None:
    """Metric labels are low-cardinality only: suite, mode, outcome. Never case IDs."""
    counter = meter.create_counter("rolit.eval.cases")
    for r in report.results:
        counter.add(
            1,
            {
                "suite": report.suite,
                "mode": report.mode,
                "outcome": "passed" if r.passed else "failed",
            },
        )
