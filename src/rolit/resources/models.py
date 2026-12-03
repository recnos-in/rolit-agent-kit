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

    @property
    def done(self) -> bool:
        return self.status in ("succeeded", "failed")
