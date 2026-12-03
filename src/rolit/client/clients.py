"""Public `Rolit` and `AsyncRolit`. Composition roots only: no wire logic lives here."""

from __future__ import annotations

from typing import Self

import httpx

from rolit.client.config import ClientConfig
from rolit.client.transport import AsyncTransport, SyncTransport
from rolit.modal.media import Capabilities
from rolit.resources import aio, sync


class Rolit:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        capabilities: Capabilities | None = None,
        http_client: httpx.Client | None = None,
        **config: object,
    ) -> None:
        # Resolving first means a missing key fails before any network object exists.
        self._config = ClientConfig.resolve(api_key, base_url, **config)
        self._transport = SyncTransport(self._config, http_client)
        t = self._transport
        self.models = sync.Models(t, capabilities)
        self.limits = sync.LimitsResource(t, capabilities)
        self.chat = sync.Chat(t, capabilities)
        self.decisions = sync.Decisions(t, capabilities)
        self.extractions = sync.Extractions(t, capabilities)
        self.generations = sync.Generations(t, capabilities)
        self.voice = sync.Voice(t, capabilities)

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncRolit:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        capabilities: Capabilities | None = None,
        http_client: httpx.AsyncClient | None = None,
        **config: object,
    ) -> None:
        self._config = ClientConfig.resolve(api_key, base_url, **config)
        self._transport = AsyncTransport(self._config, http_client)
        t = self._transport
        self.models = aio.Models(t, capabilities)
        self.limits = aio.LimitsResource(t, capabilities)
        self.chat = aio.Chat(t, capabilities)
        self.decisions = aio.Decisions(t, capabilities)
        self.extractions = aio.Extractions(t, capabilities)
        self.generations = aio.Generations(t, capabilities)
        self.voice = aio.Voice(t, capabilities)

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()
