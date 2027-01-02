"""Typed views of PyAV calls whose stubs say less than the calls return."""

from typing import Literal, Protocol, cast

import av
from av import AudioCodecContext, AudioFrame, VideoCodecContext, VideoFrame
from PIL import Image

from strawberry_remote.core.media.source.types import Decoder, Encoder


class _ImageSource(Protocol):
    def to_image(self) -> Image.Image: ...


def video_context(name: str, mode: Literal["r", "w"]) -> VideoCodecContext:
    """A new codec context for `name`, which must be a video codec."""
    context = av.CodecContext.create(name, mode)
    if not isinstance(context, VideoCodecContext):
        raise TypeError(f"{name} is not a video codec")
    return context


def as_video_encoder(context: VideoCodecContext) -> Encoder[VideoFrame]:
    return cast("Encoder[VideoFrame]", context)


def as_video_decoder(context: VideoCodecContext) -> Decoder[VideoFrame]:
    return cast("Decoder[VideoFrame]", context)


def as_audio_encoder(context: AudioCodecContext) -> Encoder[AudioFrame]:
    return cast("Encoder[AudioFrame]", context)


def as_audio_decoder(context: AudioCodecContext) -> Decoder[AudioFrame]:
    return cast("Decoder[AudioFrame]", context)


def image_of(frame: VideoFrame) -> Image.Image:
    return cast("_ImageSource", frame).to_image()
