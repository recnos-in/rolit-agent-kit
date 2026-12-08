import json

import httpx
import pytest
import respx

from rolit.client import AsyncRolit, RetryPolicy, Rolit
from rolit.client.errors import (
    AmbiguousExecutionError,
    CapabilityNotEnabledError,
    DeadlineExceededError,
    GenerationFailedError,
    IdempotencyConflictError,
    IncompleteStream,
    InvalidRequestError,
)
from rolit.client.errors import (
    PermissionError as RolitPermissionError,
)
from rolit.modal import Capabilities, Document, Evidence, Image, Locator, Text

BASE = "https://api.test/api/v1"
FAST = RetryPolicy(max_attempts=3, base_delay=0, max_delay=0)

JUDGE_OK = {
    "model": "m",
    "results": [
        {
            "id": "r1",
            "status": "ok",
            "answers": {"q": {"status": "ok", "choice": "a", "new_field": 1}},
        }
    ],
    "usage": {"credits": 2},
    "replayed": True,
    "future_key": "x",
}


def sync_client(**kw):
    return Rolit("rk-test", base_url=BASE, retry=FAST, **kw)


def async_client(**kw):
    return AsyncRolit("rk-test", base_url=BASE, retry=FAST, **kw)


def error(code, status):
    return httpx.Response(status, json={"error": {"message": "m", "code": code}})


# ---- parity (2.7): one recorded response, both clients, equal results and exceptions
SCENARIOS = {
    "ok": httpx.Response(200, json=JUDGE_OK),
    "conflict": error("idempotency_conflict", 409),
    "forbidden": error("scope_not_allowed", 403),
}
CALL = {
    "questions": {"q": {"type": "choice"}},
    "rows": [{"id": "r1", "state": "x"}],
    "run_id": "run-1",
}


@pytest.mark.parametrize("name", SCENARIOS)
@respx.mock
async def test_sync_async_parity(name):
    respx.post(f"{BASE}/llm/decisions/judge").mock(return_value=SCENARIOS[name])

    def outcome(fn):
        try:
            return ("ok", fn())
        except Exception as e:  # noqa: BLE001
            return ("err", type(e), e.code)

    with sync_client() as c:
        s = outcome(lambda: c.decisions.judge(**CALL))
    async with async_client() as c:
        try:
            a = ("ok", await c.decisions.judge(**CALL))
        except Exception as e:  # noqa: BLE001
            a = ("err", type(e), e.code)
    assert s == a


@respx.mock
def test_judge_tolerates_unknown_fields_and_replay_flag():
    respx.post(f"{BASE}/llm/decisions/judge").mock(return_value=httpx.Response(200, json=JUDGE_OK))
    with sync_client() as c:
        r = c.decisions.judge(**CALL)
    assert r.replayed and r.results[0].answers["q"].choice == "a"


@respx.mock
def test_judge_retries_lost_response_with_same_run_id_and_no_ambiguity():
    route = respx.post(f"{BASE}/llm/decisions/judge").mock(
        side_effect=[httpx.ReadError("x"), httpx.Response(200, json=JUDGE_OK)]
    )
    with sync_client() as c:
        c.decisions.judge(**CALL)
    bodies = {c.request.content for c in route.calls}
    assert route.call_count == 2 and len(bodies) == 1
    assert "idempotency-key" not in route.calls[0].request.headers  # run_id is the key


@respx.mock
def test_same_run_id_different_payload_conflict():
    respx.post(f"{BASE}/llm/decisions/judge").mock(return_value=error("idempotency_conflict", 409))
    with sync_client() as c, pytest.raises(IdempotencyConflictError):
        c.decisions.judge(**CALL)


