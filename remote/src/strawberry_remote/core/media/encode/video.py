"""Opening the video encoder, and shaping what it emits for the wire."""

from __future__ import annotations

import fractions
import os

from av import VideoCodecContext
from av.rational import AVRational

from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.containers.annexb import split_annex_b
from strawberry_remote.core.media.encode.constants import (
    DEFAULT_BITRATE,
    DEFAULT_FRAMERATE,
    ENCODER_THREADS,
    RATE_CONTROL_WINDOW_MS,
    SVT_PRESET,
)
from strawberry_remote.core.media.frames import VideoPayload
from strawberry_remote.core.media.typed_av import video_context


def codec_family(name: str) -> str:
    """Group encoder names, so h264/hevc compare equal to their libx forms."""
    name = name.lower()
    if name.startswith(("h264", "avc", "libx264")):
        return "h264"
    if name.startswith(("h265", "hevc", "libx265")):
        return "hevc"
    if name.startswith(("av1", "libsvtav1", "libaom", "libdav1d")):
        return "av1"
    if name.startswith(("vp9", "libvpx-vp9")):
        return "vp9"
    if name.startswith(("vp8", "libvpx")):
        return "vp8"
    return name


def _pairs(args: tuple[str, ...]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    index = 0
    while index + 1 < len(args):
        flag = args[index]
        if flag.startswith("-"):
            name = flag.lstrip("-")
            if "=" in name:
                name, _, value = name.partition("=")
                out.append((name, value))
                index += 1
                continue
            out.append((name, args[index + 1]))
            index += 2
            continue
        index += 1
    return out


def encoder_options(
    codec: VideoCodec,
    preset: int | None = None,
    crf: int | None = None,
    bitrate: int = 0,
    fps: int = DEFAULT_FRAMERATE,
    profile: str | None = None,
) -> dict[str, str]:
    """Encoder-private options, from the codec table's ffmpeg CLI flags."""
    known = {
        "preset",
        "crf",
        "tune",
        "profile",
        "profile:v",
        "x264-params",
        "x265-params",
        "bf",
        "rc",
        "deadline",
        "cpu-used",
        "lag-in-frames",
        "auto-alt-ref",
        "row-mt",
        "error-resilient",
        "qmin",
        "qmax",
        "forced-idr",
        "spatial-aq",
        "lag-frames",
        "usage",
        "speed",
        "la-depth",
        "sc-detection",
        "cq-level",
    }
    options = {
        name.replace("_", "-"): value
        for name, value in _pairs(codec.encoder_args)
        if name in known
    }
    for cli_only in ("b:v", "b", "crf"):
        _ = options.pop(cli_only, None)
    kbps = max(1, (bitrate or DEFAULT_BITRATE) // 1000)
    buf_ms = int(fps and RATE_CONTROL_WINDOW_MS / max(fps, 1))
    keyint = max(1, int(fps) or codec.keyint)
    fields = {
        "bitrate_kbps": kbps,
        "bitrate_bps": kbps * 1000,
        "buf_kb": max(1, kbps * buf_ms // 1000),
        "buf_ms": buf_ms,
        "half_buf_ms": max(1, buf_ms // 2),
        "fps": fps,
        "keyint": keyint,
    }
    options.update({k: v.format(**fields) for k, v in codec.quality.items()})
    if preset is not None:
        options["preset"] = str(preset)
    elif codec.encoder.startswith("libsvtav1"):
        options["preset"] = str(SVT_PRESET)
    if crf is not None:
        options["crf"] = str(crf)
    profile = profile or codec.default_profile
    overrides = codec.profiles.get(profile)
    if overrides:
        options.update({k: v.format(**fields) for k, v in overrides.items()})
    return options


def lead_with_aud(codec: VideoCodec, nalus: list[bytes]) -> None:
    """Put an access unit delimiter in front when the encoder did not."""
    if codec.nal is None:
        return
    delimiter = bytes((codec.nal.access_unit_delimiter << codec.nal.shift, 1))
    first = nalus[0] if nalus else None
    if first and codec.nal.type(first) == codec.nal.access_unit_delimiter:
        return
    nalus.insert(0, delimiter)


def packetizer_input(codec: VideoCodec, payload: bytes) -> VideoPayload:
    """Shape an encoded packet the way the packetizers expect it."""
    if codec.nal is None:
        return payload
    nalus = split_annex_b(payload)
    lead_with_aud(codec, nalus)
    return nalus


def open_video_encoder(
    codec: VideoCodec,
    *,
    width: int,
    height: int,
    framerate: int,
    time_base: AVRational | fractions.Fraction,
    bitrate: int | None = None,
    bitrate_max: int | None = None,
    preset: int | None = None,
    crf: int | None = None,
    profile: str | None = None,
) -> tuple[VideoCodecContext, dict[str, str]]:
    """The encoder a stream is sent with, and the options it was given."""
    out_rate = fractions.Fraction(framerate)
    encoder = video_context(codec.encoder, "w")
    encoder.width = width
    encoder.height = height
    encoder.pix_fmt = "yuv420p"
    encoder.time_base = time_base
    encoder.framerate = out_rate
    encoder.gop_size = max(1, int(framerate) or codec.keyint)
    encoder.thread_count = max(1, min(os.cpu_count() or 1, ENCODER_THREADS))
    options = encoder_options(
        codec,
        preset,
        crf,
        bitrate=bitrate or 0,
        fps=framerate,
        profile=profile,
    )
    options_cq = bool(codec.quality) or crf is not None
    if options:
        encoder.options = options
    if bitrate:
        if not options_cq:
            encoder.bit_rate = bitrate
            if bitrate_max and "-maxrate" in codec.bitrate_args:
                encoder.max_bit_rate = bitrate_max
                encoder.rc_buffer_size = max(1, int(bitrate * 2 / max(framerate, 1)))
    return encoder, options
