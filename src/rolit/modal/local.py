"""Local, free parsing of PDF and text. The only producer of verified page/char locators."""

from __future__ import annotations

import io
from dataclasses import dataclass

from rolit.client.errors import CapabilityNotEnabledError, ErrorDetail, InvalidRequestError
from rolit.modal.evidence import Evidence, Locator
from rolit.modal.media import Document

MAX_PDF_PAGES = 200  # mirrors the backend extraction limit


@dataclass(frozen=True, slots=True)
class ParsedPage:
    page: int  # 1-based
    text: str

    def span(self, start: int, end: int) -> Locator:
        """Locator for `text[start:end]`; offsets are relative to this page's text."""
        if not 0 <= start <= end <= len(self.text):
            raise ValueError("span outside page text")
        return Locator.page_span(self.page, start, end)


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    source_id: str
    digest: str
    pages: tuple[ParsedPage, ...]

    def evidence(self, step: str = "local_parse") -> list[Evidence]:
        """One record per page, each carrying its verified locator."""
        return [
            Evidence(self.source_id, self.digest, p.span(0, len(p.text)), "page", p.text, step)
            for p in self.pages
        ]

    def find(self, needle: str, step: str = "local_parse") -> list[Evidence]:
        """Evidence for each occurrence of `needle`, located exactly."""
        found: list[Evidence] = []
        for p in self.pages:
            start = p.text.find(needle)
            while needle and start != -1:
                end = start + len(needle)
                found.append(
                    Evidence(self.source_id, self.digest, p.span(start, end), "quote", needle, step)
                )
                start = p.text.find(needle, end)
        return found


def parse_locally(doc: Document) -> ParsedDocument:
    source = doc.name or doc.digest
    if doc.mime_type == "application/pdf":
        pages = _pdf_pages(doc.data)
    elif doc.mime_type.startswith("text/"):
        pages = [doc.data.decode("utf-8", errors="replace")]
    else:
        raise InvalidRequestError(
            ErrorDetail(
                message=f"Cannot parse {doc.mime_type} locally; use extractions (no locators)",
                code="invalid_request",
                param="mime_type",
            )
        )
    return ParsedDocument(
        source, doc.digest, tuple(ParsedPage(i, t) for i, t in enumerate(pages, start=1))
    )


def _pdf_pages(data: bytes) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise CapabilityNotEnabledError(
            "Local PDF parsing needs the extra: pip install 'rolit-agent-kit[pdf]'"
        ) from exc
    reader = PdfReader(io.BytesIO(data))
    if len(reader.pages) > MAX_PDF_PAGES:
        raise InvalidRequestError(
            ErrorDetail(
                message=f"PDF has {len(reader.pages)} pages; the limit is {MAX_PDF_PAGES}",
                code="invalid_request",
                param="data",
            )
        )
    return [page.extract_text() or "" for page in reader.pages]
