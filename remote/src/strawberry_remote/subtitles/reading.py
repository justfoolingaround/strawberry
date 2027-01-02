"""Reading a subtitle track, wherever it is kept, into what the player draws."""

import asyncio
from http import HTTPStatus
from pathlib import Path

import aiohttp
from strawberry_cord import SubtitleFile, Subtitles, SubtitleStream

import strawberry_remote.subtitles.constants as c
from strawberry_remote.subtitles.tracks import SubtitleTrack


class SubtitleUnavailable(Exception):
    """A subtitle track could not be read; the message says why."""


async def read(track: SubtitleTrack) -> Subtitles:
    """`track` ready to be drawn: read whole, or named inside the media."""
    if track.source == "embedded":
        return SubtitleStream(index=int(track.location.removeprefix(c.STREAM)))
    kind = c.FORMATS.get(track.format)
    if kind is None:
        raise SubtitleUnavailable(f"cannot show {track.format} subtitles")
    data = (
        await _download(track.location, track.headers)
        if track.source == "extension"
        else await asyncio.to_thread(_read_file, Path(track.location))
    )
    return SubtitleFile(data=data, format=kind)


def _read_file(path: Path) -> bytes:
    try:
        if path.stat().st_size > c.MAX_FILE_BYTES:
            raise SubtitleUnavailable("the subtitle file is too large")
        return path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise SubtitleUnavailable(f"could not read the file ({reason})") from exc


async def _download(url: str, headers: dict[str, str]) -> bytes:
    timeout = aiohttp.ClientTimeout(total=c.FETCH_TIMEOUT_SECONDS)
    try:
        async with (
            aiohttp.ClientSession(timeout=timeout, headers=headers) as http,
            http.get(url) as response,
        ):
            if response.status != HTTPStatus.OK:
                raise SubtitleUnavailable(f"the site answered {response.status}")
            data = bytearray()
            async for chunk in response.content.iter_any():
                data += chunk
                if len(data) > c.MAX_FILE_BYTES:
                    raise SubtitleUnavailable("the subtitle file is too large")
    except (aiohttp.ClientError, TimeoutError) as exc:
        # aiohttp messages can carry the signed address: name the failure only
        reason = type(exc).__name__
        raise SubtitleUnavailable(f"could not download them ({reason})") from exc
    return bytes(data)
