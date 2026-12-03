from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from rolit.client.redaction import redact_text

KINDS = ("tool_call", "approval", "external_effect", "policy", "run", "deletion")


@dataclass(frozen=True, slots=True)
class KeyIdentity:
    """Who the key acts for. A workspace key bills the workspace and may belong to a service
    identity; both IDs come from key management, never from the key string itself."""

    organization_id: str | None = None
    service_identity_id: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> KeyIdentity | None:
        env = os.environ if env is None else env
        org = env.get("ROLIT_ORGANIZATION_ID") or None
        sid = env.get("ROLIT_SERVICE_IDENTITY_ID") or None
        return cls(org, sid) if org or sid else None


@dataclass(frozen=True, slots=True)
class AuditRecord:
    kind: str  # one of KINDS
    outcome: str
    run_id: str | None = None
    tenant_id: str | None = None
    tool_id: str | None = None
    action_id: str | None = None
    payload_digest: str | None = None
    reviewer: str | None = None
    detail: dict[str, str] = field(default_factory=dict)  # short labels only, never content
    at: float = field(default_factory=time.time)
    organization_id: str | None = None
    service_identity_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["detail"] = {k: redact_text(str(v)) for k, v in self.detail.items()}
        return d


class AuditSink(Protocol):
    def write(self, record: AuditRecord) -> None: ...
    def records(self) -> Iterable[AuditRecord]: ...


class MemoryAuditSink:
    def __init__(self) -> None:
        self._rows: list[AuditRecord] = []
        self._lock = threading.Lock()

    def write(self, record: AuditRecord) -> None:
        with self._lock:
            self._rows.append(record)

    def records(self) -> list[AuditRecord]:
        with self._lock:
            return list(self._rows)


class JsonlAuditSink:
    """Append-only file, one JSON object per line, flushed per record."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def write(self, record: AuditRecord) -> None:
        line = json.dumps(record.as_dict(), sort_keys=True)
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def records(self) -> list[AuditRecord]:
        if not self.path.is_file():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            known = {k: v for k, v in d.items() if k in AuditRecord.__dataclass_fields__}
            out.append(AuditRecord(**known))  # tolerate fields from a newer version
        return out


def export_run(sink: AuditSink, run_id: str, tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Everything recorded for one run, oldest first. Passing `tenant_id` filters to that
    tenant, so an auditor never sees another tenant's records."""
    rows = [
        r
        for r in sink.records()
        if r.run_id == run_id and (tenant_id is None or r.tenant_id == tenant_id)
    ]
    return [r.as_dict() for r in sorted(rows, key=lambda r: r.at)]
