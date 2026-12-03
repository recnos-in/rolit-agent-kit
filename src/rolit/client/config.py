"""Client configuration. Resolves key and base URL; never performs I/O."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from rolit import __version__
from rolit.client.errors import AuthenticationError, ErrorDetail
from rolit.client.retry import RetryPolicy

DEFAULT_BASE_URL = "https://api.rolit.ai/api/v1"  # TODO(0.1): confirm against staging ingress
DEFAULT_CONCURRENCY = 4


@dataclass(frozen=True, slots=True)
class ClientConfig:
    api_key: str = field(repr=False)  # repr=False: the key must never print
    base_url: str = DEFAULT_BASE_URL
    timeout: float = 60.0
    concurrency: int = DEFAULT_CONCURRENCY
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    user_agent: str = f"rolit-agent-kit/{__version__}"

    @classmethod
    def resolve(
        cls,
        api_key: str | None = None,
        base_url: str | None = None,
        **overrides: object,
    ) -> ClientConfig:
        key = api_key or os.environ.get("ROLIT_API_KEY")
        if not key:
            # Raised before any network call (spec: Missing key).
            raise AuthenticationError(
                ErrorDetail(
                    message="No API key: pass api_key= or set ROLIT_API_KEY",
                    code="missing_api_key",
                )
            )
        url = (base_url or os.environ.get("ROLIT_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        return cls(api_key=key, base_url=url, **overrides)  # type: ignore[arg-type]

    def headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers
