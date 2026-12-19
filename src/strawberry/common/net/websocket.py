"""Reading a websocket without losing why it closed."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from typing import Protocol, cast, runtime_checkable

import aiohttp


class JsonMessage(Protocol):
    """A received text frame."""

    def json(self) -> object: ...


class MessageStream(AsyncIterable[JsonMessage], Protocol):
    """Anything that can be iterated for messages."""


@runtime_checkable
class _Receiver(Protocol):
    async def receive(self) -> aiohttp.WSMessage: ...


@runtime_checkable
class _ErrorSource(Protocol):
    def exception(self) -> BaseException | None: ...


class WebSocket(MessageStream, Protocol):
    """The subset of `aiohttp.ClientWebSocketResponse` the gateway uses."""

    @property
    def closed(self) -> bool: ...

    @property
    def close_code(self) -> int | None: ...

    async def send_json(self, data: object) -> None: ...

    async def close(self, *, code: int = ...) -> object: ...


class SocketReader:
    """Iterate a websocket's messages and remember the close code that ended it."""

    def __init__(self, ws: MessageStream) -> None:
        self.ws: MessageStream = ws
        self.close_code: int | None = None

    async def messages(self) -> AsyncIterator[JsonMessage]:
        ws = self.ws
        if not isinstance(ws, _Receiver):
            async for message in ws:
                yield message
            return
        while True:
            message = await ws.receive()
            if message.type is aiohttp.WSMsgType.CLOSE:
                data = cast("object", message.data)
                self.close_code = data if isinstance(data, int) else None
                return
            if message.type in (aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                return
            if message.type is aiohttp.WSMsgType.ERROR:
                error = ws.exception() if isinstance(ws, _ErrorSource) else None
                raise error or ConnectionError("websocket error")
            yield message
