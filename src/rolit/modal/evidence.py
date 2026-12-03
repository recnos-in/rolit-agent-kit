"""Evidence records. A locator is verified or `unavailable` with a reason; never inferred."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

EXTRACTION_ROUTE_REASON = "extraction_route_has_no_locators"


@dataclass(frozen=True, slots=True)
class Locator:
    kind: Literal["page_span", "time_range", "job", "unavailable"]
    page: int | None = None
    char_span: tuple[int, int] | None = None
    time_range: tuple[float, float] | None = None
    job_id: str | None = None
    reason: str | None = None

    @classmethod
    def unavailable(cls, reason: str) -> Locator:
        return cls(kind="unavailable", reason=reason)

    @classmethod
    def from_extraction_route(cls) -> Locator:
        """`/llm/extractions` returns plain text with no spans for any input type."""
        return cls.unavailable(EXTRACTION_ROUTE_REASON)

    @classmethod
    def page_span(cls, page: int, start: int, end: int) -> Locator:
        return cls(kind="page_span", page=page, char_span=(start, end))

    @classmethod
    def transcript_range(cls, start: float, end: float) -> Locator:
        return cls(kind="time_range", time_range=(start, end))

    @classmethod
    def generation_job(cls, job_id: str) -> Locator:
        return cls(kind="job", job_id=job_id)


@dataclass(frozen=True, slots=True)
class Evidence:
    source_id: str  # artifact ID or fixture ID
    digest: str
    locator: Locator
    citation_type: str
    value: str
    producing_step: str

    def render(self) -> str:
        """A fact with no locator is shown with source and digest, never dropped."""
        if self.locator.kind == "unavailable":
            where = f"locator unavailable ({self.locator.reason})"
        else:
            where = f"{self.locator.kind}"
        return f"{self.value} [{self.source_id} {self.digest}; {where}]"
