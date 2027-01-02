"""The subtitles of the item being played, as the controller uses them."""

from collections.abc import Callable
from pathlib import Path
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import Source
from strawberry_remote.models import Settings, SubtitlesOut, SubtitleTrackOut
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.subtitles.session import SubtitleSession, SubtitleUnavailable

logger = get_logger("subtitles")


@final
class CurrentSubtitles:
    """Holds the session of the item playing and remembers an explicit choice."""

    def __init__(
        self, changed: Callable[[], None], redrawn: Callable[[], None]
    ) -> None:
        self._changed: Callable[[], None] = changed
        self._redrawn: Callable[[], None] = redrawn
        self._session: SubtitleSession | None = None
        self._asked: tuple[str, str] | None = None

    async def attach(self, entry: Entry, source: Source, settings: Settings) -> None:
        """Find the item's tracks and hand the source what draws them."""
        self.detach()
        asked = self._asked
        mode = asked[1] if asked is not None and asked[0] == entry.item.id else None
        session = SubtitleSession(
            mode=mode or settings.subtitles,
            languages=settings.subtitle_languages,
            changed=self._changed,
            redrawn=self._redrawn,
        )
        self._session = session
        media = Path(entry.target) if entry.item.kind == "file" else None
        await session.open(
            media=media,
            offered=source.subtitle_files,
            inside=source.probe.subtitles,
            live=source.cues,
        )
        if session.tracks:
            source.overlay = session.burner

    def detach(self) -> None:
        """The item is over: stop reading and drawing."""
        if self._session is not None:
            self._session.close()
        self._session = None

    def choose(self, entry_id: str | None, mode: str) -> None:
        """Show another track of the item playing; `SubtitleUnavailable` if none."""
        if self._session is None or entry_id is None:
            raise SubtitleUnavailable("nothing is playing")
        self._session.choose(mode)
        self._asked = (entry_id, mode)
        logger.info("subtitles for {} set to {}", entry_id, mode)

    def settings_changed(self, settings: Settings) -> None:
        """The defaults moved: apply them to the item playing."""
        if self._session is None:
            return
        self._session.languages = tuple(settings.subtitle_languages)
        self._asked = None
        self._session.choose(settings.subtitles)

    def view(self) -> SubtitlesOut | None:
        """What the state shows, or None when nothing is playing."""
        session = self._session
        if session is None:
            return None
        picked = session.selected
        return SubtitlesOut(
            tracks=[
                SubtitleTrackOut(
                    id=t.id,
                    label=t.label,
                    language=t.language,
                    forced=t.forced,
                    default=t.default,
                )
                for t in session.tracks
            ],
            selected=picked.id if picked is not None else None,
            mode=session.mode,
            loading=session.loading,
        )
