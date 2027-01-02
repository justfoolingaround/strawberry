"""What a viewer of a sync clip sees and hears: when each flash and beep arrived."""

from __future__ import annotations

from pathlib import Path

import av
import numpy as np
from strawberry_link.tracks import Media

from strawberry.core.media.source.resolved import Located, ResolvedSource

from .fake_discord import ReceivedFrame

LIP_SYNC_SECONDS = 0.08
"""How far apart a flash and its beep may arrive: two frames at 30 fps, about
where people start to notice sound and picture drifting apart."""

IDR_NAL_TYPE = 5
"""The H.264 slice type a decoder can start from."""

WATCHED_SECONDS = 4.5
"""How long the viewer watches: every flash and beep of the clip."""


def starts_a_picture(data: bytes) -> bool:
    """Whether an H.264 access unit holds a key frame (an IDR slice)."""
    return any(
        data[at + 3] & 0x1F == IDR_NAL_TYPE
        for at in range(len(data) - 3)
        if data[at : at + 3] == b"\x00\x00\x01"
    )


def flashes(frames: list[ReceivedFrame]) -> list[float]:
    """When the white frames arrived. A viewer starts at a key frame: what came
    before it (the last of the previous item, still on the wire) is skipped."""
    decoder = av.CodecContext.create("h264", "r")
    found: list[float] = []
    first = next((i for i, f in enumerate(frames) if starts_a_picture(f.data)), 0)
    for frame in frames[first:]:
        for picture in decoder.decode(av.Packet(frame.data)):
            if picture.to_ndarray(format="gray").mean() > 128:
                found.append(frame.arrived)
    return found


def beeps(frames: list[ReceivedFrame]) -> list[float]:
    """When each beep began to arrive."""
    decoder = av.CodecContext.create("opus", "r")
    decoder.sample_rate, decoder.layout = 48000, "stereo"
    found: list[float] = []
    loud = False
    for frame in frames:
        for sound in decoder.decode(av.Packet(frame.data)):
            level = float(np.sqrt((sound.to_ndarray().astype(np.float32) ** 2).mean()))
            if level > 0.05 and not loud:
                found.append(frame.arrived)
            loud = level > 0.05
    return found


def gaps(pictures: list[float], sounds: list[float], marks: int) -> list[float]:
    """For each flash, how long after its beep it arrived (negative: before)."""
    assert len(pictures) == len(sounds) == marks, (
        f"saw {len(pictures)} flashes and heard {len(sounds)} beeps, not {marks}"
    )
    return [p - s for p, s in zip(pictures, sounds, strict=True)]


def apart(video: Path, audio: Path, *, start: float = 0.0) -> Media:
    """Media whose picture and sound are separate files, as a lookup gives."""
    return Media(url=str(video), audio_url=str(audio), title="sync", start=start)


def resolved_apart(video: Path, audio: Path) -> ResolvedSource:
    """The same, as the app's own source."""
    return ResolvedSource(
        "sync", lambda _url, _height: Located(video=str(video), audio=str(audio))
    )
