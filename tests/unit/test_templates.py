"""Template inventory: every shipped template scaffolds, passes its fixture eval, and states
its outcome measure and boundary."""

import io
import json
import re

import pytest

from rolit.cli import main, templates
from rolit.cli.project import load_spec
from rolit.evals import golden_gaps

ALL = [
    "claims-intake",
    "content-production",
    "document-back-office",
    "kyc-intake",
    "media-qa",
    "sales-qualification",
    "support-triage",
    "warranty",
]
REGULATED = {"claims-intake", "kyc-intake"}
NO_REVIEWER_EDIT = ("clean", "missing_evidence", "conflicting", "out_of_policy", "escalation")


def cli(argv, cwd):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, cwd=cwd, env={}, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_inventory_lists_exactly_eight_templates():
    assert templates.available() == ALL


@pytest.mark.parametrize("name", ALL)
def test_template_scaffolds_and_passes_fixture_eval(name, tmp_path):
    assert cli(["init", name, "--dir", "p"], tmp_path)[0] == 0
    code, out, err = cli(["--json", "eval", "--fixture"], tmp_path / "p")
    data = json.loads(out)
    assert code == 0, err
    assert data["summary"]["failed"] == 0 and data["summary"]["total"] >= 4
    # No fixture run may pay or write: the mode is fixture and nothing is remote.
    assert data["mode"] == "fixture"


@pytest.mark.parametrize("name", ALL)
def test_template_covers_golden_categories(name, tmp_path):
    cli(["init", name, "--dir", "p"], tmp_path)
    suite = load_spec(tmp_path / "p").suite
    assert golden_gaps(suite, NO_REVIEWER_EDIT) == []


@pytest.mark.parametrize("name", [n for n in ALL if n != "warranty"])
def test_template_states_outcome_measure_and_boundary(name, tmp_path):
    cli(["init", name, "--dir", "p"], tmp_path)
    readme = (tmp_path / "p" / "README.md").read_text()
    assert "## Outcome measure" in readme and "## Boundary" in readme
    assert "{{name}}" not in readme


@pytest.mark.parametrize("name", sorted(REGULATED))
def test_regulated_template_lists_data_paths_and_ships_synthetic_fixtures(name, tmp_path):
    cli(["init", name, "--dir", "p"], tmp_path)
    p = tmp_path / "p"
    readme = (p / "README.md").read_text()
    for path in ("Local files", "Live mode", "Rolit retention", "Run store", "Traces and reports"):
        assert path in readme
    assert "remote inference or judging" in readme and "synthetic only" in readme
    # Fixtures use reserved test markers, never plausible real identifiers.
    for f in (p / "fixtures").iterdir():
        text = f.read_text()
        assert not re.search(r"@|\b\d{3}-\d{2}-\d{4}\b|\b\d{13,19}\b", text), f.name


@pytest.mark.parametrize("name", ALL)
def test_template_never_contains_a_key(name, tmp_path):
    cli(["init", name, "--dir", "p"], tmp_path)
    for f in (tmp_path / "p").rglob("*"):
        if f.is_file():
            assert "rk-" not in f.read_text(errors="ignore"), f
