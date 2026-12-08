import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from rolit.cli import main
from rolit.cli.commands.doctor import (
    KeyInfo,
    Report,
    hygiene_findings,
    key_findings,
    rotation_findings,
)
from rolit.cli.commands.new import DraftError, parse_files
from rolit.client.keys import ApiKeyInfo, KeyAdmin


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


class _FakeClient:
    def __init__(self, limits=None, limits_error=None):
        from rolit.resources.models import Limits

        lim = Limits.model_validate(limits) if limits is not None else None

        class _Models:
            @staticmethod
            def list():
                return type("L", (), {"data": [1]})()

        class _Limits:
            @staticmethod
            def get():
                if limits_error is not None:
                    raise limits_error
                return lim

        self.models, self.limits = _Models, _Limits


def _doctor(project, client, *extra):
    code, out, _ = cli(
        ["--json", "doctor", *extra], project, env={"ROLIT_API_KEY": "rk-x"}, client=client
    )
    return code, {f["check"]: f for f in json.loads(out)["findings"]}


def test_doctor_discovers_capabilities_from_limits(project):
    caps = {"chat": {"eligible": True}, "generation": {"eligible": True}}
    _, found = _doctor(
        project, _FakeClient({"plan": "pro", "capabilities": caps}), "--uses", "chat"
    )
    assert "generation" in found["key.least_capability"]["message"]
    assert found["limits"]["level"] == "ok"


def test_doctor_reports_ineligible_capability(project):
    caps = {"chat": {"eligible": False}}
    code, found = _doctor(project, _FakeClient({"capabilities": caps}), "--uses", "chat")
    assert code == 1 and found["key.eligibility"]["level"] == "error"


def test_doctor_tolerates_backend_without_limits(project):
    _, found = _doctor(project, _FakeClient(limits_error=RuntimeError("404")))
    assert found["limits"]["level"] == "warn" and found["key.capabilities"]["level"] == "info"


# ---- doctor: expiry and rotation from key metadata (8.5)

NOW = datetime(2026, 12, 3, 12, tzinfo=UTC)
KBASE = "https://api.test/api/v1"


def key(id, used=None, revoked=None, expires=None, caps=("chat",), prefix=None, **kw):
    return ApiKeyInfo(
        id=id,
        name=id,
        key_prefix=prefix or f"rk-{id}",
        allowed_capabilities=list(caps),
        last_used_at=used,
        revoked_at=revoked,
        expires_at=expires,
        **kw,
    )


def rotation(keys, old, new):
    r = Report()
    rotation_findings(keys, old, new, r, now=NOW)
    return [(f.level, f.message) for f in r.findings if f.check == "key.rotation"]


def test_rotation_refuses_revoke_before_successor_traffic():
    found = rotation([key("old", used=NOW), key("new")], "old", "new")
    assert found[0][0] == "error" and "keep the predecessor" in found[0][1]


def test_rotation_warns_while_predecessor_still_used():
    keys = [key("old", used=NOW), key("new", used=NOW - timedelta(hours=1))]
    assert rotation(keys, "old", "new")[0][0] == "warn"


def test_rotation_ok_once_traffic_moved():
    keys = [key("old", used=NOW - timedelta(days=1)), key("new", used=NOW)]
    level, msg = rotation(keys, "rk-old", "new")[0]  # by prefix or ID
    assert level == "ok" and "safe to revoke old" in msg


def test_rotation_flags_lost_capabilities_and_inactive_successor():
    keys = [key("old", caps=("chat", "extraction")), key("new", used=NOW)]
    assert any("extraction" in m for _, m in rotation(keys, "old", "new"))
    keys = [key("old"), key("new", used=NOW, revoked=NOW)]
    assert rotation(keys, "old", "new")[0] == ("error", "successor new is not active")


def test_rotation_unknown_keys():
    assert rotation([key("new")], "gone", "new")[0][0] == "error"
    assert rotation([key("old")], "old", None)[0][0] == "error"


def test_hygiene_flags_no_expiry_and_imminent_expiry():
    r = Report()
    hygiene_findings(key("a"), r, now=NOW)
    hygiene_findings(key("b", expires=NOW + timedelta(days=2)), r, now=NOW)
    hygiene_findings(key("c", expires=NOW + timedelta(days=30), created_at=NOW), r, now=NOW)
    assert [f.level for f in r.findings] == ["warn", "warn"]


@respx.mock
def test_key_admin_lists_with_session_token_and_never_keeps_a_secret():
    route = respx.get(f"{KBASE}/workspaces/ws-1/llm-api-keys").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": [
                    {
                        "id": "k1",
                        "key_prefix": "rk-abc",
                        "key": "rk-abcSECRET",
                        "allowed_capabilities": ["CHAT"],
                        "last_used_at": "2026-12-03T10:00:00Z",
                        "future": 1,
                    }
                ],
            },
        )
    )
    admin = KeyAdmin("jwt-token", base_url=KBASE)
    [k] = admin.list(workspace_id="ws-1")
    admin.close()
    assert route.calls[0].request.headers["authorization"] == "Bearer jwt-token"
    assert "SECRET" not in repr(k) and "SECRET" not in k.model_dump_json()
    assert k.capabilities == {"chat"} and k.is_key("rk-abcSECRET")


@respx.mock
def test_doctor_rotation_end_to_end(project):
    respx.get(f"{KBASE}/llm-api-keys").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": [
                    {"id": "old", "key_prefix": "rk-old", "last_used_at": "2026-12-01T00:00:00Z"},
                    {
                        "id": "new",
                        "key_prefix": "rk-new",
                        "last_used_at": "2026-12-03T00:00:00Z",
                        "expires_at": "2027-01-01T00:00:00Z",
                        "allowed_models": ["m"],
                        "allowed_capabilities": ["chat", "generation"],
                    },
                ],
            },
        )
    )
    env = {"ROLIT_SESSION_TOKEN": "jwt", "ROLIT_BASE_URL": KBASE, "ROLIT_API_KEY": "rk-newXYZ"}
    code, out, _ = cli(
        ["--json", "doctor", "--rotate-from", "old", "--capabilities", "chat,generation"],
        project,
        env=env,
        client=_FakeClient(limits_error=RuntimeError("x")),
    )
    found = {f["check"]: f for f in json.loads(out)["findings"]}
    assert found["key.rotation"]["level"] == "ok"  # successor defaults to this key
    # allowed_models now comes from metadata, not a flag
    assert found["key.allowed_models"]["level"] == "error" and code == 1
    assert "rk-newXYZ" not in out


def test_doctor_rotation_without_session_token_explains(project):
    code, out, _ = cli(["--json", "doctor", "--rotate-from", "old"], project)
    found = {f["check"]: f for f in json.loads(out)["findings"]}
    assert code == 1 and "ROLIT_SESSION_TOKEN" in found["key.rotation"]["message"]


def test_doctor_rejected_key_is_not_reported_reachable(project):
    from rolit.client.errors import AuthenticationError, ErrorDetail

    class Rejecting:
        class models:
            @staticmethod
            def list():
                raise AuthenticationError(ErrorDetail("no", code="invalid_api_key"))

    _, found = _doctor(project, Rejecting())
    assert found["credentials"]["level"] == "error" and "ingress" not in found