# ---- chat
@respx.mock
def test_chat_create_sends_idempotency_key_and_serializes_parts():
    route = respx.post(f"{BASE}/llm/chat/completions").mock(
        return_value=httpx.Response(
            200, json={"id": "1", "choices": [{"message": {"role": "assistant", "content": "hi"}}]}
        )
    )
    msg = [{"role": "user", "content": [Text("look"), Image.from_bytes(b"\x89PNG", "image/png")]}]
    with sync_client() as c:
        out = c.chat.create(model="m", messages=msg)
    sent = json.loads(route.calls[0].request.content)
    assert out.text == "hi" and "idempotency-key" in route.calls[0].request.headers
    assert sent["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )


@respx.mock
async def test_async_chat_stream_requires_done():
    chunk = json.dumps({"id": "c", "choices": [{"index": 0, "delta": {"content": "a"}}]})
    respx.post(f"{BASE}/llm/chat/completions").mock(
        return_value=httpx.Response(200, text=f"data: {chunk}\n\n")
    )
    async with async_client() as c:
        with pytest.raises(IncompleteStream) as ei:
            async for _ in c.chat.stream(model="m", messages=[{"role": "user", "content": "x"}]):
                pass
    assert ei.value.text == "a"


def test_media_denied_before_any_network_call():
    c = Rolit("rk-test", base_url=BASE, capabilities=Capabilities(media_allowed=False))
    msg = [{"role": "user", "content": [Image.from_bytes(b"x", "image/png")]}]
    with pytest.raises(CapabilityNotEnabledError):  # no respx mock: would fail if it sent
        c.chat.create(model="m", messages=msg)


def test_oversized_input_rejected_before_request():
    c = Rolit("rk-test", base_url=BASE, capabilities=Capabilities(max_bytes=3))
    with pytest.raises(InvalidRequestError):
        c.extractions.extract(Document.from_bytes(b"12345", "application/pdf"))


# ---- extractions + evidence
@respx.mock
def test_extraction_has_no_locator():
    respx.post(f"{BASE}/llm/extractions").mock(
        return_value=httpx.Response(
            200, json={"id": "extr_1", "kind": "audio", "text": "hello", "mime_type": "audio/wav"}
        )
    )
    from rolit.modal import Audio

    with sync_client() as c:
        out = c.extractions.extract(Audio.from_bytes(b"RIFF", "audio/wav"))
    ev = Evidence(
        "art-1", "sha256:ab", Locator.from_extraction_route(), "audio", out.text, "extract"
    )
    assert ev.locator.reason == "extraction_route_has_no_locators"
    assert "art-1" in ev.render() and "unavailable" in ev.render()


# ---- generations
GEN = {"id": "img_1", "status": "running"}
DONE = {
    "id": "img_1",
    "status": "succeeded",
    "output": {"url": "https://s/x?sig=S", "artifact_ids": ["a"]},
}


@respx.mock
def test_wait_polls_until_succeeded(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    respx.get(f"{BASE}/llm/generations/img_1").mock(
        side_effect=[httpx.Response(200, json=GEN), httpx.Response(200, json=DONE)]
    )
    with sync_client() as c:
        assert c.generations.wait("img_1").output.artifact_ids == ["a"]


@respx.mock
def test_wait_raises_on_failed_job():
    respx.get(f"{BASE}/llm/generations/img_1").mock(
        return_value=httpx.Response(
            200, json={"id": "img_1", "status": "failed", "error": {"message": "bad"}}
        )
    )
    with sync_client() as c, pytest.raises(GenerationFailedError):
        c.generations.wait("img_1")


@respx.mock
def test_output_not_ready_503_is_refetched_not_resubmitted():
    submit = respx.post(f"{BASE}/llm/generations")
    respx.get(f"{BASE}/llm/generations/img_1").mock(
        side_effect=[
            httpx.Response(
                503,
                json={
                    "error": {
                        "message": "m",
                        "code": "generation_output_unavailable",
                        "retryable": True,
                    }
                },
            ),
            httpx.Response(200, json=DONE),
        ]
    )
    with sync_client() as c:
        assert c.generations.get("img_1").status == "succeeded"
    assert submit.call_count == 0


@respx.mock
def test_wait_deadline():
    respx.get(f"{BASE}/llm/generations/img_1").mock(return_value=httpx.Response(200, json=GEN))
    with sync_client() as c, pytest.raises(DeadlineExceededError):
        c.generations.wait("img_1", timeout=0.01)


@respx.mock
def test_restricted_key_maps_scope_not_allowed():
    respx.post(f"{BASE}/llm/generations").mock(return_value=error("scope_not_allowed", 403))
    with sync_client() as c, pytest.raises(RolitPermissionError) as ei:
        c.generations.submit({"type": "image", "prompt": "x"})
    assert ei.value.code == "scope_not_allowed"


@respx.mock
def test_paid_write_ambiguity_via_client():
    respx.post(f"{BASE}/llm/generations").mock(return_value=error("duplicate_request", 409))
    with sync_client() as c, pytest.raises(AmbiguousExecutionError):
        c.generations.submit({"type": "image", "prompt": "x"})


def test_locator_page_span():
    loc = Locator.page_span(2, 10, 20)
    assert loc.page == 2 and loc.char_span == (10, 20)


# ---- spend caps (8.2) and limits discovery (WS1 1.10)
LIMITS = {
    "object": "llm.limits",
    "plan": "pro",
    "requests_per_minute": 60,
    "capabilities": {
        "chat": {
            "eligible": True,
            "max_input_bytes": 1000,
            "accepted_mime_types": ["image/png"],
            "bounds": {"max_messages": 200},
            "future": 1,
        },
        "voice": {"eligible": False, "bounds": {"max_call_seconds": 600}},
    },
}


@respx.mock
def test_budget_exhausted_is_distinct_and_never_retried():
    from rolit.client.errors import BudgetExhaustedError, InsufficientCreditsError

    body = {"error": {"message": "m", "code": "key_budget_exhausted", "retryable": False}}
    route = respx.post(f"{BASE}/llm/chat/completions").mock(
        return_value=httpx.Response(402, json=body)
    )
    with sync_client() as c, pytest.raises(BudgetExhaustedError) as ei:
        c.chat.create(model="m", messages=[{"role": "user", "content": "hi"}])
    assert route.call_count == 1 and not isinstance(ei.value, InsufficientCreditsError)


@respx.mock
async def test_limits_parse_and_parity():
    respx.get(f"{BASE}/llm/limits").mock(return_value=httpx.Response(200, json=LIMITS))
    with sync_client() as c:
        s = c.limits.get()
    async with async_client() as c:
        a = await c.limits.get()
    assert s == a
    assert s.held == {"chat", "voice"} and s.eligible == {"chat"}
    assert s.capabilities["chat"].bounds["max_messages"] == 200
    assert s.capabilities["voice"].max_input_bytes is None  # not published, not unlimited


# ---- paid request replay (WS1 1.6)
CHAT = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
COMPLETION = {"id": "c1", "choices": [{"message": {"role": "assistant", "content": "ok"}}]}


@respx.mock
def test_lost_response_recovers_the_stored_result_with_the_same_key():
    route = respx.post(f"{BASE}/llm/chat/completions").mock(
        side_effect=[
            httpx.ReadError("lost"),
            httpx.Response(200, json=COMPLETION, headers={"Idempotent-Replayed": "true"}),
        ]
    )
    with sync_client() as c:
        with pytest.raises(AmbiguousExecutionError) as ei:
            c.chat.create(**CHAT)
        assert route.call_count == 1  # never resent automatically
        again = c.chat.create(**CHAT, idempotency_key=ei.value.idempotency_key)
    assert again.replayed and again.text == "ok"
    assert len({r.request.headers["idempotency-key"] for r in route.calls}) == 1
    assert len({r.request.content for r in route.calls}) == 1


@respx.mock
def test_fresh_response_is_not_marked_replayed():
    respx.post(f"{BASE}/llm/chat/completions").mock(
        return_value=httpx.Response(200, json=COMPLETION)
    )
    with sync_client() as c:
        assert c.chat.create(**CHAT).replayed is False


@respx.mock
def test_request_in_progress_waits_and_collects_with_the_same_key():
    busy = {"error": {"message": "m", "code": "request_in_progress", "retryable": True}}
    route = respx.post(f"{BASE}/llm/extractions").mock(
        side_effect=[
            httpx.Response(409, json=busy, headers={"Retry-After": "0"}),
            httpx.Response(200, json={"text": "t"}, headers={"Idempotent-Replayed": "true"}),
        ]
    )
    with sync_client() as c:
        out = c.extractions.extract(Document.from_bytes(b"x", "text/plain"))
    assert out.replayed and route.call_count == 2
    assert len({r.request.headers["idempotency-key"] for r in route.calls}) == 1


@respx.mock
def test_unconfirmed_claim_fails_closed_without_retry():
    from rolit.client.errors import ServiceUnavailableError

    body = {"error": {"message": "m", "code": "idempotency_unavailable", "retryable": True}}
    route = respx.post(f"{BASE}/llm/generations").mock(
        return_value=httpx.Response(503, json=body, headers={"Retry-After": "0"})
    )
    with sync_client() as c, pytest.raises(ServiceUnavailableError):
        c.generations.submit({"type": "image", "prompt": "p"})
    assert route.call_count == 1
