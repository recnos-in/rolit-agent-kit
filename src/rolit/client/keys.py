"""Read-only key metadata for operators (`GET /llm-api-keys`).

Key management is authenticated with a signed-in session token, not an `rk-` key (the backend
accepts `rk-` keys only on `/llm/**` and `/voice/**`). This module only lists keys: it never
creates, patches or revokes them, and it never models the one-time `key` secret returned at
creation, so a key can never be read back through it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from rolit.client.config import DEFAULT_BASE_URL, ClientConfig
from rolit.client.transport import Request, SyncTransport


class KeyBudget(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    limit_credits: int | None = None
    period: str | None = None
    spent_credits: int | None = None
    remaining_credits: int | None = None
    resets_at: datetime | None = None


class ApiKeyInfo(BaseModel):
    """Key metadata. `extra="ignore"` so a plaintext `key` field can never be retained."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str
    name: str | None = None
    workspace_id: str | None = None
    service_identity_id: str | None = None
    key_prefix: str | None = None
    allowed_models: list[str] = Field(default_factory=list)
    allowed_capabilities: list[str] = Field(default_factory=list)
    rate_limit_per_minute: int | None = None
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime | None = None
    budget: KeyBudget | None = None

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(c.lower() for c in self.allowed_capabilities)

    def active(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        return self.revoked_at is None and (self.expires_at is None or self.expires_at > now)

    def matches(self, ref: str) -> bool:
        """`ref` is a key ID or a key prefix (what the dashboard shows)."""
        return ref == self.id or (self.key_prefix is not None and ref == self.key_prefix)

    def is_key(self, secret: str) -> bool:
        """Whether `secret` is this key, compared locally by prefix; the secret is not sent."""
        return bool(self.key_prefix) and secret.startswith(self.key_prefix or "")


def _unwrap(body: Any) -> Any:
    if isinstance(body, dict) and "data" in body and "success" in body:
        return body["data"]
    return body


class KeyAdmin:
    """Lists personal keys, or a workspace's keys when `workspace_id` is given."""

    def __init__(
        self,
        session_token: str,
        *,
        base_url: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._transport = SyncTransport(
            ClientConfig(api_key=session_token, base_url=url), http_client
        )

    def list(self, *, workspace_id: str | None = None) -> list[ApiKeyInfo]:
        path = f"/workspaces/{workspace_id}/llm-api-keys" if workspace_id else "/llm-api-keys"
        body = _unwrap(self._transport.request(Request("GET", path)))
        rows = body if isinstance(body, list) else []
        return [ApiKeyInfo.model_validate(r) for r in rows if isinstance(r, dict)]

    def close(self) -> None:
        self._transport.close()
