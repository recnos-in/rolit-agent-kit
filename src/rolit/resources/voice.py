"""Voice calls (`/voice/**`): wire models, sans-IO ops and NDJSON event translation.

Voice routes answer in the `{"success", "data"}` envelope and stream call events as NDJSON
(one object per line, blank heartbeat lines, a clean close once the call is terminal and every
event is delivered). Events carry a gap-free `seq`; reconnecting with `after=<last seq>` resumes
without loss or duplicates.

A create always carries an `Idempotency-Key`. The backend keeps that claim durably: re-sending
the same key with the same spec returns the original call and never dials again, and a changed
spec is `409 spec_changed`. The SDK still never resends a create on its own after an ambiguous
response; the caller (or the `Voice.call` tool) recovers by re-sending with the same key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from rolit.client.deadline import Deadline
from rolit.client.retry import Kind
from rolit.client.transport import Request
from rolit.modal.evidence import Evidence, Locator
from rolit.resources.models import _Wire
from rolit.resources.ops import Op

TERMINAL_STATUSES = frozenset({"ended", "failed", "rejected", "interrupted"})

# Event kind -> the call status it announces. `answered` moves the call to `in_progress`.
_KIND_STATUS = {
    "dialing": "dialing",
    "ringing": "ringing",
    "answered": "in_progress",
    "ending": "ending",
    "ended": "ended",
    "failed": "failed",
    "rejected": "rejected",
    "interrupted": "interrupted",
}

NO_SEGMENT_TIMING = "transcript_turn_has_no_offset"
END_UNKNOWN = "transcript_turn_end_unknown"


@dataclass(frozen=True, slots=True)
class CallSpec:
    """What to call and how. Its digest (from preview) is what an approval binds to."""

    to: str
    caller_id: str
    brief: str
    max_seconds: int
    max_credits: int
    record: bool = False
    language: str = "en"

    def wire(self) -> dict[str, Any]:
        return {
            "to": self.to,
            "caller_id": self.caller_id,
            "brief": self.brief,
            "max_seconds": self.max_seconds,
            "max_credits": self.max_credits,
            "record": self.record,
            "language": self.language,
        }


class Estimate(_Wire):
    max_credits: int | None = None
    max_seconds: int | None = None


class CallPreview(_Wire):
    spec_digest: str
    normalized: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    estimate: Estimate | None = None
    local_time_at_callee: str | None = None
    disclosure_text: str | None = None


class PlacedCall(_Wire):
    call_id: str
    status: str


class CallInfo(_Wire):
    call_id: str | None = None
    id: str | None = None
    status: str
    to_masked: str | None = None
    sip_status: str | None = None
    started_at: str | None = None
    answered_at: str | None = None
    ended_at: str | None = None
    measured_seconds: int | None = None
    credits_charged: int | None = None
    failure_code: str | None = None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class CallPage(_Wire):
    items: list[CallInfo] = Field(default_factory=list)
    next_cursor: str | None = None


class CallEvent(_Wire):
    """One committed call event. Unknown kinds are kept; `status` is set only for transitions."""

    seq: int
    kind: str
    at: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @property
    def status(self) -> str | None:
        return _KIND_STATUS.get(self.kind)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class TranscriptTurn(_Wire):
    speaker: str | None = None
    offset_ms: int | None = None
    text: str = ""


class Transcript(_Wire):
    turns: list[TranscriptTurn] = Field(default_factory=list)

    def evidence(self, call_id: str, *, end_seconds: float | None = None) -> list[Evidence]:
        """One fact per turn with a `time_range` from segment timing. A turn ends where the
        next one starts; the last ends at `end_seconds` (the call's measured length) if known.
        A turn without timing keeps an `unavailable` locator with the reason, never a guess."""
        out: list[Evidence] = []
        for i, turn in enumerate(self.turns):
            start = turn.offset_ms / 1000 if turn.offset_ms is not None else None
            if i + 1 < len(self.turns):
                nxt = self.turns[i + 1].offset_ms
                end = nxt / 1000 if nxt is not None else None  # next turn untimed: end unknown
            else:
                end = end_seconds
            if start is None:
                loc = Locator.unavailable(NO_SEGMENT_TIMING)
            elif end is None or end < start:
                loc = Locator.unavailable(END_UNKNOWN)
            else:
                loc = Locator.transcript_range(start, end)
            out.append(
                Evidence(
                    source_id=f"call:{call_id}",
                    digest="sha256:" + hashlib.sha256(turn.text.encode()).hexdigest(),
                    locator=loc,
                    citation_type=f"transcript:{turn.speaker or 'unknown'}",
                    value=turn.text,
                    producing_step="voice.transcript",
                )
            )
        return out


def unwrap(body: Any) -> Any:
    """Voice routes wrap results as `{"success": true, "data": ...}`."""
    if isinstance(body, Mapping) and "data" in body and "success" in body:
        return body["data"]
    return body


def _dl(seconds: float | None) -> Deadline:
    return Deadline.after(seconds)


def _op(req: Request, model: type[_Wire]) -> Op[Any]:
    return Op(req, lambda body: model.model_validate(unwrap(body)))


def preview(spec: CallSpec, deadline: float | None) -> Op[CallPreview]:
    # Free and side-effect free: validates, normalizes and returns the digest to approve.
    req = Request("POST", "/voice/calls/preview", json=spec.wire(), deadline=_dl(deadline))
    return _op(req, CallPreview)


def place(
    spec: CallSpec,
    spec_digest: str,
    *,
    attestation: Mapping[str, Any] | None,
    hours_override_reason: str | None,
    idempotency_key: str | None,
    deadline: float | None,
) -> Op[PlacedCall]:
    body: dict[str, Any] = {**spec.wire(), "spec_digest": spec_digest}
    if attestation is not None:
        body["attestation"] = dict(attestation)
    if hours_override_reason is not None:
        body["hours_override_reason"] = hours_override_reason
    req = Request(
        "POST",
        "/voice/calls",
        json=body,
        kind=Kind.PAID_WRITE,  # never resent automatically after an ambiguous response
        idempotency_key=idempotency_key,  # generated when None (see `Request`)
        deadline=_dl(deadline),
    )
    return _op(req, PlacedCall)


def get(call_id: str, deadline: float | None) -> Op[CallInfo]:
    return _op(Request("GET", f"/voice/calls/{call_id}", deadline=_dl(deadline)), CallInfo)


def list_calls(cursor: str | None, deadline: float | None) -> Op[CallPage]:
    params = {"cursor": cursor} if cursor else None
    return _op(Request("GET", "/voice/calls", params=params, deadline=_dl(deadline)), CallPage)


def hangup(call_id: str, deadline: float | None) -> Op[None]:
    # Idempotent on the server: hanging up an ended call is a no-op, so retries are safe.
    req = Request(
        "POST", f"/voice/calls/{call_id}/hangup", kind=Kind.KEYED_WRITE, deadline=_dl(deadline)
    )
    return Op(req, lambda _: None)


def transcript(call_id: str, deadline: float | None) -> Op[Transcript]:
    req = Request("GET", f"/voice/calls/{call_id}/transcript", deadline=_dl(deadline))
    return _op(req, Transcript)


def delete_data(call_id: str, deadline: float | None) -> Op[None]:
    req = Request(
        "DELETE", f"/voice/calls/{call_id}/data", kind=Kind.KEYED_WRITE, deadline=_dl(deadline)
    )
    return Op(req, lambda _: None)


def events_request(call_id: str, after: int, deadline: float | None) -> Request:
    return Request(
        "GET",
        f"/voice/calls/{call_id}/events",
        params={"after": after},
        deadline=_dl(deadline),
    )


class EventCursor:
    """Parses NDJSON lines into `CallEvent`s and tracks the resume cursor.

    Blank lines are heartbeats. A line that is not an event object is skipped. An event at or
    below the cursor (a replay after reconnect) is dropped, so a consumer sees each seq once."""

    def __init__(self, after: int = 0) -> None:
        self.after = after
        self.terminal = False

    def feed(self, line: str) -> CallEvent | None:
        if not line.strip():
            return None
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(raw, Mapping) or not isinstance(raw.get("seq"), int):
            return None
        event = CallEvent.model_validate(raw)
        if event.seq <= self.after:
            return None
        self.after = event.seq
        self.terminal = self.terminal or event.terminal
        return event
