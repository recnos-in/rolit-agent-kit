"""OpenTelemetry export of audit records (`pip install rolit-agent-kit[otel]`).

One span per record. Attributes are identifiers, outcomes and digests; free-text detail is
opt-in (`include_detail`) and always passes through redaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from rolit.audit.records import AuditRecord, AuditSink
from rolit.client.redaction import redact_text


class OtelAuditSink:
    def __init__(
        self, tracer: Any, inner: AuditSink | None = None, *, include_detail: bool = False
    ) -> None:
        self._tracer = tracer
        self._inner = inner
        self._detail = include_detail

    def write(self, record: AuditRecord) -> None:
        with self._tracer.start_as_current_span(f"rolit.{record.kind}") as span:
            attrs = {
                "rolit.outcome": record.outcome,
                "rolit.run_id": record.run_id,
                "rolit.tenant_id": record.tenant_id,
                "rolit.tool_id": record.tool_id,
                "rolit.action_id": record.action_id,
                "rolit.payload_digest": record.payload_digest,
                "rolit.reviewer": record.reviewer,
            }
            for key, value in attrs.items():
                if value is not None:
                    span.set_attribute(key, value)
            if self._detail:
                for key, value in record.detail.items():
                    span.set_attribute(f"rolit.detail.{key}", redact_text(str(value)))
        if self._inner is not None:
            self._inner.write(record)

    def records(self) -> Iterable[AuditRecord]:
        return self._inner.records() if self._inner is not None else []
