"""What is in a media file: its streams, rates and length."""

from __future__ import annotations

import fractions
from numbers import Rational
from typing import Annotated, cast
from urllib.parse import urlsplit

import av
import certifi
from av import AudioStream, VideoStream
from av.container import InputContainer
from av.error import ExitError, FFmpegError
from av.rational import AVRational
from av.stream import Stream

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.core.media.encode.constants import DEFAULT_FRAMERATE
from strawberry_remote.core.media.source.constants import (
    CONTAINER_OPTIONS,
    MICROSECONDS,
    NETWORK_OPEN_SECONDS,
    NETWORK_READ_SECONDS,
    NETWORK_SCHEMES,
    NTSC_DENOMINATOR_LIMIT,
)
from strawberry_remote.core.media.source.errors import SourceStalled
from strawberry_remote.core.media.subtitles.tracks import SubtitleTrack

logger = get_logger("sources.probe")


def is_network(source: str) -> bool:
    """Whether `source` is read over a network (and so can stall), not a file."""
    return urlsplit(source).scheme.lower() in NETWORK_SCHEMES


def host_of(source: str) -> str:
    """Only the host of an address, for messages: never its path or query."""
    return urlsplit(source).hostname or "the network"


def is_stall(error: BaseException) -> bool:
    """Whether `error` is ffmpeg giving up on a read deadline."""
    return isinstance(error, (ExitError, TimeoutError))


def stalled(source: str, seconds: float) -> SourceStalled:
    return SourceStalled(f"nothing arrived from {host_of(source)} for {seconds:.0f}s")


def container_options(source: str) -> dict[str, str]:
    """What every `av.open` of `source` is given: a network source gets a read
    deadline and certificates checked."""
    options = dict(CONTAINER_OPTIONS)
    if not is_network(source):
        return options
    # Without this, HLS media with an ending ffmpeg does not list (`.fmp4`) is refused.
    options["extension_picky"] = "0"
    options["rw_timeout"] = str(round(NETWORK_READ_SECONDS * MICROSECONDS))
    # FFmpeg's TLS finds no certificates of its own: without these every HTTPS
    # open fails verifying, and with verifying off any certificate passes.
    options["tls_verify"], options["ca_file"] = "1", certifi.where()
    return options


def open_container(source: str) -> InputContainer:
    """The one place media is opened for playback. A network source gets open and
    read deadlines; a file waits on its disk."""
    options = container_options(source)
    if not is_network(source):
        return av.open(source, container_options=options)
    try:
        return av.open(
            source,
            container_options=options,
            timeout=(NETWORK_OPEN_SECONDS, NETWORK_READ_SECONDS),
        )
    except FFmpegError as exc:
        if not is_stall(exc):
            raise
        logger.warning(
            "{} sent nothing within {:.0f}s of being opened",
            host_of(source),
            NETWORK_OPEN_SECONDS,
        )
        raise stalled(source, NETWORK_OPEN_SECONDS) from None


def container_seconds(source: str) -> float | None:
    """How long a file or stream says it is, or None if it does not say."""
    try:
        with open_container(source) as container:
            ticks = container.duration
    except (FFmpegError, OSError, SourceStalled) as exc:
        logger.debug("no length for a source ({})", type(exc).__name__)
        return None
    return ticks / av.time_base if ticks else None


def as_fraction(
    value: AVRational | fractions.Fraction | float | None,
) -> fractions.Fraction | None:
    if value is None:
        return None
    if isinstance(value, fractions.Fraction):
        return value
    if isinstance(value, (int, float)):
        return fractions.Fraction(value).limit_denominator(NTSC_DENOMINATOR_LIMIT)
    try:
        return fractions.Fraction(cast("Rational", cast("object", value)))
    except (TypeError, ValueError):
        return None


def first_time_base(
    preferred: AVRational | None, fallback: AVRational | None
) -> AVRational | None:
    return preferred if preferred is not None else fallback


def _ticks_to_seconds(ticks: int, time_base: AVRational | None) -> float | None:
    if time_base is None:
        return None
    return float(ticks * time_base)


class ProbedVideo(Frozen):
    """One video stream, as the container describes it."""

    codec: str
    width: int
    height: int
    fps: float
    frame_rate: Annotated[
        str, "The same rate as `numerator/denominator`, the spelling ffprobe uses."
    ]
    duration: float | None
    bit_rate: int | None
    b_frames: Annotated[
        bool, "pictures arrive out of presentation order (it cannot pass through)"
    ] = False
    pixel_format: Annotated[str | None, "as ffmpeg names it: yuv420p, yuv420p10le"] = (
        "yuv420p"
    )


class ProbedAudio(Frozen):
    """One audio stream."""

    codec: str
    sample_rate: int
    channels: int
    duration: float | None
    bit_rate: int | None


class Probe(Frozen):
    """What a source holds."""

    video: tuple[ProbedVideo, ...]
    audio: tuple[ProbedAudio, ...]
    container_duration: Annotated[
        float | None, "what the container's header says; streams often say nothing"
    ] = None
    subtitles: Annotated[
        tuple[SubtitleTrack, ...], "the text subtitle streams inside it"
    ] = ()


def _rational(rate: fractions.Fraction) -> str:
    """A frame rate as `numerator/denominator`."""
    return f"{rate.numerator}/{rate.denominator}"


def video_bitrate(stream: VideoStream, container: InputContainer) -> int | None:
    """The stream's bitrate, or the whole file's (a ceiling on it) where the
    stream records none, as Matroska and WebM often do. None for a live source."""
    return stream.codec_context.bit_rate or container.bit_rate or None


def probe_video(stream: VideoStream, container: InputContainer) -> ProbedVideo:
    rate = as_fraction(stream.average_rate) or fractions.Fraction(DEFAULT_FRAMERATE)
    return ProbedVideo(
        codec=stream.codec_context.name,
        width=stream.codec_context.width,
        height=stream.codec_context.height,
        fps=float(rate),
        frame_rate=_rational(rate),
        duration=_duration(stream),
        bit_rate=video_bitrate(stream, container),
        b_frames=bool(stream.codec_context.has_b_frames),
        pixel_format=stream.codec_context.pix_fmt,
    )


def probe_container_duration(container: InputContainer) -> float | None:
    """The length in the container's header, or None (live and open-ended sources)."""
    ticks = container.duration
    return ticks / av.time_base if ticks and ticks > 0 else None


def probe_audio(stream: AudioStream) -> ProbedAudio:
    return ProbedAudio(
        codec=stream.codec_context.name,
        sample_rate=stream.codec_context.sample_rate,
        channels=stream.codec_context.channels,
        duration=_duration(stream),
        bit_rate=stream.codec_context.bit_rate,
    )


def _duration(stream: Stream) -> float | None:
    if stream.duration is None:
        return None
    return _ticks_to_seconds(stream.duration, stream.time_base)


def available() -> bool:
    return True
