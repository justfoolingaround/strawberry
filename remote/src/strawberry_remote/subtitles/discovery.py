"""Finding the subtitle tracks that go with an item, wherever they are kept."""

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from strawberry_cord import SubtitleInfo

import strawberry_remote.subtitles.constants as c
from strawberry_remote.common.logs import get_logger
from strawberry_remote.media import SubtitleFile
from strawberry_remote.subtitles.tracks import (
    SubtitleTrack,
    is_forced,
    language_of,
    match_sidecars,
    primary,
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


def from_extension(
    files: Sequence[SubtitleFile], languages: Sequence[str] = ()
) -> list[SubtitleTrack]:
    """The subtitle files a lookup came with (a torrent's, say). Machine translations
    only into `languages` that nothing better is in."""
    wanted = {primary(language) for language in languages}
    found: list[SubtitleTrack] = []
    covered: set[str | None] = set()
    for number, file in enumerate(files, start=1):
        language = file.language or language_of(file.name)
        if file.made == "translation":
            if primary(language) not in wanted - covered:
                continue
        else:
            covered.add(primary(language))
        track = _track(number, file.name, file.url, "extension", language)
        found.append(
            track.model_copy(
                update={
                    "label": track.label + c.MADE_BY[file.made],
                    "format": file.format or track.format,
                    "forced": file.forced or is_forced(file.name),
                    "automatic": file.made != "people",
                    "headers": file.headers,
                }
            )
        )
    return found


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


def inside(streams: Sequence[SubtitleInfo]) -> list[SubtitleTrack]:
    """The text subtitle streams of the media itself (bitmap ones have no text)."""
    return [
        SubtitleTrack(
            id=f"embedded-{stream.index}",
            label=_label(stream, number),
            language=stream.language,
            format=stream.codec,
            forced=stream.forced,
            default=stream.default,
            source="embedded",
            location=f"{c.STREAM}{stream.index}",
        )
        for number, stream in enumerate(streams, start=1)
        if stream.text
    ]


def _label(stream: SubtitleInfo, number: int) -> str:
    """The language's name, with the stream's own title when that tells more."""
    title = stream.title
    named = track_label(
        stream.language, title or f"Track {number}", forced=stream.forced
    )
    if stream.language and title and title.lower() not in named.lower():
        return f"{named} - {title}"
    return named
