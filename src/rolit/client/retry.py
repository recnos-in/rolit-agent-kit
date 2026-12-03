"""Retry decisions as a strategy, separate from I/O (sync and async share it)."""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum

from rolit.client.deadline import Deadline
from rolit.client.errors import (
    AmbiguousExecutionError,
    AuthenticationError,
    DeadlineExceededError,
    IdempotencyConflictError,
    RateLimitError,
    RequestInProgressError,
    RolitAPIError,
    ServiceUnavailableError,
)


class Verdict(Enum):
    RETRY = "retry"
    RAISE = "raise"


class Kind(Enum):
    READ = "read"
    PAID_WRITE = "paid_write"
    # Replayed server-side by a caller-visible key (decisions `run_id`): safe to resend verbatim.
    KEYED_WRITE = "keyed_write"


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0

    def backoff(self, attempt: int) -> float:
        """Bounded exponential backoff with full jitter."""
        return random.uniform(0, min(self.max_delay, self.base_delay * 2**attempt))

    def decide(
        self, error: RolitAPIError, kind: Kind, attempt: int, deadline: Deadline
    ) -> tuple[Verdict, float]:
        """Return the verdict and the delay to wait before retrying."""
        if attempt + 1 >= self.max_attempts or not self._eligible(error, kind):
            return Verdict.RAISE, 0.0
        delay = error.retry_after if error.retry_after is not None else self.backoff(attempt)
        if not deadline.fits(delay):
            return Verdict.RAISE, 0.0
        return Verdict.RETRY, delay

    @staticmethod
    def _eligible(error: RolitAPIError, kind: Kind) -> bool:
        # Never retry: 401 (per-IP auth budget), ambiguity, conflicts, spent deadlines.
        if isinstance(
            error,
            AuthenticationError
            | AmbiguousExecutionError
            | IdempotencyConflictError
            | DeadlineExceededError,
        ):
            return False
        if isinstance(error, RequestInProgressError):
            return True  # original attempt still running; wait out retry_after
        if kind is Kind.PAID_WRITE:
            # A 429 proves rejection before execution only when the backend says it is safe.
            return isinstance(error, RateLimitError) and error.retryable
        if isinstance(error, RateLimitError | ServiceUnavailableError):
            return True
        return error.retryable
