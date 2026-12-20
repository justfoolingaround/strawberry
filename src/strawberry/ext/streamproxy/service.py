"""What other extensions use: ask for a stream to be served locally."""

from collections.abc import Mapping
from typing import final

from strawberry.common.logs import get_logger
from strawberry.ext.api import Streams
from strawberry.ext.streamproxy.constants import PLAYLIST_SUFFIX
from strawberry.ext.streamproxy.playlist import SegmentFilter
from strawberry.ext.streamproxy.server import ProxyServer
from strawberry.ext.streamproxy.settings import ProxySettings

logger = get_logger("ext.streamproxy")


def needs_proxy(
    headers: Mapping[str, str], *, hls: bool, cutting: SegmentFilter | None
) -> bool:
    """HLS always (ffmpeg cannot verify the segment host's certificate); anything
    else when the source asked for particular headers or for segments to be cut."""
    return hls or bool(headers) or cutting is not None


@final
class StreamProxy:
    """Serves streams to the player from this machine, fetched in Python."""

    def __init__(self, settings: ProxySettings | None = None) -> None:
        self._server: ProxyServer = ProxyServer()
        if settings is not None:
            self.configure(settings)

    def configure(self, settings: ProxySettings) -> None:
        """Use these settings from the next look at any playlist on."""
        self._server.settings = settings

    def wrap(
        self,
        streams: Streams,
        segments: SegmentFilter | None = None,
        *,
        follow: bool = False,
    ) -> Streams:
        """`streams` served locally; `segments` may cut HLS segments out. `follow`
        serves a live playlist as one stream, read on a steady clock (for a stream
        meant to be watched at its live edge, which ffmpeg's reader falls behind)."""
        if not needs_proxy(streams.headers, hls=streams.hls, cutting=segments):
            return streams
        self._server.start()
        session = self._server.open_session(streams.headers, segments)

        def local(address: str | None) -> str | None:
            if address is None or not address.startswith(("http://", "https://")):
                return address
            if follow and streams.hls:
                return self._server.follow_address(session, address)
            return self._server.address(
                session, address, PLAYLIST_SUFFIX if streams.hls else ""
            )

        logger.info(
            "serving a stream locally (hls={}, followed={})",
            streams.hls,
            follow and streams.hls,
        )
        return streams.model_copy(
            update={
                "video": local(streams.video),
                "audio": local(streams.audio),
                "headers": {},
                "hls": False,
            }
        )

    def captured_at(self, address: str, seconds: float) -> float | None:
        """When the moment `seconds` into a followed stream was captured."""
        return self._server.captured_at(address, seconds)

    def close(self) -> None:
        self._server.stop()
