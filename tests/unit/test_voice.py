"""`voice.calls` against the literal `/voice/**` wire shapes (envelope, NDJSON, error codes)."""

import json

import httpx
import pytest
import respx

from rolit.client import AsyncRolit, RetryPolicy, Rolit
from rolit.client.errors import (
    AmbiguousExecutionError,
    CallRefusedError,
    CapabilityNotEnabledError,
    IdempotencyConflictError,
    RateLimitError,
)
from rolit.modal import Capabilities
from rolit.resources.voice import CallSpec, EventCursor, Transcript

BASE = "https://api.test/api/v1"
FAST = RetryPolicy(max_attempts=3, base_delay=0, max_delay=0)
SPEC = CallSpec(
    to="+15550100", caller_id="cid-1", brief="confirm the appointment", max_seconds=120,
    max_credits=50,
)  # fmt: skip
CALL_ID = "8f0c2b7e-4a51-4c1e-9d55-0d6b0f6f1a11"


def ok(data, status=200):
    return httpx.Response(status, json={"success": True, "data": data, "extra": 1})


def verr(code, status, retryable=False):
    body = {"success": False, "error": {"code": code, "message": "m", "retryable": retryable}}
    return httpx.Response(status, json=body)


def ndjson(*events, heartbeat=True):
    lines = [json.dumps(e) for e in events]
    if heartbeat:
        lines.insert(0, "")
    return "\n".join(lines) + "\n"


def ev(seq, kind, **data):
    return {"seq": seq, "kind": kind, "at": "2026-12-03T10:00:00Z", "data": data, "new": 1}


def client(**kw):
    return Rolit("rk-test", base_url=BASE, retry=FAST, **kw)


def mock_preview():
    preview = {"spec_digest": "sha256:abc", "warnings": [], "estimate": {"max_credits": 50}}
    return respx.post(f"{BASE}/voice/calls/preview").mock(return_value=ok(preview))


@respx.mock
def test_create_previews_then_places_with_digest_and_idempotency_key():
    mock_preview()
    place = respx.post(f"{BASE}/voice/calls").mock(
        return_value=ok({"call_id": CALL_ID, "status": "created"}, 202)
    )
    with client() as c:
        placed = c.voice.calls.create(SPEC)
    sent = place.calls[0].request
    assert placed.call_id == CALL_ID and placed.status == "created"
    assert json.loads(sent.content)["spec_digest"] == "sha256:abc"
    assert sent.headers["idempotency-key"].startswith("idem-")


@respx.mock
def test_lost_create_is_never_resent_and_recovers_with_the_same_key():
    mock_preview()
    place = respx.post(f"{BASE}/voice/calls").mock(
        side_effect=[httpx.ReadError("lost"), ok({"call_id": CALL_ID, "status": "dialing"}, 202)]
    )
    with client() as c:
        with pytest.raises(AmbiguousExecutionError) as ei:
            c.voice.calls.create(SPEC)
        assert place.call_count == 1  # no automatic second attempt
        key = ei.value.idempotency_key
        # The documented recovery: same key, same spec. The backend returns the original call.
        again = c.voice.calls.place(SPEC, "sha256:abc", idempotency_key=key)
    assert again.call_id == CALL_ID
    assert {r.request.headers["idempotency-key"] for r in place.calls} == {key}


@respx.mock
def test_reused_key_with_changed_spec_is_a_conflict():
    respx.post(f"{BASE}/voice/calls").mock(return_value=verr("spec_changed", 409))
    with client() as c, pytest.raises(IdempotencyConflictError):
        c.voice.calls.place(SPEC, "sha256:other", idempotency_key="k1")


@pytest.mark.parametrize(
    "code", ["number_blocked", "consent_required", "outside_calling_hours", "region_unsupported"]
)
@respx.mock
def test_policy_refusals_are_call_refused_and_not_retried(code):
    route = respx.post(f"{BASE}/voice/calls").mock(return_value=verr(code, 422))
    with client() as c, pytest.raises(CallRefusedError) as ei:
        c.voice.calls.place(SPEC, "sha256:abc")
    assert route.call_count == 1 and ei.value.code == code


@respx.mock
def test_daily_cap_on_create_is_not_retried():
    route = respx.post(f"{BASE}/voice/calls").mock(return_value=verr("voice_cap_reached", 429))
    with client() as c, pytest.raises(RateLimitError):
        c.voice.calls.place(SPEC, "sha256:abc")
    assert route.call_count == 1


def test_key_without_voice_fails_at_the_call_site_before_any_request():
    caps = Capabilities(held=frozenset({"chat"}))
    with client(capabilities=caps) as c, pytest.raises(CapabilityNotEnabledError):
        c.voice.calls.create(SPEC)  # no respx mock: sending would raise a different error


