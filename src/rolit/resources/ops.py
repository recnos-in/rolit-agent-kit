"""Sans-IO operations: request builders and response parsers, shared by sync and async.

An `Op` is data: how to ask and how to read the answer. The sync and async resources only
decide how to *execute* it, so wire behavior is defined exactly once (DRY, and sync/async
parity falls out of the design rather than being tested into it).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from rolit.client.deadline import Deadline
from rolit.client.errors import ErrorDetail, GenerationFailedError
from rolit.client.retry import Kind
from rolit.client.transport import Request
from rolit.modal.media import Capabilities, Media, Part, Text
from rolit.resources.models import (
    ChatCompletion,
    Extraction,
    Generation,
    JudgeResponse,
    Limits,
    ModelList,
)

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Op(Generic[T]):
    request: Request
    parse: Callable[[Any], T]


def _dl(seconds: float | None) -> Deadline:
    return Deadline.after(seconds)


def list_models(deadline: float | None = None) -> Op[ModelList]:
    return Op(Request("GET", "/llm/models", deadline=_dl(deadline)), ModelList.model_validate)


def limits(deadline: float | None = None) -> Op[Limits]:
    """Free, and callable by any valid key whatever its capabilities."""
    return Op(Request("GET", "/llm/limits", deadline=_dl(deadline)), Limits.model_validate)


def _content(parts: Sequence[Part | str], caps: Capabilities | None) -> list[dict[str, object]]:
    return [(Text(p) if isinstance(p, str) else p).to_chat_part(caps) for p in parts]


def chat_body(
    model: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    stream: bool,
    caps: Capabilities | None = None,
    **params: Any,
) -> dict[str, Any]:
    """Messages may carry `content` as a str or as a list of `Part`s (serialized here)."""
    wire: list[dict[str, Any]] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, Sequence) and not isinstance(content, str | bytes):
            m = {**m, "content": _content(content, caps)}
        wire.append(dict(m))
    body: dict[str, Any] = {"model": model, "messages": wire, "stream": stream, **params}
    if stream:
        body.setdefault("stream_options", {"include_usage": True})
    return body


def chat_create(
    body: dict[str, Any], deadline: float | None, key: str | None
) -> Op[ChatCompletion]:
    req = Request(
        "POST",
        "/llm/chat/completions",
        json=body,
        kind=Kind.PAID_WRITE,
        idempotency_key=key,
        deadline=_dl(deadline),
    )
    return Op(req, ChatCompletion.model_validate)


def chat_stream_request(body: dict[str, Any], deadline: float | None, key: str | None) -> Request:
    return Request(
        "POST",
        "/llm/chat/completions",
        json=body,
        kind=Kind.PAID_WRITE,
        idempotency_key=key,
        deadline=_dl(deadline),
    )


def decision_body(
    questions: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], run_id: str
) -> dict[str, Any]:
    return {"questions": dict(questions), "rows": [dict(r) for r in rows], "run_id": run_id}


def decisions_quote(body: dict[str, Any], deadline: float | None) -> Op[dict[str, Any]]:
    return Op(Request("POST", "/llm/decisions/quote", json=body, deadline=_dl(deadline)), dict)


def decisions_judge(body: dict[str, Any], deadline: float | None) -> Op[JudgeResponse]:
    # `run_id` (not the Idempotency-Key header) is the replay key on this resource (§4.2).
    req = Request(
        "POST", "/llm/decisions/judge", json=body, kind=Kind.KEYED_WRITE, deadline=_dl(deadline)
    )
    return Op(req, JudgeResponse.model_validate)


def new_run_id() -> str:
    return f"run-{uuid.uuid4()}"


def extraction(
    media: Media, prompt: str, caps: Capabilities | None, deadline: float | None, key: str | None
) -> Op[Extraction]:
    body = media.to_extraction_payload(prompt, caps)
    req = Request(
        "POST",
        "/llm/extractions",
        json=body,
        kind=Kind.PAID_WRITE,
        idempotency_key=key,
        deadline=_dl(deadline),
    )
    return Op(req, Extraction.model_validate)


def generations_submit(
    body: dict[str, Any], deadline: float | None, key: str | None
) -> Op[Generation]:
    req = Request(
        "POST",
        "/llm/generations",
        json=body,
        kind=Kind.PAID_WRITE,
        idempotency_key=key,
        deadline=_dl(deadline),
    )
    return Op(req, Generation.model_validate)


def generations_get(job_id: str, deadline: float | None) -> Op[Generation]:
    return Op(
        Request("GET", f"/llm/generations/{job_id}", deadline=_dl(deadline)),
        Generation.model_validate,
    )


def generations_providers(deadline: float | None) -> Op[dict[str, Any]]:
    return Op(Request("GET", "/llm/generations/providers", deadline=_dl(deadline)), dict)


def poll_delay(attempt: int, base: float = 1.0, cap: float = 10.0) -> float:
    """Bounded exponential backoff for `generations.wait`."""
    return min(cap, base * 1.5**attempt)


def settled(job: Generation) -> Generation | None:
    """Return the job once terminal; raise if it failed. `None` means keep polling."""
    if job.status == "failed":
        err = job.error or {}
        raise GenerationFailedError(
            ErrorDetail(
                message=str(err.get("message", "Generation failed")), code="generation_failed"
            )
        )
    return job if job.status == "succeeded" else None
