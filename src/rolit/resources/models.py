"""Boundary models. Tolerant: unknown fields are kept, never rejected."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Wire(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)


class ModelInfo(_Wire):
    id: str


class ModelList(_Wire):
    data: list[ModelInfo] = []


class CapabilityLimits(_Wire):
    """Published bounds for one capability. `None` means not published, never unlimited."""

    eligible: bool = False
    requests_per_minute: int | None = None
    max_input_bytes: int | None = None
    max_media_bytes: int | None = None
    accepted_mime_types: list[str] | None = None
    max_concurrent_requests: int | None = None
    concurrency_scope: str | None = None
    bounds: dict[str, Any] = {}
    models: list[str] | None = None


class Limits(_Wire):
    """`GET /llm/limits`: only capabilities the key holds are present."""

    plan: str | None = None
    requests_per_minute: int | None = None
    capabilities: dict[str, CapabilityLimits] = {}

    @property
    def held(self) -> frozenset[str]:
        return frozenset(self.capabilities)

    @property
    def eligible(self) -> frozenset[str]:
        return frozenset(k for k, v in self.capabilities.items() if v.eligible)


class Message(_Wire):
    role: str | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class Choice(_Wire):
    index: int = 0
    message: Message | None = None
    finish_reason: str | None = None


class ChatCompletion(_Wire):
    id: str | None = None
    model: str | None = None
    choices: list[Choice] = []
    usage: dict[str, Any] | None = None
    replayed: bool = False  # the stored response for a repeated Idempotency-Key

    @property
    def text(self) -> str:
        return (
            (self.choices[0].message.content or "")
            if self.choices and self.choices[0].message
            else ""
        )


class Usage(_Wire):
    answers: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    credits: int = 0
    cost: float | None = None
    remaining_credits: int | None = None


class Answer(_Wire):
    status: str
    probabilities: dict[str, float] | None = None
    choice: str | None = None
    score: float | None = None
    yes: float | None = None
    confidence: float | None = None


class RowResult(_Wire):
    id: str
    status: str
    answers: dict[str, Answer] | None = None


class JudgeResponse(_Wire):
    model: str | None = None
    provider: str | None = None
    results: list[RowResult] = []
    usage: Usage | None = None
    replayed: bool = False


class Extraction(_Wire):
    id: str | None = None
    kind: str | None = None
    mime_type: str | None = None
    text: str = ""
    model: str | None = None
    usage: dict[str, Any] | None = None
    replayed: bool = False


class GenerationOutput(_Wire):
    url: str | None = None  # signed; never log or persist (see rolit.client.redaction)
    artifact_ids: list[str] = []


class Generation(_Wire):
    id: str
    type: str | None = None
    status: str
    model: str | None = None
    provider: str | None = None
    output: GenerationOutput | None = None
    error: dict[str, Any] | None = None
    replayed: bool = False

    @property
    def done(self) -> bool:
        return self.status in ("succeeded", "failed")
