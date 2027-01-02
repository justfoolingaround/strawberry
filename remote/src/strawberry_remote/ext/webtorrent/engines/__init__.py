"""What a torrent engine is, so the extension does not care which one it has."""

from typing import Annotated, Protocol, final

from strawberry_remote.common.models import Frozen


@final
class EngineError(Exception):
    """The engine could not do what was asked; the message says why, for a person."""


class TorrentFile(Frozen):
    """One indexed file and its size in bytes."""

    index: Annotated[int, "zero-based torrent file number"]
    path: str
    size: Annotated[int, "bytes"]


class TorrentInfo(Frozen):
    """The torrent identity and ordered file table."""

    info_hash: str
    name: str
    files: tuple[TorrentFile, ...]


class TorrentStream(Frozen):
    """Where to read a file of the torrent, and its subtitle files that exist."""

    url: str
    subtitles: Annotated[
        tuple[tuple[int, str], ...], "(file number, address) of each subtitle found"
    ] = ()


class TorrentEngine(Protocol):
    """A provider of torrent metadata and local playback addresses."""

    async def inspect(self, link: str, *, timeout: float) -> TorrentInfo:
        """Fetch torrent metadata within the given time budget."""
        ...

    async def stream(
        self, link: str, index: int, *, subtitles: tuple[int, ...], timeout: float
    ) -> TorrentStream:
        """Serve file `index`, held for playback until released, and its subtitles."""
        ...

    async def release(self, link: str) -> None:
        """Playback no longer holds the torrent; it may be dropped once unread."""
        ...

    async def close(self) -> None:
        """Stop everything and delete what was downloaded."""
        ...
