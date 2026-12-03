import json
import xml.etree.ElementTree as ET

import pytest

from rolit.evals import (
    GOLDEN_CATEGORIES,
    Code,
    EvalCase,
    EvalHarness,
    EvalSuite,
    Exact,
    Regex,
    Rubric,
    TargetResult,
    exit_code,
    find_regressions,
    golden_gaps,
    load_suite,
)
from rolit.evals.packs.warranty import warranty_suite, warranty_target
from rolit.evals.tracing import export_spans, record_metrics


class NoNetwork:
    """Any attribute access fails: proves fixture mode never reaches a client."""

    def __getattr__(self, name):
        raise AssertionError(f"network client touched: {name}")


def test_warranty_pack_passes_in_fixture_mode_with_every_golden_category():
    suite = warranty_suite()
    assert golden_gaps(suite) == [] and set(GOLDEN_CATEGORIES) <= suite.categories()
    report = EvalHarness(warranty_target, mode="fixture", client=NoNetwork()).run(suite)
    assert report.failed == [] and len(report.results) == len(suite.cases)
    assert report.mode == "fixture" and report.spent == 0 and report.remote_graders == ()


def test_golden_gap_is_reported():
    suite = EvalSuite("s", "1", (EvalCase("a", "1", {}, category="clean"),))
    assert "reviewer_edit" in golden_gaps(suite)


def test_rubric_without_fixture_judgment_fails_the_case_instead_of_calling_out():
    rubric = Rubric("q", "?", "r1", 0.8, "labeled-set")
    case = EvalCase("c", "1", {}, graders=(rubric,))
    report = EvalHarness(lambda c, x: TargetResult({"a": 1})).run(EvalSuite("s", "1", (case,)))
    assert not report.results[0].passed and "fixture_judgments" in report.results[0].error


def test_threshold_requires_a_calibration_reference():
    with pytest.raises(TypeError):
        Rubric("q", "?", "r1", 0.8)  # type: ignore[call-arg]


def test_deterministic_graders():
    out = {"draft": {"route": "review", "reasons": ["missing:serial"]}, "n": 3}
    suite = EvalSuite(
        "s",
        "1",
        (
            EvalCase(
                "c",
                "1",
                {},
                graders=(
                    Exact("draft.route", "review"),
                    Regex("draft.reasons.0", "^missing"),
                    Code("n-ok", lambda o: o["n"] > 2),
                    Exact("draft.nope", 1),
                ),
            ),
        ),
    )
    r = EvalHarness(lambda c, x: TargetResult(out)).run(suite).results[0]
    assert [g.passed for g in r.grades] == [True, True, True, False]
    assert r.score == 0.75 and not r.passed and "<missing>" in r.grades[3].detail


