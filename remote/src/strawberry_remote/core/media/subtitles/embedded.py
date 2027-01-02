"""Subtitle streams inside a media container: listing them and reading their cues."""

import av
from av.container import InputContainer
from av.stream import Disposition, Stream

import strawberry_remote.core.media.subtitles.constants as c
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.subtitles.cues import Cue, packet_cues
from strawberry_remote.core.media.subtitles.tracks import SubtitleTrack, track_label

logger = get_logger("subtitles")


def _flag(stream: Stream, flag: Disposition) -> bool:
    return bool(stream.disposition & flag)


def _label(
    language: str | None, title: str | None, number: int, *, forced: bool
) -> str:
    """The language's name, with the stream's own title when that tells more."""
    named = track_label(language, title or f"Track {number}", forced=forced)
    if language and title and title.lower() not in named.lower():
        return f"{named} - {title}"
    return named


def embedded_tracks(container: InputContainer) -> list[SubtitleTrack]:
    """The text subtitle streams of `container` (bitmap ones cannot be drawn)."""
    tracks: list[SubtitleTrack] = []
    for number, stream in enumerate(container.streams.subtitles, start=1):
        codec = stream.codec_context.name
        if codec not in c.TEXT_CODECS:
            logger.debug(
                "skipping {} subtitle stream {}: not text", codec, stream.index
            )
            continue
        language = stream.metadata.get("language")
        forced = _flag(stream, Disposition.forced)
        title = stream.metadata.get("title")
        tracks.append(
            SubtitleTrack(
                id=f"embedded-{stream.index}",
                label=_label(language, title, number, forced=forced),
                language=language,
                format=codec,
                forced=forced,
                default=_flag(stream, Disposition.default),
                source="embedded",
                location=f"{c.STREAM}{stream.index}",
            )
        )
    return tracks


def read_embedded(path: str, location: str) -> list[Cue]:
    """Every cue of the stream named by `location` (`stream:<index>`), by reading
    the container once through. Slow for a large file: run it off the event loop."""
    index = int(location.removeprefix(c.STREAM))
    cues: list[Cue] = []
    with av.open(path) as container:
        stream = next(s for s in container.streams.subtitles if s.index == index)
        for packet in container.demux(stream):
            cues.extend(packet_cues(packet))
    return sorted(cues, key=lambda cue: cue.start)
