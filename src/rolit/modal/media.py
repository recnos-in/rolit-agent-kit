"""Multimodal input types. Immutable, hashable by digest, serialized capability-aware."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Self

from rolit.client.errors import CapabilityNotEnabledError, ErrorDetail, InvalidRequestError

if TYPE_CHECKING:
    from rolit.modal.local import ParsedDocument


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What the key and model can accept, from runtime discovery (never hardcoded)."""

    media_allowed: bool = True
    max_bytes: int | None = None
    restriction: str = "model-restricted keys cannot send media"
    # Key capabilities from `GET /llm/limits`. `None` means unknown: the server decides.
    held: frozenset[str] | None = None

    def require(self, capability: str) -> None:
        """Fail at the call site, before any request, when the key provably lacks it."""
        if self.held is not None and capability not in self.held:
            raise CapabilityNotEnabledError(
                f"the key lacks the {capability!r} capability; create a key that lists it"
            )


class Part:
    """Base for anything that can appear in a chat or extraction request."""

    def to_chat_part(self, caps: Capabilities | None = None) -> dict[str, object]:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Text(Part):
    text: str

    def to_chat_part(self, caps: Capabilities | None = None) -> dict[str, object]:
        return {"type": "text", "text": self.text}


@dataclass(frozen=True, slots=True)
class ArtifactRef(Part):
    """Reference to a tenant-bound artifact. Wire shape arrives with WS1 task 1.8."""

    artifact_id: str
    digest: str | None = None

    def to_chat_part(self, caps: Capabilities | None = None) -> dict[str, object]:
        raise CapabilityNotEnabledError(
            "artifact references are not accepted by the public API yet (WS1 1.8)"
        )


@dataclass(frozen=True, slots=True)
class Media(Part):
    """Bytes plus mime type. Subclasses fix the family (`image`, `audio`, ...)."""

    data: bytes = field(repr=False)
    mime_type: str
    name: str | None = None

    family: ClassVar[str] = "application"

    @classmethod
    def from_bytes(cls, data: bytes, mime_type: str, name: str | None = None) -> Self:
        return cls(data=data, mime_type=mime_type, name=name)

    @classmethod
    def from_path(cls, path: str | Path, mime_type: str | None = None) -> Self:
        p = Path(path)
        mime = mime_type or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return cls(data=p.read_bytes(), mime_type=mime, name=p.name)

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)

    def check(self, caps: Capabilities | None) -> None:
        """Fail before any upload or request (spec: oversized input, restricted key)."""
        if caps is None:
            return
        if not caps.media_allowed:
            raise CapabilityNotEnabledError(f"{self.family} input denied: {caps.restriction}")
        if caps.max_bytes is not None and self.size > caps.max_bytes:
            raise InvalidRequestError(
                ErrorDetail(
                    message=f"{self.family} is {self.size} bytes; the limit is {caps.max_bytes}",
                    code="invalid_request",
                    param="data",
                )
            )

    def to_extraction_payload(
        self, prompt: str = "", caps: Capabilities | None = None
    ) -> dict[str, str]:
        """Body for `POST /llm/extractions` (inline base64)."""
        self.check(caps)
        return {
            "data": base64.b64encode(self.data).decode("ascii"),
            "mime_type": self.mime_type,
            "prompt": prompt,
        }

    def to_chat_part(self, caps: Capabilities | None = None) -> dict[str, object]:
        raise CapabilityNotEnabledError(
            f"{self.family} is not accepted by chat completions; use extractions"
        )


@dataclass(frozen=True, slots=True)
class Document(Media):
    family: ClassVar[str] = "document"

    def parse_locally(self) -> ParsedDocument:
        """Free, local parse with verified `page` and `char_span` locators."""
        from rolit.modal.local import parse_locally

        return parse_locally(self)


@dataclass(frozen=True, slots=True)
class Audio(Media):
    family: ClassVar[str] = "audio"


@dataclass(frozen=True, slots=True)
class Video(Media):
    family: ClassVar[str] = "video"


@dataclass(frozen=True, slots=True)
class Image(Media):
    family: ClassVar[str] = "image"

    def to_chat_part(self, caps: Capabilities | None = None) -> dict[str, object]:
        self.check(caps)
        uri = f"data:{self.mime_type};base64,{base64.b64encode(self.data).decode('ascii')}"
        return {"type": "image_url", "image_url": {"url": uri}}
