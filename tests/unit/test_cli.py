import io
import json
from pathlib import Path

import pytest

from rolit.cli import main
from rolit.cli.commands.doctor import KeyInfo, Report, key_findings
from rolit.cli.commands.new import DraftError, parse_files


def cli(argv, cwd, env=None, client=None, runner=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(
        argv,
        cwd=cwd,
        env=env if env is not None else {},
        stdout=out,
        stderr=err,
        client_factory=(lambda: client) if client else None,
        run_command=runner,
    )
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def project(tmp_path):
    assert cli(["init", "warranty", "--dir", "proj"], tmp_path)[0] == 0
    return tmp_path / "proj"


# ---- init
def test_init_scaffolds_a_deterministic_project(tmp_path):
    code, out, _ = cli(["--json", "init", "warranty", "--dir", "a"], tmp_path)
    assert code == 0 and {"rolit.toml", "agent.py", ".env.example"} <= set(
        json.loads(out)["created"]
    )
    cli(["init", "warranty", "--dir", "b", "--name", "a"], tmp_path)
    for rel in ("agent.py", "rolit.toml", "evals/cases.json"):
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()
    assert "{{name}}" not in (tmp_path / "a" / "rolit.toml").read_text()


def test_init_refuses_to_overwrite_and_writes_nothing(tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "agent.py").write_text("mine")
    code, _, err = cli(["init", "warranty", "--dir", "p"], tmp_path)
    assert code == 1 and "agent.py" in err
    assert (tmp_path / "p" / "agent.py").read_text() == "mine" and not (
        tmp_path / "p" / "rolit.toml"
    ).exists()


def test_init_unknown_template_lists_available(tmp_path):
    code, _, err = cli(["init", "nope"], tmp_path)
    assert code == 2 and "warranty" in err


def test_env_example_has_no_secret(project):
    assert "rk-" not in (project / ".env.example").read_text()


# ---- eval + run gating
def test_fixture_eval_passes_with_no_network_and_exits_zero(project):
    code, out, _ = cli(["--json", "eval", "--fixture"], project)
    data = json.loads(out)
    assert code == 0 and data["summary"] == {"total": 5, "failed": 0} and data["mode"] == "fixture"


def test_live_run_refused_before_eval_with_reason(project):
    code, _, err = cli(["run", "--live"], project, env={"ROLIT_API_KEY": "rk-x"})
    assert code == 3 and "eval --fixture" in err


def test_live_refused_when_files_change_after_a_passing_eval(project):
    cli(["eval", "--fixture"], project)
    (project / "fixtures" / "receipt_clean.txt").write_text("Merchant: X\n")
    code, _, err = cli(["run", "--live"], project, env={"ROLIT_API_KEY": "rk-x"})
    assert code == 3 and "changed" in err


def test_live_needs_explicit_credentials(project):
    cli(["eval", "--fixture"], project)
    code, _, err = cli(["run", "--live"], project, env={})
    assert code == 3 and "ROLIT_API_KEY" in err


def test_live_run_after_passing_eval_emits_events_with_usage(project):
    cli(["eval", "--fixture"], project)

    class Decisions:
        @staticmethod
        def judge(questions, rows, run_id):
            ans = type("A", (), {"yes": 0.9})()
            return type(
                "R",
                (),
                {"results": [type("Row", (), {"answers": {"consistent": ans}})()], "usage": None},
            )()

    client = type("C", (), {"decisions": Decisions})()
    code, out, _ = cli(
        ["run", "--live", "--case", "clean-approve"],
        project,
        env={"ROLIT_API_KEY": "rk-x"},
        client=client,
    )
    event = json.loads(out.strip().splitlines()[0])
    assert code == 0 and event["mode"] == "live" and event["status"] == "ok"


def test_run_fixture_emits_one_json_event_per_case(project):
    code, out, _ = cli(["run", "--fixture"], project)
    events = [json.loads(line) for line in out.strip().splitlines()]
    assert code == 0 and len(events) == 5 and all(e["mode"] == "fixture" for e in events)


def test_eval_failure_exit_code_and_reports(project):
    (project / "evals" / "cases.json").write_text(
        json.dumps(
            {
                "name": "x",
                "version": 1,
                "cases": [
                    {
                        "id": "bad",
                        "version": 1,
                        "inputs": {"receipt_file": "receipt_clean.txt"},
                        "fixture_judgments": {"judge": 0.95},
                        "graders": [
                            {"type": "exact", "path": "draft.route", "expected": "reject_draft"}
                        ],
                    }
                ],
            }
        )
    )
    code, _, _err = cli(
        ["eval", "--fixture", "--report-json", "r.json", "--junit", "r.xml"], project
    )
    assert code == 1 and json.loads((project / "r.json").read_text())["summary"]["failed"] == 1
    assert "<failure" in (project / "r.xml").read_text()
    assert (
        cli(["run", "--live"], project, env={"ROLIT_API_KEY": "rk-x"})[0] == 3
    )  # failed eval gates live


def test_regression_against_baseline_exits_nonzero(project):
    (project / "base.json").write_text(json.dumps({"clean-approve": 1.0, "expired": 1.0}))
    assert cli(["eval", "--fixture", "--baseline", "base.json"], project)[0] == 0
    (project / "base.json").write_text(json.dumps({"clean-approve": 2.0}))  # impossible bar
    code, out, _ = cli(["--json", "eval", "--fixture", "--baseline", "base.json"], project)
    assert code == 1 and json.loads(out)["regressions"][0]["case_id"] == "clean-approve"


def test_live_eval_requires_budget(project):
    cli(["eval", "--fixture"], project)
    assert cli(["eval", "--live"], project, env={"ROLIT_API_KEY": "rk-x"})[0] == 2


# ---- output safety
def test_json_mode_keeps_stdout_pure_and_redacts(project):
    _code, out, err = cli(
        ["--json", "eval", "--fixture"], project, env={"ROLIT_API_KEY": "rk-supersecret"}
    )
    json.loads(out)  # stdout is exactly one JSON document
    assert "rk-supersecret" not in out + err


def test_errors_never_echo_a_key(project):
    _code, out, err = cli(["run", "--live"], project, env={"ROLIT_API_KEY": "rk-supersecret"})
    assert "rk-supersecret" not in out + err


# ---- doctor
def test_doctor_flags_model_restricted_generation_key():
    r = Report()
    key_findings(KeyInfo(frozenset({"chat", "generation"}), allowed_models=True), {"chat"}, r)
    errs = [f for f in r.findings if f.level == "error"]
    assert errs and "scope_not_allowed" in errs[0].message and "generation" in errs[0].message


def test_doctor_reports_unused_capability_as_least_capability_finding():
    r = Report()
    key_findings(KeyInfo(frozenset({"chat", "extraction"})), {"chat"}, r)
    assert any(f.check == "key.least_capability" and "extraction" in f.message for f in r.findings)


def test_doctor_reports_missing_capability():
    r = Report()
    key_findings(KeyInfo(frozenset({"chat"})), {"chat", "voice"}, r)
    assert any(f.level == "error" and "voice" in f.message for f in r.findings)


def test_doctor_end_to_end_read_only(project):
    class Models:
        @staticmethod
        def list():
            return type("L", (), {"data": [1, 2]})()

    client = type("C", (), {"models": Models})()
    code, out, _ = cli(
        [
            "--json",
            "doctor",
            "--capabilities",
            "chat,generation",
            "--allowed-models",
            "--uses",
            "chat",
        ],
        project,
        env={"ROLIT_API_KEY": "rk-x"},
        client=client,
    )
    data = json.loads(out)
    assert code == 1 and data["ok"] is False
    assert any(f["check"] == "catalog" for f in data["findings"])


def test_doctor_without_key_skips_network(project):
    code, out, _ = cli(["--json", "doctor"], project)
    assert code == 0 and any(f["check"] == "credentials" for f in json.loads(out)["findings"])


# ---- new
GOOD = json.dumps(
    {
        "files": {
            "rolit.toml": "[project]\nname='x'\n",
            "agent.py": "def build(): ...\n",
            "fixtures/a.txt": "synthetic",
        }
    }
)


class FakeChat:
    def __init__(self, reply):
        self.reply = reply

    def create(self, model, messages):
        self.model = model
        return type("C", (), {"text": self.reply})()


def fake_client(reply=GOOD, models=("m1", "m2")):
    chat = FakeChat(reply)
    listing = type("L", (), {"data": [type("M", (), {"id": m})() for m in models]})()
    return type(
        "C", (), {"chat": chat, "models": type("M", (), {"list": staticmethod(lambda: listing)})()}
    ), chat


def test_new_shows_a_diff_and_writes_nothing_without_write_flag(tmp_path):
    client, chat = fake_client()
    code, out, _ = cli(["--json", "new", "a returns agent", "--dir", "d"], tmp_path, client=client)
    data = json.loads(out)
    assert code == 0 and data["written"] is False and "+++ b/agent.py" in data["diff"]
    assert not (tmp_path / "d").exists() and chat.model == "m1"  # discovered, not hardcoded


def test_new_write_creates_files_and_refuses_overwrite(tmp_path):
    client, _ = fake_client()
    assert cli(["new", "x", "--dir", "d", "--write"], tmp_path, client=client)[0] == 0
    assert (tmp_path / "d" / "agent.py").exists()
    code, _, err = cli(["new", "x", "--dir", "d", "--write"], tmp_path, client=client)
    assert code == 1 and "overwrite" in err


def test_new_rejects_unknown_model(tmp_path):
    client, _ = fake_client()
    code, _, err = cli(["new", "x", "--model", "ghost"], tmp_path, client=client)
    assert code == 1 and "m1" in err


@pytest.mark.parametrize("bad", ["../evil.py", "/etc/passwd", "secrets/x"])
def test_new_confines_paths_to_the_project(bad):
    reply = json.dumps({"files": {"rolit.toml": "x", "agent.py": "y", bad: "z"}})
    with pytest.raises(DraftError):
        parse_files(reply)


def test_new_requires_the_core_files():
    with pytest.raises(DraftError):
        parse_files(json.dumps({"files": {"README.md": "x"}}))


def test_generated_project_must_pass_eval_before_live(tmp_path):
    client, _ = fake_client()
    cli(["new", "x", "--dir", "d", "--write"], tmp_path, client=client)
    code, _, err = cli(["run", "--live"], tmp_path / "d", env={"ROLIT_API_KEY": "rk-x"})
    assert code == 3 and "eval --fixture" in err


# ---- deploy + logs
def test_deploy_rejects_managed_targets(project):
    code, _, err = cli(["deploy", "--target", "rolit-managed"], project)
    assert code == 1 and "not available" in err


def test_deploy_migrates_then_writes_manifest_without_secrets(project):
    calls = []
    code, out, _ = cli(
        ["--json", "deploy", "--build", "--apply", "--image", "reg/x:1"],
        project,
        env={"ROLIT_API_KEY": "rk-supersecret"},
        runner=lambda argv, cwd: calls.append(argv) or 0,
    )
    manifest = (project / "deploy" / "k8s.yaml").read_text()
    assert (
        code == 0 and calls[0][:2] == ["docker", "build"] and calls[1][:2] == ["kubectl", "apply"]
    )
    assert "reg/x:1" in manifest and "secretKeyRef" in manifest and "rk-supersecret" not in manifest
    assert json.loads(out)["schema_version"] >= 1  # migrations ran first


def test_deploy_stops_if_the_build_fails(project):
    code, _, err = cli(["deploy", "--build", "--apply"], project, runner=lambda a, c: 1)
    assert code == 1 and "build failed" in err


def test_logs_reads_committed_events(project):
    from test_runner import Scripted, agent

    from rolit.agents import ModelTurn
    from rolit.durable import DurableRunner, SqliteRunStore
    from rolit.memory import Scope

    (project / ".rolit").mkdir(exist_ok=True)
    store = SqliteRunStore(project / ".rolit" / "runs.db")
    store.migrate()
    r = DurableRunner(
        Scripted([ModelTurn(text="hi", usage={"cost": 0.1})]), store, Scope("local"), worker_id="w"
    ).run(agent(), mode="live")
    code, out, _ = cli(["--json", "logs", r.run_id], project)
    events = json.loads(out)["events"]
    assert code == 0 and [e["seq"] for e in events] == sorted(e["seq"] for e in events) and events
    code, out, _ = cli(["--json", "logs", r.run_id, "--after", str(events[0]["seq"])], project)
    assert len(json.loads(out)["events"]) == len(events) - 1


def test_no_rolit_executable_is_installed():
    scripts = __import__("tomllib").loads(Path("pyproject.toml").read_text())["project"]["scripts"]
    assert set(scripts) == {"rolit-kit"}
