"""Async resources: identical surface to `sync`, awaiting the same `ops`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, TypeVar

import httpx

from rolit.client.deadline import Deadline
from rolit.client.stream import ChatChunk
from rolit.client.transport import AsyncTransport
from rolit.modal.media import Capabilities, Media
from rolit.resources import ops, voice
from rolit.resources.models import (
    ChatCompletion,
    Extraction,
    Generation,
    JudgeResponse,
    Limits,
    ModelList,
)
from rolit.resources.voice import (
    CallEvent,
    CallInfo,
    CallPage,
    CallPreview,
    CallSpec,
    PlacedCall,
    Transcript,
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


class LimitsResource(_Resource):
    async def get(self, *, deadline: float | None = None) -> Limits:
        """What this key may send, per capability it holds (`GET /llm/limits`)."""
        return await self._run(ops.limits(deadline))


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


class VoiceCalls(_Resource):
    """`voice.calls`. Every method checks the key's `voice` capability first when it is known."""

    async def preview(self, spec: CallSpec, *, deadline: float | None = None) -> CallPreview:
        self._require_voice()
        return await self._run(voice.preview(spec, deadline))

    async def place(
        self,
        spec: CallSpec,
        spec_digest: str,
        *,
        idempotency_key: str | None = None,
        attestation: Mapping[str, Any] | None = None,
        hours_override_reason: str | None = None,
        deadline: float | None = None,
    ) -> PlacedCall:
        """Place a previewed call. On `AmbiguousExecutionError`, re-send with the error's
        `idempotency_key` and the same spec: the original call is returned, never a second."""
        self._require_voice()
        op = voice.place(
            spec,
            spec_digest,
            attestation=attestation,
            hours_override_reason=hours_override_reason,
            idempotency_key=idempotency_key,
            deadline=deadline,
        )
        return await self._run(op)

    async def create(
        self,
        spec: CallSpec,
        *,
        idempotency_key: str | None = None,
        attestation: Mapping[str, Any] | None = None,
        deadline: float | None = None,
    ) -> PlacedCall:
        """Preview then place, binding the call to the digest the server just computed."""
        digest = (await self.preview(spec, deadline=deadline)).spec_digest
        return await self.place(
            spec,
            digest,
            idempotency_key=idempotency_key,
            attestation=attestation,
            deadline=deadline,
        )

    async def get(self, call_id: str, *, deadline: float | None = None) -> CallInfo:
        self._require_voice()
        return await self._run(voice.get(call_id, deadline))

    async def list(self, *, cursor: str | None = None, deadline: float | None = None) -> CallPage:
        self._require_voice()
        return await self._run(voice.list_calls(cursor, deadline))

    async def hangup(self, call_id: str, *, deadline: float | None = None) -> None:
        self._require_voice()
        await self._run(voice.hangup(call_id, deadline))

    async def transcript(self, call_id: str, *, deadline: float | None = None) -> Transcript:
        self._require_voice()
        return await self._run(voice.transcript(call_id, deadline))

    async def delete_data(self, call_id: str, *, deadline: float | None = None) -> None:
        """Delete the call's transcript and recording references."""
        self._require_voice()
        await self._run(voice.delete_data(call_id, deadline))

    async def events(
        self,
        call_id: str,
        *,
        after: int = 0,
        max_reconnects: int = 5,
        deadline: float | None = None,
    ) -> AsyncIterator[CallEvent]:
        """Committed events after `after`, each seq once, until the call is terminal.

        A dropped connection resumes from the last delivered seq."""
        self._require_voice()
        cursor = voice.EventCursor(after)
        reconnects = 0
        while True:
            try:
                async for line in self._t.stream_lines(
                    voice.events_request(call_id, cursor.after, deadline)
                ):
                    event = cursor.feed(line)
                    if event is not None:
                        reconnects = 0
                        yield event
            except httpx.TransportError:
                if reconnects >= max_reconnects:
                    raise
            else:
                if cursor.terminal or reconnects >= max_reconnects:
                    return
            reconnects += 1

    def _require_voice(self) -> None:
        if self._caps is not None:
            self._caps.require("voice")


class Voice:
    def __init__(self, transport: AsyncTransport, caps: Capabilities | None = None) -> None:
        self.calls = VoiceCalls(transport, caps)
