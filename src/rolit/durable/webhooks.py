"""Webhook receiver: verify signature and timestamp, resolve tenant, deduplicate, then apply.

The signing scheme below is isolated in `SignatureScheme` because the backend contract for
signed deliveries (WS1 task 1.7) is not frozen. Swapping the scheme at the freeze changes
one object, not the receiver.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from rolit.durable.store import RunStore
from rolit.memory.types import Scope

NAMESPACE = "webhook"


class WebhookError(Exception):
    """Base class. `status` is the HTTP status the receiving endpoint should return."""

    status = 400


class InvalidSignature(WebhookError):
    status = 401


class StaleTimestamp(WebhookError):
    status = 401


class MalformedWebhook(WebhookError):
    status = 400


class UnknownTenant(WebhookError):
    status = 404


@dataclass(frozen=True, slots=True)
class SignatureScheme:
    """HMAC-SHA256 over `"<timestamp>.<body>"`; header names are configuration."""

    signature_header: str = "rolit-signature"
    timestamp_header: str = "rolit-timestamp"
    event_id_header: str = "rolit-event-id"
    prefix: str = "v1="

    def sign(self, secret: str, timestamp: int, body: bytes) -> str:
        mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
        return self.prefix + mac.hexdigest()

    def signatures(self, header_value: str) -> list[str]:
        """A header may carry several signatures while a secret rotates."""
        return [p.strip() for p in header_value.split(",") if p.strip().startswith(self.prefix)]


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    id: str
    type: str
    timestamp: int
    data: dict[str, Any]


class Outcome(str, Enum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"  # acknowledged, not applied


@dataclass(frozen=True, slots=True)
class WebhookVerifier:
    secrets: Sequence[str]  # current first; keep the previous one during rotation overlap
    tolerance_seconds: float = 300.0
    scheme: SignatureScheme = SignatureScheme()
    clock: Callable[[], float] = time.time

    def verify(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        h = {k.lower(): v for k, v in headers.items()}
        try:
            ts = int(h[self.scheme.timestamp_header])
            sigs = self.scheme.signatures(h[self.scheme.signature_header])
            event_id = h[self.scheme.event_id_header]
        except (KeyError, ValueError) as exc:
            raise MalformedWebhook("missing or invalid signature headers") from exc
        ok = any(
            hmac.compare_digest(self.scheme.sign(secret, ts, body), sig)
            for secret in self.secrets
            for sig in sigs
        )
        if not ok:
            raise InvalidSignature("signature does not match")
        if abs(self.clock() - ts) > self.tolerance_seconds:  # checked after the signature
            raise StaleTimestamp("timestamp outside tolerance")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MalformedWebhook("body is not JSON") from exc
        if not isinstance(payload, dict):
            raise MalformedWebhook("body is not an object")
        data = payload.get("data")
        return WebhookEvent(
            event_id, str(payload.get("type", "")), ts, data if isinstance(data, dict) else {}
        )


@dataclass(slots=True)
class WebhookReceiver:
    """Framework-agnostic: call `handle` from any HTTP endpoint with headers and raw body."""

    verifier: WebhookVerifier
    store: RunStore
    resolve_tenant: Callable[[WebhookEvent], Scope | None]
    apply: Callable[[Scope, WebhookEvent], None]

    def handle(self, headers: Mapping[str, str], body: bytes) -> Outcome:
        event = self.verifier.verify(headers, body)
        scope = self.resolve_tenant(event)  # tenant first: dedup and updates are tenant-scoped
        if scope is None:
            raise UnknownTenant("event does not resolve to a tenant")
        if not self.store.claim_key(scope, NAMESPACE, event.id):
            return Outcome.DUPLICATE
        try:
            self.apply(scope, event)
        except BaseException:
            self.store.release_key(scope, NAMESPACE, event.id)  # let the sender's retry succeed
            raise
        return Outcome.APPLIED
