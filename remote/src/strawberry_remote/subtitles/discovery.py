"""Finding the subtitle tracks that go with an item, wherever they are kept."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import av
from av.error import FFmpegError

import strawberry_remote.core.media.subtitles.constants as c
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import SubtitleFile
from strawberry_remote.core.media.subtitles import (
    SubtitleTrack,
    embedded_tracks,
    is_forced,
    language_of,
    match_sidecars,
    track_label,
)

logger = get_logger("subtitles")


def _track(
    number: int,
    name: str,
    location: str,
    source: Literal["sidecar", "extension"],
    language: str | None,
) -> SubtitleTrack:
    forced = is_forced(name)
    return SubtitleTrack(
        id=f"{source}-{number}",
        label=track_label(language, name, forced=forced),
        language=language,
        format=Path(name).suffix.lower().lstrip("."),
        forced=forced,
        source=source,
        location=location,
    )


def from_extension(files: Sequence[SubtitleFile]) -> list[SubtitleTrack]:
    """The subtitle files a lookup came with (a torrent's, say)."""
    return [
        _track(
            number,
            file.name,
            file.url,
            "extension",
            file.language or language_of(file.name),
        ).model_copy(update={"forced": file.forced or is_forced(file.name)})
        for number, file in enumerate(files, start=1)
    ]


def beside(media: Path) -> list[SubtitleTrack]:
    """Subtitle files in the media's folder, and its `Subs` folders, named for it."""
    folder = media.parent
    found: list[Path] = []
    try:
        for path in folder.iterdir():
            if path.is_file():
                found.append(path)
            elif path.is_dir() and path.name.lower() in c.SUBDIRECTORIES:
                found.extend(p for p in path.iterdir() if p.is_file())
    except OSError as exc:
        logger.warning("could not list {} for subtitle files: {}", folder.name, exc)
        return []
    return [
        _track(number, path.name, str(path), "sidecar", language_of(path.name))
        for number, path in enumerate(sorted(match_sidecars(media, found)), start=1)
    ]


async def inside_file(media: Path) -> list[SubtitleTrack]:
    """The text subtitle streams of a media file, read off the event loop."""

    def read() -> list[SubtitleTrack]:
        with av.open(str(media)) as container:
            return embedded_tracks(container)

    try:
        return await asyncio.to_thread(read)
    except (FFmpegError, OSError) as exc:
        logger.warning("could not read subtitle streams of {}: {}", media.name, exc)
        return []
