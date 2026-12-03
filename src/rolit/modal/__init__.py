"""Multimodal input types and evidence."""

from rolit.modal.evidence import Evidence, Locator
from rolit.modal.local import ParsedDocument, ParsedPage
from rolit.modal.media import (
    ArtifactRef,
    Audio,
    Capabilities,
    Document,
    Image,
    Media,
    Part,
    Text,
    Video,
)

__all__ = [
    "ArtifactRef",
    "Audio",
    "Capabilities",
    "Document",
    "Evidence",
    "Image",
    "Locator",
    "Media",
    "ParsedDocument",
    "ParsedPage",
    "Part",
    "Text",
    "Video",
]
