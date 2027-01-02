"""The `yt-dlp` extension: yt-dlp, as a service other extensions build on."""

import asyncio
from typing import final, override

from pydantic import ValidationError

from strawberry_remote.ext.api import (
    DependencyExtension,
    ExtensionError,
    Listing,
    MediaInfo,
    SourcePreference,
    Streams,
    SubtitleLink,
)
from strawberry_remote.ext.yt_dlp import engine, parsing
from strawberry_remote.ext.yt_dlp.parsing import Found
from strawberry_remote.media.constants import HIGHEST


@final
class YtDlp:
    """What the extensions that use yt-dlp may ask of it (blocking calls: yt-dlp's)."""

    def __init__(self) -> None:
        self._preference: SourcePreference = SourcePreference()

    def prefer(self, preference: SourcePreference) -> None:
        """Which renditions to choose from now on."""
        self._preference = preference

    def search(
        self, search_key: str, query: str, *, limit: int, watch_url: str
    ) -> list[Found]:
        """Return the first matching videos in source order."""
        try:
            answer = engine.extract(
                f"{search_key}{limit}:{query}",
                {"extract_flat": True, "playlistend": limit},
            )
            results = parsing.SearchResults.model_validate(answer)
        except engine.ResolveFailed as exc:
            raise ExtensionError(str(exc)) from None
        except ValidationError as exc:
            raise ExtensionError("yt-dlp gave an answer that is not a list") from exc
        hits = (
            parsing.found_from(entry, watch_url)
            for entry in results.entries or []
            if entry
        )
        return [hit for hit in hits if hit is not None][:limit]

    def listing(self, url: str, *, limit: int, playlist: bool = True) -> Listing:
        """The videos a playlist link names, without resolving any of them."""
        try:
            return parsing.list_videos(url, limit=limit, playlist=playlist)
        except engine.ResolveFailed as exc:
            raise ExtensionError(str(exc)) from None

    async def metadata(self, url: str) -> MediaInfo | None:
        """Read the first title and duration without expanding a playlist."""
        found = await asyncio.to_thread(self.listing, url, limit=1, playlist=False)
        first = found.videos[0] if found.videos else None
        if first is None or not first.title:
            return None
        return MediaInfo(title=first.title, duration=first.duration)

    def is_playlist(self, url: str) -> bool:
        """Check whether the address names a playlist alone."""
        return parsing.is_playlist_url(url)

    def streams(
        self, url: str, *, max_height: int = HIGHEST, finished: bool = False
    ) -> Streams | None:
        """Direct addresses for `url`: a picture, and a sound if it is separate;
        `finished` when it is known not to be live (it is then quicker)."""
        try:
            found = parsing.locate(
                url, max_height, finished=finished, preference=self._preference
            )
        except engine.ResolveFailed as exc:
            raise ExtensionError(str(exc)) from None
        if found is None:
            return None
        return Streams(
            video=found.video,
            audio=found.audio,
            title=found.title,
            headers=found.headers,
            hls=found.hls,
            subtitles=tuple(
                SubtitleLink(
                    url=s.url,
                    name=s.name,
                    format=s.format,
                    language=s.language,
                    made=s.made,
                    headers=s.headers,
                )
                for s in found.subtitles
            ),
        )

    async def asearch(
        self, search_key: str, query: str, *, limit: int, watch_url: str
    ) -> list[Found]:
        """Run a blocking search off the event loop."""
        return await asyncio.to_thread(
            self.search, search_key, query, limit=limit, watch_url=watch_url
        )


@final
class YtDlpExtension(DependencyExtension):
    """Provide a shared yt-dlp service."""

    def __init__(self) -> None:
        self._service: YtDlp = YtDlp()

    @override
    def service(self) -> YtDlp:
        """Return the shared yt-dlp service."""
        return self._service

    @override
    def prefer(self, preference: SourcePreference) -> None:
        self._service.prefer(preference)
