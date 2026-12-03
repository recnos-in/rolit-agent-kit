"""A Rolit project on disk: `rolit.toml`, `agent.py` and the gate between eval and live."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rolit.cli.errors import ConfigError
from rolit.evals import EvalSuite
from rolit.evals.harness import EvalContext, TargetResult

CONFIG = "rolit.toml"
STATE_DIR = ".rolit"
STATE_FILE = "eval-state.json"
TRACKED = ("rolit.toml", "agent.py", "evals", "fixtures")


@dataclass(slots=True)
class ProjectSpec:
    """What a project's `agent.py` hands to the CLI via `build()`."""

    suite: EvalSuite
    fixture_target: Callable[[Any, EvalContext], TargetResult]
    live_target: Callable[[Any, EvalContext], TargetResult] | None = None
    agent: Any = None  # rolit.agents.Agent, for doctor and live safety checks


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    name: str
    version: str
    template: str
    store_kind: str
    store_path: str
    store_dsn_env: str
    tenant: str


def read_config(root: Path) -> ProjectConfig:
    path = root / CONFIG
    if not path.is_file():
        raise ConfigError(f"no {CONFIG} in {root}; run `rolit-kit init <template>` first")
    raw = tomllib.loads(path.read_text())
    proj, store = raw.get("project", {}), raw.get("store", {})
    return ProjectConfig(
        name=proj.get("name", root.name),
        version=str(proj.get("version", "0")),
        template=proj.get("template", ""),
        store_kind=store.get("kind", "sqlite"),
        store_path=store.get("path", f"{STATE_DIR}/runs.db"),
        store_dsn_env=store.get("dsn_env", "ROLIT_POSTGRES_DSN"),
        tenant=store.get("tenant", "local"),
    )


def load_spec(root: Path) -> ProjectSpec:
    agent_py = root / "agent.py"
    if not agent_py.is_file():
        raise ConfigError(f"no agent.py in {root}")
    mod_spec = importlib.util.spec_from_file_location(f"_rolit_project_{abs(hash(root))}", agent_py)
    assert mod_spec is not None and mod_spec.loader is not None
    module = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(module)
    build = getattr(module, "build", None)
    if not callable(build):
        raise ConfigError("agent.py must define build() -> rolit.cli.project.ProjectSpec")
    spec = build()
    if not isinstance(spec, ProjectSpec):
        raise ConfigError("build() must return a ProjectSpec")
    return spec


def project_digest(root: Path) -> str:
    """Hash of the files that define behavior: any edit invalidates a passed eval."""
    h = hashlib.sha256()
    for name in TRACKED:
        base = root / name
        files = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
        for f in files:
            if f.is_file():
                h.update(str(f.relative_to(root)).encode())
                h.update(f.read_bytes())
    return h.hexdigest()


def record_eval(root: Path, passed: bool) -> None:
    state = root / STATE_DIR
    state.mkdir(exist_ok=True)
    (state / STATE_FILE).write_text(
        json.dumps({"digest": project_digest(root), "passed": passed, "at": time.time()})
    )


def fixture_eval_passed(root: Path) -> tuple[bool, str]:
    """(ok, reason). Live runs require a passing fixture eval of the *current* files."""
    f = root / STATE_DIR / STATE_FILE
    if not f.is_file():
        return False, "no fixture eval has been run: run `rolit-kit eval --fixture` first"
    state = json.loads(f.read_text())
    if state.get("digest") != project_digest(root):
        return (
            False,
            "the project changed since its last fixture eval: re-run `rolit-kit eval --fixture`",
        )
    if not state.get("passed"):
        return False, "the last fixture eval failed: fix it and re-run `rolit-kit eval --fixture`"
    return True, ""
