"""CLI output: everything is redacted; `--json` puts only JSON on stdout."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, TextIO

from rolit.client.redaction import redact_text, redact_value


@dataclass(slots=True)
class Output:
    json_mode: bool = False
    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)

    def result(self, data: Any, text: str | None = None) -> None:
        """The command's result. JSON mode prints exactly one JSON document to stdout."""
        if self.json_mode:
            print(
                json.dumps(redact_value(data), indent=2, sort_keys=True, default=str),
                file=self.stdout,
            )
        elif text is not None:
            print(redact_text(text), file=self.stdout)

    def event(self, data: dict[str, Any]) -> None:
        """One structured event per line (`run --fixture`). Always JSON."""
        print(json.dumps(redact_value(data), sort_keys=True, default=str), file=self.stdout)

    def info(self, message: str) -> None:
        """Human diagnostics. In JSON mode these go to stderr so stdout stays machine-clean."""
        print(redact_text(message), file=self.stderr if self.json_mode else self.stdout)

    def error(self, message: str) -> None:
        print(redact_text(message), file=self.stderr)
