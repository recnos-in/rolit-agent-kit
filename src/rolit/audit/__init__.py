"""Audit trail: approvals, tool invocations, external effects and policy outcomes.

Records carry identifiers and digests, never argument values or tool output, so exporting a
trail does not export customer content. Content in traces is opt-in (see `otel`).
"""

from rolit.audit.records import (
    AuditRecord,
    AuditSink,
    JsonlAuditSink,
    KeyIdentity,
    MemoryAuditSink,
    export_run,
)

__all__ = [
    "AuditRecord",
    "AuditSink",
    "JsonlAuditSink",
    "KeyIdentity",
    "MemoryAuditSink",
    "export_run",
]
