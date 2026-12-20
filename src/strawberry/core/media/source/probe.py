"""What is in a media file: its streams, rates and length."""

from __future__ import annotations

import fractions
from numbers import Rational
from typing import Annotated, cast

import av
from av import AudioStream, VideoStream
from av.container import InputContainer
from av.error import FFmpegError
from av.rational import AVRational
from av.stream import Stream

from strawberry.common.models import Frozen
from strawberry.core.media.encode.constants import DEFAULT_FRAMERATE
from strawberry.core.media.source.constants import (
    CONTAINER_OPTIONS,
    NTSC_DENOMINATOR_LIMIT,
)
from strawberry.core.media.subtitles.tracks import SubtitleTrack


def open_container(source: str) -> InputContainer:
    """The one place `av.open` is called, so the options cannot be missed."""
    return av.open(source, container_options=dict(CONTAINER_OPTIONS))


def container_seconds(source: str) -> float | None:
    """How long a file or stream says it is, or None if it does not say."""
    try:
        with open_container(source) as container:
            ticks = container.duration
    except (FFmpegError, OSError):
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


def probe_video(stream: VideoStream) -> ProbedVideo:
    rate = as_fraction(stream.average_rate) or fractions.Fraction(DEFAULT_FRAMERATE)
    return ProbedVideo(
        codec=stream.codec_context.name,
        width=stream.codec_context.width,
        height=stream.codec_context.height,
        fps=float(rate),
        frame_rate=_rational(rate),
        duration=_duration(stream),
        bit_rate=stream.codec_context.bit_rate,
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
