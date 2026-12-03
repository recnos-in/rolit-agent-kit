"""Receipt text sources. Local parse yields verified locators; the API route yields none."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from rolit.modal.evidence import Locator
from rolit.modal.media import Document


@dataclass(frozen=True, slots=True)
class TextBlock:
    text: str
    page: int | None  # None: the source cannot say (extraction route)

    def locator(self, start: int, end: int) -> Locator:
        if self.page is None:
            return Locator.from_extraction_route()
        return Locator.page_span(self.page, start, end)


class ReceiptReader(Protocol):
    def read(self, doc: Document) -> list[TextBlock]: ...


class LocalReader:
    """Free. PDF and text only. Locators are exact."""

    def read(self, doc: Document) -> list[TextBlock]:
        parsed = doc.parse_locally()
        return [TextBlock(p.text, p.page) for p in parsed.pages]


@dataclass(slots=True)
class RemoteReader:
    """Metered. Any supported type. Plain text back, so no locators (never inferred)."""

    client: Any

    def read(self, doc: Document) -> list[TextBlock]:
        out = self.client.extractions.extract(doc, prompt="Transcribe the receipt verbatim.")
        return [TextBlock(out.text, None)]


@dataclass(slots=True)
class AutoReader:
    """Prefer the free local parse when it can answer; fall back to the API otherwise."""

    remote: ReceiptReader | None = None
    local: ReceiptReader = LocalReader()  # noqa: RUF009

    def read(self, doc: Document) -> list[TextBlock]:
        if doc.mime_type == "application/pdf" or doc.mime_type.startswith("text/"):
            return self.local.read(doc)
        if self.remote is None:
            raise ValueError(f"no reader configured for {doc.mime_type}")
        return self.remote.read(doc)
