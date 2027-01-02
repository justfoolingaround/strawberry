"""The subtitles of the item being played, and which of them is on screen."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import final

import aiohttp

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import SubtitleFile
from strawberry_remote.core.media.subtitles import (
    CueIndex,
    LiveCues,
    SubtitleBurner,
    SubtitleTrack,
    choose,
    parse,
    read_embedded,
)
from strawberry_remote.core.media.subtitles.constants import STREAM
from strawberry_remote.core.media.subtitles.cues import CueSource
from strawberry_remote.subtitles.constants import (
    AUTO,
    FETCH_TIMEOUT_SECONDS,
    MAX_FILE_BYTES,
    OFF,
    READY_WAIT_SECONDS,
)
from strawberry_remote.subtitles.discovery import beside, from_extension, inside_file

logger = get_logger("subtitles")


class SubtitleUnavailable(Exception):
    """A subtitle track could not be read; the message says why."""


@final
class SubtitleSession:
    """Offers the tracks of one item, reads the chosen one and shows it."""

    def __init__(
        self,
        *,
        mode: str,
        languages: Sequence[str],
        changed: Callable[[], None],
        redrawn: Callable[[], None] = lambda: None,
    ) -> None:
        self.burner: SubtitleBurner = SubtitleBurner()
        self.mode: str = mode
        self.loading: bool = False
        self.languages: tuple[str, ...] = tuple(languages)
        self._changed: Callable[[], None] = changed
        self._redrawn: Callable[[], None] = redrawn
        self._tracks: list[SubtitleTrack] = []
        self._selected: SubtitleTrack | None = None
        self._media: Path | None = None
        self._cues: dict[str, CueIndex] = {}
        self._live: dict[int, LiveCues] = {}
        self._task: asyncio.Task[None] | None = None

    @property
    def tracks(self) -> tuple[SubtitleTrack, ...]:
        return tuple(self._tracks)

    @property
    def selected(self) -> SubtitleTrack | None:
        return self._selected

    async def open(
        self,
        *,
        media: Path | None,
        offered: Sequence[SubtitleFile],
        inside: Sequence[SubtitleTrack] = (),
        live: Mapping[int, LiveCues] | None = None,
        wait: float = READY_WAIT_SECONDS,
    ) -> None:
        """Find the tracks and start reading the one the mode asks for."""
        self._media = media
        self._live = dict(live or {})
        self._tracks = from_extension(offered)
        if media is not None:
            self._tracks += beside(media)
            self._tracks += await inside_file(media)
        else:
            # a stream's own tracks: only those whose cues are being collected
            self._tracks += [
                t
                for t in inside
                if t.source == "embedded"
                and int(t.location.removeprefix(STREAM)) in self._live
            ]
        logger.info(
            "{} subtitle tracks: {}",
            len(self._tracks),
            ", ".join(t.id for t in self._tracks) or "none",
        )
        self._start(self.mode)
        if self._task is not None:
            _ = await asyncio.wait({self._task}, timeout=wait)

    def choose(self, mode: str) -> None:
        """Show another track (`auto`, `off` or a track id) from now on."""
        if mode not in (AUTO, OFF) and not any(t.id == mode for t in self._tracks):
            raise SubtitleUnavailable(f"no subtitle track {mode!r} for this item")
        self.mode = mode
        self._start(mode)

    def close(self) -> None:
        """Stop reading and stop drawing."""
        if self._task is not None:
            _ = self._task.cancel()
        self.burner.select(None)

    def _start(self, mode: str) -> None:
        if self._task is not None:
            _ = self._task.cancel()
        wanted = choose(self._tracks, self.languages, mode)
        logger.info(
            "subtitles {}: {}", mode, wanted.id if wanted is not None else "none"
        )
        if wanted is None:
            self._show(None, None)
            self._task = None
            return
        streamed = self._streamed(wanted)
        if streamed is not None:
            self._show(wanted, streamed)
            self._task = None
            return
        cached = self._cues.get(wanted.id)
        if cached is not None:
            self._show(wanted, cached)
            self._task = None
            return
        self.loading = True
        self._selected = wanted
        self._changed()
        self._task = asyncio.create_task(self._read(wanted))

    def _streamed(self, track: SubtitleTrack) -> LiveCues | None:
        """The cues being collected for an embedded track of a stream, if it is one."""
        if track.source != "embedded" or self._media is not None:
            return None
        return self._live.get(int(track.location.removeprefix(STREAM)))

    def _show(self, track: SubtitleTrack | None, cues: CueSource | None) -> None:
        self._selected = track
        self.burner.select(cues)
        self._redrawn()
        self._changed()

    async def _read(self, track: SubtitleTrack) -> None:
        try:
            cues = CueIndex(await self._cues_of(track))
        except asyncio.CancelledError:
            raise
        except SubtitleUnavailable as exc:
            logger.warning("{}: {}", track.id, exc)
            self._tracks = [t for t in self._tracks if t.id != track.id]
            self._show(None, None)
        except Exception:
            logger.exception("reading subtitle track {} failed", track.id)
            self._tracks = [t for t in self._tracks if t.id != track.id]
            self._show(None, None)
        else:
            self._cues[track.id] = cues
            self._show(track, cues)
        finally:
            self.loading = False
            self._changed()

    async def _cues_of(self, track: SubtitleTrack):
        if track.source == "embedded":
            if self._media is None:
                raise SubtitleUnavailable("embedded subtitles need a local file")
            return await asyncio.to_thread(
                read_embedded, str(self._media), track.location
            )
        data = (
            await _download(track.location)
            if track.source == "extension"
            else await asyncio.to_thread(_read_file, Path(track.location))
        )
        cues = await asyncio.to_thread(parse, data, track.format)
        if not cues:
            raise SubtitleUnavailable("the file has no subtitles in it")
        return cues


def _read_file(path: Path) -> bytes:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise SubtitleUnavailable("the subtitle file is too large")
        return path.read_bytes()
    except OSError as exc:
        raise SubtitleUnavailable(f"could not read the subtitle file: {exc}") from exc


async def _download(url: str) -> bytes:
    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(url) as response:
                if response.status != HTTPStatus.OK:
                    raise SubtitleUnavailable(
                        f"the subtitle download answered {response.status}"
                    )
                data = bytearray()
                async for chunk in response.content.iter_any():
                    data += chunk
                    if len(data) > MAX_FILE_BYTES:
                        raise SubtitleUnavailable("the subtitle file is too large")
    except (aiohttp.ClientError, TimeoutError) as exc:
        # aiohttp messages can carry the signed address: name the failure only
        reason = type(exc).__name__
        raise SubtitleUnavailable(
            f"could not download the subtitles ({reason})"
        ) from exc
    return bytes(data)
