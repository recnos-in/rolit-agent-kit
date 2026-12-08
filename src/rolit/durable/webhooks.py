"""Webhook receiver: verify signature and timestamp, resolve tenant, deduplicate, then apply.

The signing scheme matches the backend's signed deliveries (WS1 task 1.7, `WebhookSigner`
and `WebhookDeliveryWorker` in `Rolit-Backend`): Standard Webhooks headers and HMAC. It is
isolated in `SignatureScheme` so a scheme change touches one object, not the receiver.
"""

from __future__ import annotations

import base64
import binascii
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


SECRET_PREFIX = "whsec_"


def _secret_key(secret: str) -> bytes:
    """`whsec_<base64>` as issued by the backend; the HMAC key is the decoded bytes."""
    raw = secret.removeprefix(SECRET_PREFIX)
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("webhook secret must be whsec_<base64>") from exc


@dataclass(frozen=True, slots=True)
class SignatureScheme:
    """Standard Webhooks (standardwebhooks.com), as the backend's `WebhookSigner` signs:
    `webhook-signature: v1,<base64 HMAC-SHA256(key, "<id>.<timestamp>.<body>")>`, one
    space-separated entry per active secret while a secret rotates."""

    signature_header: str = "webhook-signature"
    timestamp_header: str = "webhook-timestamp"
    event_id_header: str = "webhook-id"
    version: str = "v1"

    def sign(self, secret: str, event_id: str, timestamp: int, body: bytes) -> str:
        signed = f"{event_id}.{timestamp}.".encode() + body
        mac = hmac.new(_secret_key(secret), signed, hashlib.sha256).digest()
        return f"{self.version},{base64.b64encode(mac).decode()}"

    def signatures(self, header_value: str) -> list[str]:
        """Every `v1,<sig>` entry; entries of other versions are ignored."""
        return [p for p in header_value.split() if p.startswith(self.version + ",")]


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
            hmac.compare_digest(self.scheme.sign(secret, event_id, ts, body), sig)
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
