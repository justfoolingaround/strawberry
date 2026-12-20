"""What a torrent engine is, so the extension does not care which one it has."""

from typing import Annotated, Protocol, final

from strawberry.common.models import Frozen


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


class TorrentEngine(Protocol):
    """A provider of torrent metadata and local playback addresses."""

    async def inspect(self, link: str, *, timeout: float) -> TorrentInfo:
        """Fetch torrent metadata within the given time budget."""
        ...

    async def stream_url(self, link: str, index: int, *, timeout: float) -> str:
        """An address that serves file number `index`, downloading what is read."""
        ...

    async def close(self) -> None:
        """Stop everything and delete what was downloaded."""
        ...
