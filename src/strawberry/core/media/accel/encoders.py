"""Opening an H.264 encoder that runs on a GPU or media block."""

import fractions
from collections.abc import Mapping

from av import VideoCodecContext
from pydantic import Field

from strawberry.common.models import Frozen
from strawberry.core.media.accel.backend import EncoderRequest
from strawberry.core.media.accel.constants import (
    DEVICE_PIXEL_FORMAT,
    HARDWARE_PROFILE,
    NVENC_H264,
    QSV_H264,
    V4L2_DECLARED_FPS,
    V4L2_ENCODE_BUFFERS,
    V4L2_H264,
    V4L2_PROFILE,
    V4L2_RATE_LIMIT_PIXELS,
)
from strawberry.core.media.typed_av import video_context

HARDWARE_ENCODERS = (V4L2_H264, NVENC_H264, QSV_H264)
"""The in-process hardware encoders this module knows how to set up."""


class EncoderSetup(Frozen):
    """What one hardware encoder is told, for one picture size and rate."""

    declared_fps: int
    bit_rate: int
    max_bit_rate: int | None
    buffer_bits: int | None
    profile: str | None
    pix_fmt: str = "yuv420p"
    options: Mapping[str, str] = Field(default_factory=dict)


def _v4l2_setup(request: EncoderRequest) -> EncoderSetup:
    """The VideoCore refuses rates above its level limit, yet encodes faster than
    that: declare 30 and scale the bitrate so each picture gets its share."""
    declared = request.framerate
    if request.width * request.height > V4L2_RATE_LIMIT_PIXELS:
        declared = min(declared, V4L2_DECLARED_FPS)
    share = fractions.Fraction(declared, max(request.framerate, 1))
    return EncoderSetup(
        declared_fps=declared,
        bit_rate=int(request.bitrate * share),
        max_bit_rate=None,
        buffer_bits=None,
        profile=V4L2_PROFILE,
        options={"num_capture_buffers": str(V4L2_ENCODE_BUFFERS)},
    )


def hardware_setup(name: str, request: EncoderRequest) -> EncoderSetup:
    """The settings `name` needs to make a low-latency stream without B-frames."""
    if name == V4L2_H264:
        return _v4l2_setup(request)
    if name == NVENC_H264:
        options = {
            "preset": "p4",
            "tune": "ll",
            "rc": "cbr",
            "zerolatency": "1",
            "forced-idr": "1",
            "delay": "0",
            "profile": HARDWARE_PROFILE,
        }
    elif name == QSV_H264:
        options = {
            "preset": "veryfast",
            "look_ahead": "0",
            "async_depth": "1",
            "forced_idr": "1",
            "profile": HARDWARE_PROFILE,
        }
    else:
        raise ValueError(f"no hardware setup for encoder {name!r}")
    return EncoderSetup(
        declared_fps=request.framerate,
        bit_rate=request.bitrate,
        max_bit_rate=request.peak,
        buffer_bits=request.buffer_bits,
        profile=None,
        pix_fmt=DEVICE_PIXEL_FORMAT.get(name, "yuv420p"),
        options=options,
    )


def open_hardware_encoder(
    name: str, request: EncoderRequest
) -> tuple[VideoCodecContext, EncoderSetup]:
    """An encoder context for `name`, configured but not yet opened."""
    setup = hardware_setup(name, request)
    encoder = video_context(name, "w")
    encoder.width = request.width
    encoder.height = request.height
    encoder.pix_fmt = setup.pix_fmt
    encoder.time_base = request.time_base
    encoder.framerate = fractions.Fraction(setup.declared_fps)
    encoder.gop_size = max(1, request.framerate)
    encoder.max_b_frames = 0
    encoder.bit_rate = setup.bit_rate
    if setup.max_bit_rate is not None:
        encoder.max_bit_rate = setup.max_bit_rate
    if setup.buffer_bits is not None:
        encoder.rc_buffer_size = setup.buffer_bits
    if setup.profile is not None:
        encoder.profile = setup.profile
    encoder.options = dict(setup.options)
    return encoder, setup
