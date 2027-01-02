"""The subtitles of the item being played: what it has, and which are on screen."""

import asyncio
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import final

from strawberry_cord import Playback, Subtitles

from strawberry_remote.common.logs import get_logger
from strawberry_remote.media import Source
from strawberry_remote.models import Settings, SubtitlesOut, SubtitleTrackOut
from strawberry_remote.subtitles.constants import AUTO, OFF, READY_WAIT_SECONDS
from strawberry_remote.subtitles.discovery import beside, from_extension, inside
from strawberry_remote.subtitles.reading import SubtitleUnavailable, read
from strawberry_remote.subtitles.tracks import SubtitleTrack, choose

logger = get_logger("subtitles")


@final
class CurrentSubtitles:
    """Offers an item's tracks, reads the chosen one and has the player draw it."""

    def __init__(
        self,
        *,
        settings: Callable[[], Settings],
        changed: Callable[[], None],
        failed: Callable[[str], None],
    ) -> None:
        self._settings = settings
        self._changed = changed
        self._failed = failed
        self._asked: tuple[str, str] | None = None
        """A track picked by hand, and the item it was picked for: kept when the
        stream is opened again under it."""
        self._item: str | None = None
        self._source: Source | None = None
        self._beside: list[SubtitleTrack] = []
        self._unreadable: set[str] = set()
        self._read: dict[str, Subtitles] = {}
        self._selected: SubtitleTrack | None = None
        self._task: asyncio.Task[None] | None = None
        self._playback: Playback | None = None
        self._unwatch: Callable[[], None] | None = None

    @property
    def mode(self) -> str:
        """ "auto", "off", or the id of the track asked for."""
        if self._asked is not None and self._asked[0] == self._item:
            return self._asked[1]
        return self._settings().subtitles

    @property
    def tracks(self) -> list[SubtitleTrack]:
        """What the item has: made by people first, then recognised speech."""
        if self._source is None:
            return []
        offered = from_extension(
            self._source.subtitle_files, self._settings().subtitle_languages
        )
        found = [*offered, *self._beside, *inside(self._source.info.subtitles)]
        return sorted(
            (t for t in found if t.id not in self._unreadable),
            key=lambda t: t.automatic,
        )

    async def open(self, item: str, source: Source, file: Path | None) -> None:
        """Find the item's tracks and start reading the one to show."""
        self.close()
        self._item, self._source = item, source
        if file is not None:
            found = await asyncio.to_thread(beside, file)
            if self._source is not source:
                return
            self._beside = found
        tracks = self.tracks
        logger.info(
            "{} subtitle tracks: {}",
            len(tracks),
            ", ".join(t.id for t in tracks) or "none",
        )
        self._select()

    async def ready(
        self, unless: asyncio.Future[str], wait: float = READY_WAIT_SECONDS
    ) -> Subtitles | None:
        """What to start playing with: the chosen track, if it is read within `wait`
        (and nothing ends the item first)."""
        if self._task is not None:
            _ = await asyncio.wait(
                {self._task, unless},
                timeout=wait,
                return_when=asyncio.FIRST_COMPLETED,
            )
        return self._wanted()

    def follow(self, playback: Playback) -> None:
        """The item plays on `playback`: what is chosen from now on goes there."""
        self._playback = playback
        self._unwatch = playback.watch_subtitles(self._refused)
        self._show()

    def close(self) -> None:
        """The item is over."""
        if self._task is not None:
            _ = self._task.cancel()
        if self._unwatch is not None:
            self._unwatch()
        self._item = self._source = self._selected = None
        self._task = self._playback = self._unwatch = None
        self._beside, self._unreadable, self._read = [], set(), {}

    def choose(self, mode: str) -> None:
        """Show a track by its id; `SubtitleUnavailable` if the item has no such one."""
        if self._item is None:
            raise SubtitleUnavailable("nothing is playing")
        if not any(t.id == mode for t in self.tracks):
            raise SubtitleUnavailable("no such subtitle track")
        self._asked = (self._item, mode)
        self._select()

    def defaults_changed(self) -> None:
        """ "auto", "off" or the languages were set: they apply to this item too."""
        self._asked = None
        if self._item is not None:
            self._select()

    def view(self) -> SubtitlesOut | None:
        """What the state shows, or None when nothing is playing."""
        if self._source is None:
            return None
        return SubtitlesOut(
            tracks=[
                SubtitleTrackOut(
                    id=t.id,
                    label=t.label,
                    language=t.language,
                    forced=t.forced,
                    default=t.default,
                )
                for t in self.tracks
            ],
            selected=None if self._selected is None else self._selected.id,
            mode=self.mode,
            loading=self._selected is not None and self._selected.id not in self._read,
        )

    def _select(self) -> None:
        mode, tracks = self.mode, self.tracks
        wanted = choose(tracks, self._languages(), mode)
        if mode not in (AUTO, OFF) and wanted is None:
            self._asked = None  # it could not be read, or this item has it no more
            wanted = choose(tracks, self._languages(), self.mode)
        if wanted is not None and wanted == self._selected:
            return
        logger.info("subtitles {}: {}", mode, "none" if wanted is None else wanted.id)
        if self._task is not None:
            _ = self._task.cancel()
            self._task = None
        self._selected = wanted
        if wanted is not None and wanted.id not in self._read:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._fetch(wanted))
        else:
            self._show()
        self._changed()

    def _languages(self) -> Sequence[str]:
        return self._settings().subtitle_languages

    def _wanted(self) -> Subtitles | None:
        return None if self._selected is None else self._read.get(self._selected.id)

    def _show(self) -> None:
        if self._playback is not None:
            self._playback.show_subtitles(self._wanted())

    async def _fetch(self, track: SubtitleTrack) -> None:
        try:
            self._read[track.id] = await read(track)
        except SubtitleUnavailable as exc:
            self._drop(track, str(exc))
        except Exception as exc:
            logger.exception("reading subtitle track {} failed", track.id)
            self._drop(track, type(exc).__name__)
        else:
            self._show()
            self._changed()

    def _refused(self, why: str) -> None:
        """The player cannot draw what it was given, and plays without."""
        if self._selected is not None:
            self._drop(self._selected, why)

    def _drop(self, track: SubtitleTrack, why: str) -> None:
        logger.warning("no subtitles from {}: {}", track.id, why)
        self._unreadable.add(track.id)
        self._selected = None
        self._failed(f"{track.label} subtitles cannot be shown: {why}")
        self._show()
        self._changed()
