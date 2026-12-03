"""Per-key concurrency limiter that queues within the caller deadline."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

from rolit.client.deadline import Deadline
from rolit.client.errors import DeadlineExceededError, ErrorDetail


def _timeout(deadline: Deadline) -> float | None:
    deadline.check()
    return deadline.remaining()


def _expired() -> DeadlineExceededError:
    return DeadlineExceededError(
        ErrorDetail(
            message="Deadline exhausted waiting for a concurrency slot", code="deadline_exceeded"
        )
    )


class ConcurrencyLimiter:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self._sem = threading.BoundedSemaphore(limit)

    @contextmanager
    def slot(self, deadline: Deadline) -> Iterator[None]:
        if not self._sem.acquire(timeout=_timeout(deadline)):
            raise _expired()
        try:
            yield
        finally:
            self._sem.release()


class AsyncConcurrencyLimiter:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self._sem = asyncio.Semaphore(limit)

    @asynccontextmanager
    async def slot(self, deadline: Deadline) -> AsyncIterator[None]:
        try:
            await asyncio.wait_for(self._sem.acquire(), _timeout(deadline))
        except TimeoutError:
            raise _expired() from None
        try:
            yield
        finally:
            self._sem.release()
