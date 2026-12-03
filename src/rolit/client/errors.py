"""Error taxonomy (doc 44 §4.2).

Every backend error code maps to exactly one exception class. The mapping is data
(`_CODE_TABLE`), so supporting a new code is a one-line change and never touches the
transport. `retryable` always comes from the wire and is never defaulted to true.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ErrorDetail:
    """Parsed backend error envelope, independent of any exception class."""

    message: str
    code: str | None = None
    type: str | None = None
    param: str | None = None
    retryable: bool = False
    retry_after: float | None = None
    http_status: int | None = None
    request_id: str | None = None

    @classmethod
    def from_wire(
        cls,
        body: object,
        *,
        status: int | None = None,
        request_id: str | None = None,
        retry_after: float | None = None,
    ) -> ErrorDetail:
        """Tolerant parse: unknown keys are ignored, a malformed body still yields a detail."""
        err: Mapping[str, Any] = {}
        if isinstance(body, Mapping):
            inner = body.get("error")
            err = inner if isinstance(inner, Mapping) else body
        message = err.get("message")
        code = err.get("code")
        wire_status = err.get("http_status")
        return cls(
            message=message if isinstance(message, str) else "Unknown error",
            code=code if isinstance(code, str) else None,
            type=err.get("type") if isinstance(err.get("type"), str) else None,
            param=err.get("param") if isinstance(err.get("param"), str) else None,
            # Only an explicit JSON true counts. Absent or malformed means not retryable.
            retryable=err.get("retryable") is True,
            retry_after=retry_after,
            http_status=status
            if status is not None
            else (wire_status if isinstance(wire_status, int) else None),
            request_id=request_id,
        )


class RolitError(Exception):
    """Base class for everything this SDK raises on purpose."""


class RolitAPIError(RolitError):
    """The backend answered with an error envelope."""

    def __init__(self, detail: ErrorDetail) -> None:
        super().__init__(detail.message)
        self.detail = detail

    @property
    def status(self) -> int | None:
        return self.detail.http_status

    @property
    def code(self) -> str | None:
        return self.detail.code

    @property
    def request_id(self) -> str | None:
        return self.detail.request_id

    @property
    def retryable(self) -> bool:
        return self.detail.retryable

    @property
    def retry_after(self) -> float | None:
        return self.detail.retry_after

    def __str__(self) -> str:
        parts = [self.detail.message]
        if self.code:
            parts.append(f"code={self.code}")
        if self.status is not None:
            parts.append(f"status={self.status}")
        if self.request_id:
            parts.append(f"request_id={self.request_id}")
        return " ".join(parts)


class InvalidRequestError(RolitAPIError): ...


class UnsupportedParameterError(RolitAPIError): ...


class AuthenticationError(RolitAPIError): ...


class InsufficientCreditsError(RolitAPIError): ...


class BudgetExhaustedError(RolitAPIError):
    """The key's hard spend cap (`budget_credits` over `budget_period`) cannot fit this request.

    Refused before any provider call, so nothing ran and nothing was charged. Distinct from
    `InsufficientCreditsError`: the account may still have credits. Never retried."""


class PermissionError(RolitAPIError): ...


class ModelNotFoundError(RolitAPIError): ...


class NotFoundError(RolitAPIError): ...


class AmbiguousExecutionError(RolitAPIError):
    """A paid write may or may not have executed. Reconcile; never resend."""

    def __init__(self, detail: ErrorDetail, *, idempotency_key: str | None = None) -> None:
        super().__init__(detail)
        self.idempotency_key = idempotency_key


class IdempotencyConflictError(RolitAPIError): ...


class CallRefusedError(RolitAPIError):
    """Voice policy refused the call before dialing: consent, suppression, calling hours,
    region, caller ID or attestation. Nothing was placed; do not retry unchanged."""


class RequestInProgressError(RolitAPIError): ...


class RateLimitError(RolitAPIError): ...


class ServiceUnavailableError(RolitAPIError): ...


class InternalServerError(RolitAPIError): ...


class DeadlineExceededError(RolitAPIError): ...


class OutputNotReadyError(RolitAPIError): ...


class GenerationFailedError(RolitAPIError): ...


class CapabilityNotEnabledError(RolitError):
    """A local pre-flight check found the key or model lacks a needed capability."""


@dataclass(slots=True)
class IncompleteStream(RolitError):
    """A chat stream ended without ``[DONE]``. Carries everything assembled so far."""

    reason: str
    error: ErrorDetail | None = None
    text: str = ""
    reasoning: str = ""
    tool_call_fragments: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.reason)

    def __str__(self) -> str:
        return f"incomplete stream: {self.reason}"


# code -> exception class. Retry defaults live in retry.py, not here (single responsibility).
_CODE_TABLE: dict[str, type[RolitAPIError]] = {
    "invalid_request": InvalidRequestError,
    "unsupported_parameter": InvalidRequestError,
    "reasoning_effort_unsupported": UnsupportedParameterError,
    "invalid_api_key": AuthenticationError,
    "api_key_revoked": AuthenticationError,
    "api_key_expired": AuthenticationError,
    "missing_api_key": AuthenticationError,
    "insufficient_credits": InsufficientCreditsError,
    "key_budget_exhausted": BudgetExhaustedError,
    "model_not_allowed": PermissionError,
    "scope_not_allowed": PermissionError,
    "account_inactive": PermissionError,
    "model_not_found": ModelNotFoundError,
    "duplicate_request": AmbiguousExecutionError,
    "idempotency_conflict": IdempotencyConflictError,
    "request_in_progress": RequestInProgressError,
    "rate_limit_exceeded": RateLimitError,
    "provider_rate_limited": RateLimitError,
    "gateway_overloaded": ServiceUnavailableError,
    "provider_unavailable": ServiceUnavailableError,
    "idempotency_unavailable": ServiceUnavailableError,
    "internal_error": InternalServerError,
    "deadline_exceeded": DeadlineExceededError,
    "generation_output_unavailable": OutputNotReadyError,
    "generation_failed": GenerationFailedError,
    "not_found": NotFoundError,
    # Voice routes (`/voice/**`) use their own codes in the same `error` object.
    "unauthorized": AuthenticationError,
    "forbidden": PermissionError,
    "not_entitled": PermissionError,
    "voice_disabled": PermissionError,
    "number_invalid": InvalidRequestError,
    "spec_changed": IdempotencyConflictError,
    "rate_limited": RateLimitError,
    "voice_cap_reached": RateLimitError,
    "consent_required": CallRefusedError,
    "number_blocked": CallRefusedError,
    "outside_calling_hours": CallRefusedError,
    "region_unsupported": CallRefusedError,
    "caller_id_not_allowed": CallRefusedError,
    "attestation_required": CallRefusedError,
}

KNOWN_CODES: frozenset[str] = frozenset(_CODE_TABLE)


def error_from_detail(detail: ErrorDetail, *, idempotency_key: str | None = None) -> RolitAPIError:
    """Map a parsed envelope to its exception. Unknown codes become `RolitAPIError`."""
    cls = _CODE_TABLE.get(detail.code or "", RolitAPIError)
    if cls is AmbiguousExecutionError:
        return AmbiguousExecutionError(detail, idempotency_key=idempotency_key)
    return cls(detail)
