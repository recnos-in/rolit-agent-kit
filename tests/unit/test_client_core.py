import json

import httpx
import pytest
import respx

from rolit.client import (
    AsyncTransport,
    ChatStreamParser,
    ClientConfig,
    Deadline,
    Kind,
    Request,
    RetryPolicy,
    SyncTransport,
)
from rolit.client.errors import (
    KNOWN_CODES,
    AmbiguousExecutionError,
    AuthenticationError,
    DeadlineExceededError,
    ErrorDetail,
    IncompleteStream,
    RateLimitError,
    RolitAPIError,
    error_from_detail,
)
from rolit.client.redaction import redact_text

BASE = "https://api.test/api/v1"


def cfg():
    return ClientConfig.resolve(
        api_key="rk-secret123",
        base_url=BASE,
        retry=RetryPolicy(max_attempts=3, base_delay=0, max_delay=0),
    )


def err(code, status, retryable=False, headers=None):
    body = {"error": {"message": "m", "code": code, "retryable": retryable}}
    return httpx.Response(status, json=body, headers=headers or {})


def test_missing_key(monkeypatch):
    monkeypatch.delenv("ROLIT_API_KEY", raising=False)
    with pytest.raises(AuthenticationError):
        ClientConfig.resolve()


def test_key_not_in_repr():
    assert "rk-secret123" not in repr(cfg())


@pytest.mark.parametrize("code", sorted(KNOWN_CODES))
def test_every_known_code_maps(code):
    assert type(error_from_detail(ErrorDetail(message="m", code=code))) is not RolitAPIError


def test_unknown_code_never_defaults_retryable():
    e = error_from_detail(ErrorDetail.from_wire({"error": {"message": "x", "code": "new"}}))
    assert type(e) is RolitAPIError and e.retryable is False


def test_redaction():
    out = redact_text("Bearer rk-abc and https://s3/x?sig=SECRET")
    assert "rk-abc" not in out and "SECRET" not in out


# ---- stream (doc 44 §4.1)
def d(delta, finish=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish, "weird": 1}
    return "data: " + json.dumps({"id": "c", "choices": [choice], "extra": 1})


def run(lines):
    p = ChatStreamParser()
    for ln in lines:
        p.feed_line(ln)
    return p


def tc(**fn):
    return {"tool_calls": [{"index": 0, "id": "t1", "function": fn}]}


def test_tool_call_fragments_assemble():
    p = run(
        [
            d({"role": "assistant", "content": ""}),
            d(tc(name="f", arguments='{"a"')),
            d({"tool_calls": [{"index": 0, "function": {"arguments": ":1}"}}]}),
            d({}, "tool_calls"),
            "data: [DONE]",
        ]
    )
    calls = p.finish().completed_tool_calls()
    assert [(c.name, c.arguments) for c in calls] == [("f", {"a": 1})]


def test_whole_tool_call_in_one_event():
    p = run([d(tc(name="f", arguments="{}")), d({}, "tool_calls"), "data: [DONE]"])
    assert len(p.finish().completed_tool_calls()) == 1


def test_partial_tool_args_not_executable():
    p = run([d(tc(name="f", arguments='{"a')), d({}, "tool_calls"), "data: [DONE]"])
    assert p.finish().completed_tool_calls() == []


def test_error_frame_carries_partial_output():
    p = run([d({"content": "Hel"})])
    frame = (
        'data: {"error":{"message":"x","code":"stream_interrupted",'
        '"retryable":true,"http_status":502}}'
    )
    with pytest.raises(IncompleteStream) as ei:
        p.feed_line(frame)
    assert ei.value.text == "Hel" and ei.value.error.retryable is True


def test_eof_without_done_is_incomplete():
    with pytest.raises(IncompleteStream):
        run([d({"content": "hi"})]).finish()


def test_usage_chunk_with_empty_choices():
    p = ChatStreamParser()
    chunks = p.feed_line('data: {"id":"c","choices":[],"usage":{"total_tokens":3}}')
    assert chunks[0].usage == {"total_tokens": 3}


# ---- transport
@respx.mock
def test_read_retries_429_then_succeeds():
    respx.get(f"{BASE}/llm/models").mock(
        side_effect=[
            err("rate_limit_exceeded", 429, headers={"retry-after": "0"}),
            httpx.Response(200, json={"data": []}),
        ]
    )
    with SyncTransport(cfg()) as t:
        assert t.request(Request("GET", "/llm/models")) == {"data": []}


@respx.mock
def test_401_fails_fast_without_retry():
    route = respx.get(f"{BASE}/llm/models").mock(return_value=err("api_key_revoked", 401))
    with SyncTransport(cfg()) as t, pytest.raises(AuthenticationError):
        t.request(Request("GET", "/llm/models"))
    assert route.call_count == 1


@respx.mock
def test_duplicate_paid_write_is_ambiguous_and_not_resent():
    route = respx.post(f"{BASE}/llm/chat/completions").mock(
        return_value=err("duplicate_request", 409)
    )
    req = Request("POST", "/llm/chat/completions", json={}, kind=Kind.PAID_WRITE)
    with SyncTransport(cfg()) as t, pytest.raises(AmbiguousExecutionError) as ei:
        t.request(req)
    assert route.call_count == 1 and ei.value.idempotency_key == req.idempotency_key


@respx.mock
def test_lost_response_on_paid_write_is_ambiguous():
    route = respx.post(f"{BASE}/llm/chat/completions").mock(side_effect=httpx.ReadError("x"))
    with SyncTransport(cfg()) as t, pytest.raises(AmbiguousExecutionError):
        t.request(Request("POST", "/llm/chat/completions", kind=Kind.PAID_WRITE))
    assert route.call_count == 1


@respx.mock
def test_paid_write_retry_reuses_idempotency_key():
    route = respx.post(f"{BASE}/llm/chat/completions").mock(
        side_effect=[
            err("rate_limit_exceeded", 429, retryable=True),
            httpx.Response(200, json={"ok": 1}),
        ]
    )
    with SyncTransport(cfg()) as t:
        t.request(Request("POST", "/llm/chat/completions", kind=Kind.PAID_WRITE))
    keys = {c.request.headers["idempotency-key"] for c in route.calls}
    assert len(keys) == 1 and route.call_count == 2


@respx.mock
def test_unretryable_429_on_write_raises():
    respx.post(f"{BASE}/x").mock(return_value=err("rate_limit_exceeded", 429, retryable=False))
    with SyncTransport(cfg()) as t, pytest.raises(RateLimitError):
        t.request(Request("POST", "/x", kind=Kind.PAID_WRITE))


def test_spent_deadline_raises_before_sending():
    with SyncTransport(cfg()) as t, pytest.raises(DeadlineExceededError):
        t.request(Request("GET", "/x", deadline=Deadline.after(-1)))


@respx.mock
def test_stream_without_done_raises_incomplete():
    body = d({"content": "hi"}) + "\n\n"
    respx.post(f"{BASE}/llm/chat/completions").mock(return_value=httpx.Response(200, text=body))
    with SyncTransport(cfg()) as t, pytest.raises(IncompleteStream) as ei:
        list(t.stream_chat(Request("POST", "/llm/chat/completions", kind=Kind.PAID_WRITE)))
    assert ei.value.text == "hi"


@respx.mock
async def test_async_matches_sync_on_error():
    respx.get(f"{BASE}/llm/models").mock(return_value=err("model_not_found", 404))
    async with AsyncTransport(cfg()) as t:
        with pytest.raises(RolitAPIError) as ei:
            await t.request(Request("GET", "/llm/models"))
    assert type(ei.value).__name__ == "ModelNotFoundError"
