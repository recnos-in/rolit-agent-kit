"""Async resources: identical surface to `sync`, awaiting the same `ops`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, TypeVar

from rolit.client.deadline import Deadline
from rolit.client.stream import ChatChunk
from rolit.client.transport import AsyncTransport
from rolit.modal.media import Capabilities, Media
from rolit.resources import ops
from rolit.resources.models import (
    ChatCompletion,
    Extraction,
    Generation,
    JudgeResponse,
    ModelList,
)

_T = TypeVar("_T")


class _Resource:
    def __init__(self, transport: AsyncTransport, caps: Capabilities | None = None) -> None:
        self._t = transport
        self._caps = caps

    async def _run(self, op: ops.Op[_T]) -> _T:
        return op.parse(await self._t.request(op.request))


class Models(_Resource):
    async def list(self, *, deadline: float | None = None) -> ModelList:
        return await self._run(ops.list_models(deadline))


class Chat(_Resource):
    async def create(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        deadline: float | None = None,
        idempotency_key: str | None = None,
        **params: Any,
    ) -> ChatCompletion:
        body = ops.chat_body(model, messages, stream=False, caps=self._caps, **params)
        return await self._run(ops.chat_create(body, deadline, idempotency_key))

    def stream(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        deadline: float | None = None,
        idempotency_key: str | None = None,
        **params: Any,
    ) -> AsyncIterator[ChatChunk]:
        """Yields chunks; raises `IncompleteStream` (with partial output) unless `[DONE]` arrives."""
        body = ops.chat_body(model, messages, stream=True, caps=self._caps, **params)
        return self._t.stream_chat(ops.chat_stream_request(body, deadline, idempotency_key))


class Decisions(_Resource):
    async def quote(
        self,
        *,
        questions: Mapping[str, Any],
        rows: Sequence[Mapping[str, Any]],
        run_id: str,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        return await self._run(
            ops.decisions_quote(ops.decision_body(questions, rows, run_id), deadline)
        )

    async def judge(
        self,
        *,
        questions: Mapping[str, Any],
        rows: Sequence[Mapping[str, Any]],
        run_id: str,
        deadline: float | None = None,
    ) -> JudgeResponse:
        """Replay-safe: repeat with the same `run_id` and payload within seven days and the
        stored result returns without a second charge. Persist `run_id` with your case."""
        return await self._run(
            ops.decisions_judge(ops.decision_body(questions, rows, run_id), deadline)
        )


class Extractions(_Resource):
    async def extract(
        self,
        media: Media,
        *,
        prompt: str = "",
        deadline: float | None = None,
        idempotency_key: str | None = None,
    ) -> Extraction:
        return await self._run(ops.extraction(media, prompt, self._caps, deadline, idempotency_key))


class Generations(_Resource):
    async def providers(self, *, deadline: float | None = None) -> dict[str, Any]:
        return await self._run(ops.generations_providers(deadline))

    async def submit(
        self,
        body: Mapping[str, Any],
        *,
        deadline: float | None = None,
        idempotency_key: str | None = None,
    ) -> Generation:
        return await self._run(ops.generations_submit(dict(body), deadline, idempotency_key))

    async def get(self, job_id: str, *, deadline: float | None = None) -> Generation:
        """Also how an expired signed URL is refreshed: fetch the job, never resubmit."""
        return await self._run(ops.generations_get(job_id, deadline))

    async def wait(self, job_id: str, *, timeout: float | None = 600) -> Generation:
        deadline = Deadline.after(timeout)
        attempt = 0
        while True:
            job = await self.get(job_id, deadline=deadline.remaining())
            done = ops.settled(job)
            if done is not None:
                return done
            delay = ops.poll_delay(attempt)
            if not deadline.fits(delay):
                raise Deadline.exceeded()
            await asyncio.sleep(delay)
            attempt += 1
