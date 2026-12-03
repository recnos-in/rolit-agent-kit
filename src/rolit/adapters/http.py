"""Generic HTTP connector: any REST ticketing system, or an n8n webhook in front of one.

It declares what the downstream supports, so the runner knows whether an ambiguous write can
be reconciled (`supports_idempotency`, `supports_lookup`). Destinations are explicit: it
never contacts a host that was not listed, and never follows redirects.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from rolit.client.redaction import redact_text
from rolit.durable.journal import ConnectorResult, NotExecuted

# Statuses that prove the downstream refused the write before doing anything.
_REJECTED = {400, 401, 403, 404, 405, 413, 415, 422, 429}


@dataclass(frozen=True, slots=True)
class HttpConnectorConfig:
    name: str
    base_url: str
    allowed_hosts: tuple[str, ...]  # explicit destinations; the base URL's host must be listed
    create_path: str = "/tickets"
    token_env: str | None = None  # NAME of the env var holding the credential, never the value
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    idempotency_header: str | None = "Idempotency-Key"  # None: downstream does not dedupe
    key_field: str = "external_key"  # body field carrying our action key, so lookup can find it
    lookup_path: str | None = "/tickets/by-key/{key}"  # None: downstream cannot be asked
    id_field: str = "id"
    timeout: float = 15.0
    allow_insecure: bool = False  # http:// is for local tests only

    def __post_init__(self) -> None:
        parts = urlsplit(self.base_url)
        if parts.scheme != "https" and not (self.allow_insecure and parts.scheme == "http"):
            raise ValueError("connector base_url must be https")
        if parts.hostname not in self.allowed_hosts:
            raise ValueError(f"host {parts.hostname!r} is not in allowed_hosts")


class HttpConnector:
    def __init__(
        self,
        config: HttpConnectorConfig,
        env: Mapping[str, str] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        import os

        self._c = config
        self._env = env if env is not None else os.environ
        self._http = client or httpx.Client(timeout=config.timeout, follow_redirects=False)
        self.name = config.name
        self.supports_idempotency = config.idempotency_header is not None
        self.supports_lookup = config.lookup_path is not None

    # ---- Connector protocol
    def execute(self, key: str, payload: dict[str, Any]) -> ConnectorResult:
        headers = self._headers()
        if self._c.idempotency_header:
            headers[self._c.idempotency_header] = key
        body = {**payload, self._c.key_field: key}
        try:
            resp = self._http.post(self._url(self._c.create_path), json=body, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise NotExecuted(redact_text(str(exc))) from exc  # never reached the server
        # Anything else that fails here (read timeout, reset, 5xx) may have executed: let it
        # propagate so the journal marks the action ambiguous and reconciles.
        if resp.status_code in _REJECTED:
            raise NotExecuted(f"downstream rejected the write: {resp.status_code}")
        resp.raise_for_status()  # 409, 5xx and redirects raise: ambiguous, never retried here
        return self._result(resp.json())

    def lookup(self, key: str) -> ConnectorResult | None:
        if self._c.lookup_path is None:
            return None
        resp = self._http.get(
            self._url(self._c.lookup_path.format(key=quote(key, safe=""))), headers=self._headers()
        )
        if resp.status_code == 404:
            return None  # authoritative: the effect does not exist
        resp.raise_for_status()  # anything else is not an answer: do not guess
        data = resp.json()
        if isinstance(data, list):
            data = data[0] if data else None
        return self._result(data) if data else None

    # ---- helpers
    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._c.token_env:
            token = self._env.get(self._c.token_env)
            if not token:
                raise NotExecuted(f"environment variable {self._c.token_env} is not set")
            headers[self._c.auth_header] = f"{self._c.auth_scheme} {token}".strip()
        return headers

    def _url(self, path: str) -> str:
        return self._c.base_url.rstrip("/") + "/" + path.lstrip("/")

    def _result(self, data: Any) -> ConnectorResult:
        ext = data.get(self._c.id_field) if isinstance(data, dict) else None
        if ext is None:
            raise ValueError(f"response has no {self._c.id_field!r}: cannot confirm the effect")
        return ConnectorResult(str(ext), {"ticket_id": str(ext)})  # nothing else is retained
