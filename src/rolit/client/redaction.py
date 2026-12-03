"""Credential hygiene: keys and signed URLs never reach logs, errors or traces."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit, urlunsplit

_KEY = re.compile(r"\brk-[A-Za-z0-9_\-]+")
_BEARER = re.compile(r"(?i)(bearer\s+)[^\s\"']+")
_URL = re.compile(r"https?://[^\s\"'<>]+")
REDACTED = "[redacted]"


def redact_url(url: str) -> str:
    """Drop query and fragment: signed URLs carry their secret there."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def redact_text(text: str) -> str:
    text = _BEARER.sub(lambda m: m.group(1) + REDACTED, text)
    text = _KEY.sub(REDACTED, text)
    return _URL.sub(lambda m: redact_url(m.group(0)), text)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    return {k: (REDACTED if k.lower() == "authorization" else v) for k, v in headers.items()}


class RedactingFilter(logging.Filter):
    """Attach to the `rolit` logger so third-party handlers cannot leak secrets."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = None
        return True


def redact_value(value: object) -> object:
    """Recursively redact strings in a JSON-like structure (event payloads)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(v) for v in value]
    return value
