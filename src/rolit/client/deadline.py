"""Monotonic caller deadline shared by every retry and wait."""

from __future__ import annotations

import time
from dataclasses import dataclass

from rolit.client.errors import DeadlineExceededError, ErrorDetail


@dataclass(frozen=True, slots=True)
class Deadline:
    expires_at: float | None  # monotonic seconds; None means unbounded

    @classmethod
    def after(cls, seconds: float | None) -> Deadline:
        return cls(None if seconds is None else time.monotonic() + seconds)

    def remaining(self) -> float | None:
        return None if self.expires_at is None else self.expires_at - time.monotonic()

    def fits(self, delay: float) -> bool:
        rem = self.remaining()
        return rem is None or delay < rem

    def check(self) -> None:
        """Raise before sending if already exhausted (spec: no request on a spent deadline)."""
        rem = self.remaining()
        if rem is not None and rem <= 0:
            raise self.exceeded()

    @staticmethod
    def exceeded() -> DeadlineExceededError:
        return DeadlineExceededError(
            ErrorDetail(message="Caller deadline exhausted", code="deadline_exceeded")
        )
