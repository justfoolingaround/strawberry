"""A file server that stops giving part-way through, as a bad link does."""

import asyncio
import re
from pathlib import Path


class SlowServer:
    """Gives `path` up to byte `given` at once, and the rest once `flowing` is set."""

    def __init__(self, path: Path, given: int) -> None:
        self.body = path.read_bytes()
        self.name = path.name
        self.given = given
        self.flowing = asyncio.Event()
        self._server: asyncio.Server | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return (
            f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/{self.name}"
        )

    async def __aenter__(self) -> "SlowServer":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self._server is not None
        self.flowing.set()
        self._server.close()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            asked = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            wanted = re.search(r"(?im)^range: *bytes=(\d+)-", asked)
            start = int(wanted[1]) if wanted else 0
            size = len(self.body)
            status = "206 Partial Content" if wanted else "200 OK"
            writer.write(
                f"HTTP/1.1 {status}\r\n"
                f"Content-Length: {size - start}\r\n"
                f"Content-Range: bytes {start}-{size - 1}/{size}\r\n"
                "Accept-Ranges: bytes\r\nContent-Type: video/x-matroska\r\n"
                "Connection: close\r\n\r\n".encode()
            )
            at_once = max(start, self.given)
            writer.write(self.body[start:at_once])
            await writer.drain()
            await self.flowing.wait()
            writer.write(self.body[at_once:])
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass  # the reader left
        finally:
            writer.close()
