"""Everything a command needs from its environment, injectable for tests."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rolit.cli.output import Output

ClientFactory = Callable[[], Any]
CommandRunner = Callable[[list[str], Path], int]


def _run_subprocess(argv: list[str], cwd: Path) -> int:
    return subprocess.run(argv, cwd=cwd, check=False).returncode


@dataclass(slots=True)
class AppContext:
    out: Output
    cwd: Path = field(default_factory=Path.cwd)
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    client_factory: ClientFactory | None = None
    run_command: CommandRunner = _run_subprocess

    def client(self) -> Any:
        if self.client_factory is not None:
            return self.client_factory()
        from rolit.client import Rolit

        return Rolit(self.env.get("ROLIT_API_KEY"), base_url=self.env.get("ROLIT_BASE_URL"))
