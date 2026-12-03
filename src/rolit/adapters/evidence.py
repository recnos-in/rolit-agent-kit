"""One evidence schema for every connector, so reports do not depend on the ticketing system."""

from __future__ import annotations

from rolit.modal.evidence import Evidence, Locator


def ticket_evidence(
    connector: str, payload_digest: str, external_id: str, step: str = "ticket"
) -> Evidence:
    """The created record is the evidence: its ID is the source, the payload digest binds it
    to what was approved. There is no page or time locator for an external record."""
    return Evidence(
        source_id=f"ticket:{connector}:{external_id}",
        digest=payload_digest,
        locator=Locator.generation_job(external_id),
        citation_type="ticket",
        value=external_id,
        producing_step=f"connector:{connector}:{step}",
    )