@respx.mock
def test_get_list_hangup_and_delete_unwrap_the_envelope():
    info = {"call_id": CALL_ID, "id": CALL_ID, "status": "ended", "measured_seconds": 42}
    respx.get(f"{BASE}/voice/calls/{CALL_ID}").mock(return_value=ok(info))
    respx.get(f"{BASE}/voice/calls").mock(return_value=ok({"items": [info], "next_cursor": "n"}))
    hang = respx.post(f"{BASE}/voice/calls/{CALL_ID}/hangup").mock(
        side_effect=[httpx.ReadError("x"), httpx.Response(204)]
    )
    delete = respx.delete(f"{BASE}/voice/calls/{CALL_ID}/data").mock(
        return_value=httpx.Response(204)
    )
    with client() as c:
        got = c.voice.calls.get(CALL_ID)
        page = c.voice.calls.list()
        c.voice.calls.hangup(CALL_ID)
        c.voice.calls.delete_data(CALL_ID)
    assert got.terminal and got.measured_seconds == 42
    assert page.items[0].status == "ended" and page.next_cursor == "n"
    assert hang.call_count == 2 and delete.call_count == 1  # hangup is idempotent: retried


@respx.mock
def test_events_skip_heartbeats_tolerate_unknown_kinds_and_stop_when_terminal():
    respx.get(f"{BASE}/voice/calls/{CALL_ID}/events").mock(
        return_value=httpx.Response(
            200,
            text=ndjson(ev(1, "dialing"), ev(2, "speaking"), ev(3, "brand_new"), ev(4, "ended")),
        )
    )
    with client() as c:
        events = list(c.voice.calls.events(CALL_ID))
    assert [e.seq for e in events] == [1, 2, 3, 4]
    assert [e.status for e in events] == ["dialing", None, None, "ended"]
    assert events[-1].terminal


@respx.mock
def test_events_resume_from_last_seq_after_a_drop_without_duplicates():
    class Dropping(httpx.SyncByteStream):
        def __iter__(self):
            yield (ndjson(ev(1, "dialing"), ev(2, "answered"), heartbeat=False)).encode()
            raise httpx.ReadError("dropped")

    route = respx.get(f"{BASE}/voice/calls/{CALL_ID}/events").mock(
        side_effect=[
            httpx.Response(200, stream=Dropping()),
            # The server replays from `after`; an overlapping event must not surface twice.
            httpx.Response(200, text=ndjson(ev(2, "answered"), ev(3, "ended"))),
        ]
    )
    with client() as c:
        seqs = [e.seq for e in c.voice.calls.events(CALL_ID)]
    assert seqs == [1, 2, 3]
    assert [r.request.url.params["after"] for r in route.calls] == ["0", "2"]


def test_event_cursor_ignores_malformed_lines():
    cur = EventCursor()
    assert cur.feed("not json") is None and cur.feed('{"kind":"x"}') is None
    assert cur.feed(json.dumps(ev(1, "ringing"))).seq == 1


def test_transcript_facts_carry_time_range_locators():
    t = Transcript.model_validate(
        {
            "turns": [
                {"speaker": "agent", "offset_ms": 0, "text": "Hello"},
                {"speaker": "callee", "offset_ms": 1500, "text": "Hi"},
                {"speaker": "agent", "offset_ms": None, "text": "untimed"},
            ]
        }
    )
    facts = t.evidence(CALL_ID, end_seconds=30)
    assert facts[0].locator.time_range == (0.0, 1.5)
    assert facts[1].locator.kind == "unavailable"  # the next turn has no offset: end unknown
    assert facts[2].locator.reason == "transcript_turn_has_no_offset"
    assert all(f.source_id == f"call:{CALL_ID}" and f.digest.startswith("sha256:") for f in facts)


def test_last_turn_ends_at_the_measured_length():
    t = Transcript.model_validate({"turns": [{"speaker": "agent", "offset_ms": 2000, "text": "x"}]})
    assert t.evidence(CALL_ID, end_seconds=9).pop().locator.time_range == (2.0, 9)
    assert t.evidence(CALL_ID).pop().locator.kind == "unavailable"


@respx.mock
async def test_async_parity_for_create_and_events():
    mock_preview()
    respx.post(f"{BASE}/voice/calls").mock(
        return_value=ok({"call_id": CALL_ID, "status": "created"}, 202)
    )
    respx.get(f"{BASE}/voice/calls/{CALL_ID}/events").mock(
        return_value=httpx.Response(200, text=ndjson(ev(1, "dialing"), ev(2, "ended")))
    )
    with client() as c:
        s_placed = c.voice.calls.create(SPEC)
        s_events = list(c.voice.calls.events(CALL_ID))
    async with AsyncRolit("rk-test", base_url=BASE, retry=FAST) as c:
        a_placed = await c.voice.calls.create(SPEC)
        a_events = [e async for e in c.voice.calls.events(CALL_ID)]
    assert s_placed == a_placed and s_events == a_events
