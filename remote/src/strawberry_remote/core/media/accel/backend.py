"""What every video encoder here looks like to the pipeline, in process or not."""

import fractions
from dataclasses import dataclass
from typing import Protocol, final

from av import VideoCodecContext, VideoFrame
from av.rational import AVRational

from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.encode.constants import PEAK_BITRATE_FACTOR
from strawberry_remote.core.media.typed_av import as_video_encoder


@final
@dataclass(frozen=True, slots=True)
class Picture:
    """One encoded picture: Annex B bytes, whether it starts a GOP, its pts."""

    annex_b: bytes
    keyframe: bool
    pts: int | None = None


@final
@dataclass(frozen=True)
class EncoderRequest:
    """Everything an encoder is opened with, kept to open another in its place."""

    codec: VideoCodec
    width: int
    height: int
    framerate: int
    time_base: AVRational | fractions.Fraction
    bitrate: int
    bitrate_max: int = 0
    preset: int | None = None
    crf: int | None = None
    profile: str | None = None

    @property
    def peak(self) -> int:
        return self.bitrate_max or int(self.bitrate * PEAK_BITRATE_FACTOR)

    @property
    def buffer_bits(self) -> int:
        """Two pictures' worth of bits: a low-latency VBV."""
        return max(1, self.bitrate * 2 // max(self.framerate, 1))


class VideoEncoder(Protocol):
    """An encoder: pictures in, encoded pictures out in the same order."""

    @property
    def pix_fmt(self) -> str: ...

    @property
    def bit_rate(self) -> int: ...

    def encode(self, frame: VideoFrame | None, /) -> list[Picture]:
        """Encode `frame` (None drains); what is ready now, maybe nothing."""
        ...

    def close(self) -> None: ...


@final
class EncoderFailed(OSError):
    """An encoder outside PyAV stopped working."""


@final
class PyAVEncoder:
    """A PyAV codec context, as a `VideoEncoder`."""

    def __init__(self, context: VideoCodecContext) -> None:
        self.context: VideoCodecContext = context

    @property
    def pix_fmt(self) -> str:
        return self.context.pix_fmt or "yuv420p"

    @property
    def bit_rate(self) -> int:
        return self.context.bit_rate or 0

    def encode(self, frame: VideoFrame | None, /) -> list[Picture]:
        return [
            Picture(bytes(packet), packet.is_keyframe, packet.pts)
            for packet in as_video_encoder(self.context).encode(frame)
        ]

    def close(self) -> None:
        """PyAV frees the context with the object; nothing to do here."""
