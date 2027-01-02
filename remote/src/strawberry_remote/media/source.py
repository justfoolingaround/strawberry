"""One opened item: where the player reads it from, and what is in it."""

from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, final

from pydantic import Field
from strawberry_cord import Media, MediaInfo

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen

logger = get_logger("sources")


type Made = Literal["people", "speech", "translation"]
"""Who wrote subtitles: people, speech recognition, or a machine translating."""


class SubtitleFile(Frozen):
    """A subtitle file a lookup found beside the media: its address and name."""

    url: str
    name: str
    format: Annotated[str | None, "its suffix, if `name` does not end in it"] = None
    language: str | None = None
    forced: bool = False
    made: Made = "people"
    headers: Annotated[dict[str, str], "what it must be asked with"] = Field(
        default_factory=dict
    )


class Located(Frozen):
    """The addresses a lookup found: a picture, and a sound if it comes apart."""

    video: str
    audio: str | None = None
    title: str | None = None
    subtitles: tuple[SubtitleFile, ...] = ()
    headers: Annotated[
        dict[str, str], "what the files must be asked with (a proxy adds them)"
    ] = Field(default_factory=dict)
    hls: bool = False


type Lookup = Callable[[], Awaitable[Located | None]]
"""Looks a link up. Nothing found is `None`; a lookup that failed raises
`NoSuchStream` with the reason."""


@final
class Source:
    """An item ready to play, until it is discarded."""

    def __init__(self, media: Media, info: MediaInfo, located: Located) -> None:
        self.media: Media = media
        self.info: MediaInfo = info
        self.title: str | None = located.title
        """What the media calls itself, when the lookup knows."""
        self.subtitle_files: tuple[SubtitleFile, ...] = located.subtitles
        self._on_discard: list[Callable[[], None]] = []
        self._discarded = False

    @property
    def address(self) -> str:
        return self.media.url

    @property
    def duration(self) -> float | None:
        """Length in seconds, or None when unknown (a live source)."""
        return self.media.duration

    def when_discarded(self, callback: Callable[[], None]) -> None:
        """Call `callback` once the item is done with; at once if it is already."""
        if self._discarded:
            callback()
        else:
            self._on_discard.append(callback)

    def discard(self) -> None:
        """Nothing plays this any more. Any number of times."""
        self._discarded = True
        told, self._on_discard = self._on_discard, []
        for callback in told:
            callback()
