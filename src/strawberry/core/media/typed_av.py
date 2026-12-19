"""Typed views of PyAV calls whose stubs say less than the calls return."""

from typing import Protocol, cast

from av.audio.codeccontext import AudioCodecContext
from av.audio.frame import AudioFrame
from av.video.codeccontext import VideoCodecContext
from av.video.frame import VideoFrame
from PIL import Image

from strawberry.core.media.source.types import Decoder, Encoder


class _ImageSource(Protocol):
    def to_image(self) -> Image.Image: ...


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
