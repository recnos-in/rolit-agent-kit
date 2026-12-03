"""Chat stream parser written against the literal shapes in doc 44 §4.1.

Sans-IO: `ChatStreamParser.feed_line` takes one decoded SSE line and returns zero or more
`ChatChunk`s, so the sync and async clients share one implementation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from rolit.client.errors import ErrorDetail, IncompleteStream

DONE = "[DONE]"


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str


@dataclass(frozen=True, slots=True)
class ChatChunk:
    """One parsed event. `raw` keeps unknown keys for callers that want them."""

    id: str | None = None
    model: str | None = None
    role: str | None = None
    content: str = ""
    reasoning: str = ""
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass(slots=True)
class _ToolFragment:
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass(slots=True)
class StreamState:
    """Everything assembled so far; this is what `IncompleteStream` carries."""

    text: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    tools: dict[int, _ToolFragment] = field(default_factory=dict)
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    done: bool = False

    def fragments(self) -> list[dict[str, Any]]:
        return [
            {"index": i, "id": t.id, "name": t.name, "arguments": t.arguments}
            for i, t in sorted(self.tools.items())
        ]

    def completed_tool_calls(self) -> list[ToolCall]:
        """Only calls whose JSON parses and whose turn finished with `tool_calls` (§4.1 rule 3)."""
        if self.finish_reason != "tool_calls":
            return []
        calls: list[ToolCall] = []
        for _, frag in sorted(self.tools.items()):
            try:
                parsed = json.loads(frag.arguments or "{}")
            except json.JSONDecodeError:
                return []  # a partial call poisons the turn: report none as executable
            if not isinstance(parsed, dict):
                return []
            calls.append(ToolCall(frag.id, frag.name, parsed, frag.arguments))
        return calls


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class ChatStreamParser:
    def __init__(self) -> None:
        self.state = StreamState()

    def feed_line(self, line: str) -> list[ChatChunk]:
        line = line.rstrip("\r\n")
        if not line or line.startswith(":") or not line.startswith("data:"):
            return []
        payload = line[5:].lstrip()
        if payload == DONE:  # terminal before any JSON parse (§4.1 rule 5)
            self.state.done = True
            return []
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            raise self.incomplete("malformed_frame") from None
        if not isinstance(obj, dict):
            return []
        if "error" in obj:
            detail = ErrorDetail.from_wire(obj)
            raise self.incomplete(detail.code or "stream_error", detail)
        return self._chunks(obj)

    def finish(self) -> StreamState:
        """Call at EOF. Raises unless `[DONE]` was seen (§4.1 rule 1)."""
        if not self.state.done:
            raise self.incomplete("eof_before_done")
        return self.state

    def incomplete(self, reason: str, error: ErrorDetail | None = None) -> IncompleteStream:
        s = self.state
        return IncompleteStream(
            reason=reason,
            error=error,
            text="".join(s.text),
            reasoning="".join(s.reasoning),
            tool_call_fragments=s.fragments(),
        )

    def _chunks(self, obj: dict[str, Any]) -> list[ChatChunk]:
        usage = _obj(obj.get("usage")) or None
        if usage is not None:
            self.state.usage = usage
        choices = obj.get("choices")
        if not isinstance(choices, list) or not choices:
            return [ChatChunk(id=obj.get("id"), model=obj.get("model"), usage=usage, raw=obj)]
        out: list[ChatChunk] = []
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            delta = _obj(choice.get("delta"))
            content = delta.get("content") or ""
            reasoning = delta.get("reasoning") or ""
            if content:
                self.state.text.append(content)
            if reasoning:
                self.state.reasoning.append(reasoning)
            self._merge_tool_calls(delta.get("tool_calls"))
            finish = choice.get("finish_reason")
            if finish:
                self.state.finish_reason = finish
            out.append(
                ChatChunk(
                    id=obj.get("id"),
                    model=obj.get("model"),
                    role=delta.get("role"),
                    content=content,
                    reasoning=reasoning,
                    finish_reason=finish,
                    usage=usage,
                    raw=obj,
                )
            )
        return out

    def _merge_tool_calls(self, calls: object) -> None:
        if not isinstance(calls, list):
            return
        for pos, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            index = call.get("index", pos)
            frag = self.state.tools.setdefault(index, _ToolFragment())
            # id and name arrive on the first fragment only; arguments accumulate.
            frag.id = call.get("id") or frag.id
            fn = _obj(call.get("function"))
            frag.name = fn.get("name") or frag.name
            frag.arguments += fn.get("arguments") or ""