def test_json_suite_loader(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(
        json.dumps(
            {
                "name": "j",
                "version": 2,
                "cases": [
                    {
                        "id": "a",
                        "version": 1,
                        "category": "clean",
                        "graders": [
                            {"type": "exact", "path": "x", "expected": 1},
                            {"type": "regex", "path": "y", "pattern": "^a"},
                        ],
                    }
                ],
            }
        )
    )
    suite = load_suite(p)
    report = EvalHarness(lambda c, x: TargetResult({"x": 1, "y": "abc"})).run(suite)
    assert suite.version == "2" and report.results[0].passed
    p.write_text(
        json.dumps(
            {
                "name": "j",
                "version": 1,
                "cases": [{"id": "a", "version": 1, "graders": [{"type": "telepathy"}]}],
            }
        )
    )
    with pytest.raises(ValueError, match="telepathy"):
        load_suite(p)


# ---- reports and CI behavior
def two_case_report(score_b=1.0):
    cases = tuple(
        EvalCase(i, "1", {}, graders=(Code("g", lambda o, s=s: s),))
        for i, s in (("a", 1.0), ("b", score_b))
    )
    return EvalHarness(lambda c, x: TargetResult({})).run(EvalSuite("s", "1", cases))


def test_json_and_junit_reports():
    report = two_case_report(0.0)
    data = json.loads(report.to_json())
    assert data["summary"] == {"total": 2, "failed": 1}
    assert {"score", "evidence_refs", "usage", "cost_state"} <= set(data["cases"][0])
    root = ET.fromstring(report.to_junit())
    assert root.get("failures") == "1" and root.find("testcase[@name='b']/failure") is not None


def test_regression_beyond_margin_exits_nonzero_and_names_the_case():
    report = two_case_report(0.70)
    regs = find_regressions(report, {"a": 1.0, "b": 0.95}, margin=0.1)
    assert [r.case_id for r in regs] == ["b"]
    assert exit_code(report, {"a": 1.0, "b": 0.95}, margin=0.1, fail_on_failure=False) == 1
    assert exit_code(report, {"a": 1.0, "b": 0.75}, margin=0.1, fail_on_failure=False) == 0


def test_failed_case_exits_nonzero_by_default():
    assert exit_code(two_case_report(0.0)) == 1 and exit_code(two_case_report(1.0)) == 0


# ---- live: budgets, costs, replay
class Judge:
    def __init__(self, cost=0.5):
        self.cost, self.ids = cost, []

    def judge(self, questions, rows, run_id):
        self.ids.append(run_id)
        ans = type("A", (), {"yes": 0.9})()
        usage = type("U", (), {"cost": self.cost})() if self.cost is not None else None
        return type(
            "R", (), {"results": [type("Row", (), {"answers": {"q": ans}})()], "usage": usage}
        )()


def live_suite(n=4):
    rubric = Rubric("q", "?", "r1", 0.8, "labeled-set")
    return EvalSuite(
        "live",
        "1",
        tuple(EvalCase(f"c{i}", "1", {}, graders=(rubric,), cost_estimate=0.5) for i in range(n)),
    )


def test_live_budget_stops_and_lists_the_cases_not_run():
    judge = Judge(cost=0.5)
    client = type("C", (), {"decisions": judge})()
    report = EvalHarness(lambda c, x: TargetResult({"v": 1}), "live", client, budget=1.0).run(
        live_suite()
    )
    assert [r.case_id for r in report.results] == ["c0", "c1"]
    assert list(report.not_run) == ["c2", "c3"] and report.spent == 1.0
    assert report.remote_graders == ("q",)  # named, so the cost is attributable
    assert "skipped" in report.to_junit()


def test_unknown_cost_is_reported_unavailable_never_zero():
    client = type("C", (), {"decisions": Judge(cost=None)})()
    r = EvalHarness(lambda c, x: TargetResult({}), "live", client).run(live_suite(1)).results[0]
    assert r.cost_state == "unavailable" and r.cost is None
    g = r.grades[0]
    assert g.rubric_version == "r1" and g.judgment_run_id.startswith("eval:c0:1:r1:")
    assert g.calibrated_from == "labeled-set"


def test_late_rerun_shows_new_spend(tmp_path):
    from rolit.durable import ReplayWindowGuard, SqliteRunStore
    from rolit.memory import Scope

    class Clock:
        now = 1_000_000.0

        def __call__(self):
            return self.now

    clock = Clock()
    store = SqliteRunStore(tmp_path / "e.db", clock)
    store.migrate()
    guard = ReplayWindowGuard(store, Scope("t"), clock=clock)
    rubric = Rubric("q", "?", "r1", 0.8, "set", replay_guard=guard)
    suite = EvalSuite("s", "1", (EvalCase("c", "1", {}, graders=(rubric,)),))
    judge = Judge()
    h = EvalHarness(
        lambda c, x: TargetResult({"v": 1}), "live", type("C", (), {"decisions": judge})()
    )
    first = h.run(suite)
    clock.now += 86400
    assert h.run(suite).new_spend_cases == [] and judge.ids[0] == judge.ids[1]  # a replay
    clock.now += 8 * 86400
    late = h.run(suite)
    assert late.new_spend_cases == ["c"] and judge.ids[2] != judge.ids[0]
    assert first.new_spend_cases == []


def test_live_mode_requires_a_client():
    with pytest.raises(ValueError):
        EvalHarness(lambda c, x: TargetResult({}), "live").run(live_suite(1))


# ---- tracing
def test_case_ids_are_span_attributes_never_metric_labels():
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    report = two_case_report(1.0)
    exporter = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    export_spans(report, tp.get_tracer("t"))
    attrs = [s.attributes for s in exporter.get_finished_spans()]
    assert {a.get("rolit.case_id") for a in attrs} >= {"a", "b"}

    reader = InMemoryMetricReader()
    record_metrics(report, MeterProvider(metric_readers=[reader]).get_meter("m"))
    points = (
        reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics[0].data.data_points
    )
    labels = {k for p in points for k in p.attributes}
    values = {str(v) for p in points for v in p.attributes.values()}
    assert labels == {"suite", "mode", "outcome"} and not ({"a", "b"} & values)
