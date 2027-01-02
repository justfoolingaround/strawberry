"""Opening the encoder a stream asked for, or the software one when it cannot."""

from dataclasses import dataclass
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.accel.backend import (
    EncoderRequest,
    PyAVEncoder,
    VideoEncoder,
)
from strawberry_remote.core.media.accel.constants import SOFTWARE
from strawberry_remote.core.media.accel.encoders import open_hardware_encoder
from strawberry_remote.core.media.accel.external import SystemEncoder, system_name
from strawberry_remote.core.media.encode.video import codec_family, open_video_encoder

logger = get_logger("sources")


@final
@dataclass(frozen=True)
class OpenedEncoder:
    """An open encoder, which one it is, and the options it took."""

    encoder: VideoEncoder
    name: str
    options: dict[str, str]
    hardware: bool


def open_software(request: EncoderRequest) -> OpenedEncoder:
    """The codec table's own encoder."""
    context, options = open_video_encoder(
        request.codec,
        width=request.width,
        height=request.height,
        framerate=request.framerate,
        time_base=request.time_base,
        bitrate=request.bitrate or None,
        bitrate_max=request.bitrate_max or None,
        preset=request.preset,
        crf=request.crf,
        profile=request.profile,
    )
    return OpenedEncoder(
        PyAVEncoder(context), request.codec.encoder, options, hardware=False
    )


def open_named(request: EncoderRequest, name: str) -> OpenedEncoder:
    """`name`'s hardware encoder, opened; raises when it will not open."""
    outside = system_name(name)
    if outside is not None:
        return OpenedEncoder(SystemEncoder(outside, request), name, {}, hardware=True)
    context, setup = open_hardware_encoder(name, request)
    context.open()
    return OpenedEncoder(PyAVEncoder(context), name, dict(setup.options), hardware=True)


def open_encoder(request: EncoderRequest, name: str) -> OpenedEncoder:
    """`name`'s encoder, opened, when it makes this codec; else software."""
    if name == SOFTWARE:
        return open_software(request)
    made = codec_family(system_name(name) or name)
    if made != codec_family(request.codec.name) or not request.bitrate:
        logger.info(
            "{} does not make {} here; encoding in software", name, request.codec.name
        )
        return open_software(request)
    try:
        return open_named(request, name)
    except Exception as exc:
        logger.warning("{} did not open ({}); encoding in software", name, exc)
        return open_software(request)
