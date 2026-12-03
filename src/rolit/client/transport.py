"""HTTP transports. Sync and async share `_Exchange` (sans-IO) so behavior cannot diverge."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Self

import httpx

from rolit.client.config import ClientConfig
from rolit.client.deadline import Deadline
from rolit.client.errors import (
    AmbiguousExecutionError,
    ErrorDetail,
    RolitAPIError,
    error_from_detail,
)
from rolit.client.limiter import AsyncConcurrencyLimiter, ConcurrencyLimiter
from rolit.client.redaction import redact_headers, redact_url
from rolit.client.retry import Kind, RetryPolicy, Verdict
from rolit.client.stream import ChatChunk, ChatStreamParser

log = logging.getLogger("rolit.client")

# Raised before a request is sent: provably not executed, safe to retry even for writes.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


@dataclass(slots=True)
class Request:
    method: str
    path: str
    json: Any = None
    params: Mapping[str, Any] | None = None
    kind: Kind = Kind.READ
    idempotency_key: str | None = None
    deadline: Deadline = field(default_factory=lambda: Deadline(None))

    def __post_init__(self) -> None:
        # Every paid write carries an Idempotency-Key, reused across retries.
        if self.kind is Kind.PAID_WRITE and self.idempotency_key is None:
            self.idempotency_key = f"idem-{uuid.uuid4()}"


def _retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after")
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


REPLAY_HEADER = "idempotent-replayed"


def _body(resp: httpx.Response) -> Any:
    """Success body. A stored response replayed for a repeated Idempotency-Key is marked
    `replayed: true` so callers can tell no new work ran and nothing was charged again."""
    body = resp.json() if resp.content else None
    if isinstance(body, dict) and resp.headers.get(REPLAY_HEADER, "").lower() == "true":
        body = {**body, "replayed": True}
    return body


class _Exchange:
    """Pure decisions: build error from a response, decide retry, shape ambiguity."""

    def __init__(self, config: ClientConfig) -> None:
        self.config = config
        self.policy: RetryPolicy = config.retry

    def error_for(self, req: Request, resp: httpx.Response) -> RolitAPIError:
        try:
            body: object = resp.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        detail = ErrorDetail.from_wire(
            body,
            status=resp.status_code,
            request_id=resp.headers.get("x-request-id"),
            retry_after=_retry_after(resp.headers),
        )
        return error_from_detail(detail, idempotency_key=req.idempotency_key)

    def ambiguous(self, req: Request, exc: Exception) -> AmbiguousExecutionError:
        detail = ErrorDetail(
            message=f"Connection failed after a paid write was sent ({type(exc).__name__}). "
            "Reconcile before sending new work.",
            code="duplicate_request",
        )
        return AmbiguousExecutionError(detail, idempotency_key=req.idempotency_key)

    def can_retry_transport(self, req: Request, exc: Exception) -> bool:
        if req.kind is not Kind.PAID_WRITE:
            return isinstance(exc, httpx.TransportError)
        return isinstance(exc, _NOT_SENT)

    def log_request(self, req: Request) -> None:
        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "request %s %s headers=%s",
                req.method,
                redact_url(req.path),
                redact_headers(self.config.headers(req.idempotency_key)),
            )


class SyncTransport:
    def __init__(self, config: ClientConfig, client: httpx.Client | None = None) -> None:
        self._x = _Exchange(config)
        self._http = client or httpx.Client(base_url=config.base_url, timeout=config.timeout)
        self._limiter = ConcurrencyLimiter(config.concurrency)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def request(self, req: Request) -> Any:
        attempt = 0
        while True:
            req.deadline.check()
            self._x.log_request(req)
            try:
                with self._limiter.slot(req.deadline):
                    resp = self._http.request(
                        req.method,
                        req.path,
                        json=req.json,
                        params=req.params,
                        headers=self._x.config.headers(req.idempotency_key),
                        timeout=self._timeout(req),
                    )
            except httpx.TransportError as exc:
                if (
                    self._x.can_retry_transport(req, exc)
                    and attempt + 1 < self._x.policy.max_attempts
                ):
                    delay = self._x.policy.backoff(attempt)
                    if req.deadline.fits(delay):
                        time.sleep(delay)
                        attempt += 1
                        continue
                if req.kind is Kind.PAID_WRITE and not isinstance(exc, _NOT_SENT):
                    raise self._x.ambiguous(req, exc) from exc
                raise
            if resp.is_success:
                return _body(resp)
            error = self._x.error_for(req, resp)
            verdict, delay = self._x.policy.decide(error, req.kind, attempt, req.deadline)
            if verdict is Verdict.RAISE:
                raise error
            time.sleep(delay)
            attempt += 1

    def stream_lines(self, req: Request) -> Iterator[str]:
        """Yield raw lines of a streamed read (NDJSON). Transport errors propagate as-is so the
        caller can resume from its own cursor."""
        req.deadline.check()
        with (
            self._limiter.slot(req.deadline),
            self._http.stream(
                req.method,
                req.path,
                params=req.params,
                headers=self._x.config.headers(req.idempotency_key),
                timeout=self._timeout(req),
            ) as resp,
        ):
            if not resp.is_success:
                resp.read()
                raise self._x.error_for(req, resp)
            yield from resp.iter_lines()

    def stream_chat(self, req: Request) -> Iterator[ChatChunk]:
        """Yield chunks; raises `IncompleteStream` unless `[DONE]` arrives."""
        req.deadline.check()
        parser = ChatStreamParser()
        headers = {**self._x.config.headers(req.idempotency_key), "Accept": "text/event-stream"}
        try:
            with (
                self._limiter.slot(req.deadline),
                self._http.stream(
                    req.method, req.path, json=req.json, headers=headers, timeout=self._timeout(req)
                ) as resp,
            ):
                if not resp.is_success:
                    resp.read()
                    raise self._x.error_for(req, resp)
                for line in resp.iter_lines():
                    yield from parser.feed_line(line)
        except httpx.TransportError as exc:
            raise parser.incomplete(f"transport:{type(exc).__name__}") from exc
        parser.finish()

    def _timeout(self, req: Request) -> float | None:
        rem = req.deadline.remaining()
        base = self._x.config.timeout
        return base if rem is None else max(0.001, min(base, rem))


class AsyncTransport:
    def __init__(self, config: ClientConfig, client: httpx.AsyncClient | None = None) -> None:
        self._x = _Exchange(config)
        self._http = client or httpx.AsyncClient(base_url=config.base_url, timeout=config.timeout)
        self._limiter = AsyncConcurrencyLimiter(config.concurrency)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def request(self, req: Request) -> Any:
        attempt = 0
        while True:
            req.deadline.check()
            self._x.log_request(req)
            try:
                async with self._limiter.slot(req.deadline):
                    resp = await self._http.request(
                        req.method,
                        req.path,
                        json=req.json,
                        params=req.params,
                        headers=self._x.config.headers(req.idempotency_key),
                        timeout=self._timeout(req),
                    )
            except httpx.TransportError as exc:
                if (
                    self._x.can_retry_transport(req, exc)
                    and attempt + 1 < self._x.policy.max_attempts
                ):
                    delay = self._x.policy.backoff(attempt)
                    if req.deadline.fits(delay):
                        await asyncio.sleep(delay)
                        attempt += 1
                        continue
                if req.kind is Kind.PAID_WRITE and not isinstance(exc, _NOT_SENT):
                    raise self._x.ambiguous(req, exc) from exc
                raise
            if resp.is_success:
                return _body(resp)
            error = self._x.error_for(req, resp)
            verdict, delay = self._x.policy.decide(error, req.kind, attempt, req.deadline)
            if verdict is Verdict.RAISE:
                raise error
            await asyncio.sleep(delay)
            attempt += 1

    async def stream_lines(self, req: Request) -> AsyncIterator[str]:
        req.deadline.check()
        async with (
            self._limiter.slot(req.deadline),
            self._http.stream(
                req.method,
                req.path,
                params=req.params,
                headers=self._x.config.headers(req.idempotency_key),
                timeout=self._timeout(req),
            ) as resp,
        ):
            if not resp.is_success:
                await resp.aread()
                raise self._x.error_for(req, resp)
            async for line in resp.aiter_lines():
                yield line

    async def stream_chat(self, req: Request) -> AsyncIterator[ChatChunk]:
        req.deadline.check()
        parser = ChatStreamParser()
        headers = {**self._x.config.headers(req.idempotency_key), "Accept": "text/event-stream"}
        try:
            async with (
                self._limiter.slot(req.deadline),
                self._http.stream(
                    req.method, req.path, json=req.json, headers=headers, timeout=self._timeout(req)
                ) as resp,
            ):
                if not resp.is_success:
                    await resp.aread()
                    raise self._x.error_for(req, resp)
                async for line in resp.aiter_lines():
                    for chunk in parser.feed_line(line):
                        yield chunk
        except httpx.TransportError as exc:
            raise parser.incomplete(f"transport:{type(exc).__name__}") from exc
        parser.finish()

    def _timeout(self, req: Request) -> float | None:
        rem = req.deadline.remaining()
        base = self._x.config.timeout
        return base if rem is None else max(0.001, min(base, rem))
