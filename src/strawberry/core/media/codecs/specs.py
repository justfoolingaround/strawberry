"""
Video codec table.

One place for everything that differs per codec: Discord's RTP payload
types (from the reference client's CodecPayloadType), the ffmpeg encoder,
the davey media transform, and the NAL layout for H26x.

This is the seam for swapping the encoder backend: a future PyAV source
only has to produce frames per `VideoCodec`, packetizers stay as they are.
"""

from dataclasses import dataclass, field
from typing import Annotated

import davey

from strawberry.core.media.codecs.constants import ALIASES, OPUS_PAYLOAD_TYPE


@dataclass(frozen=True)
class NalSpec:
    """How NAL types are read out of the first byte(s) of a NAL unit."""

    shift: int
    mask: int
    header_size: int
    access_unit_delimiter: int
    vcl_types: frozenset[int] = frozenset()
    parameter_set_types: frozenset[int] = frozenset()
    keyframe_types: frozenset[int] = frozenset()

    def type(self, nal: bytes) -> int:
        return (nal[0] >> self.shift) & self.mask


@dataclass(frozen=True)
class WireSpec:
    """A codec as Discord and RTP see it."""

    name: str
    payload_type: int
    rtx_payload_type: int
    priority: int
    davey_codec: "davey.Codec"
    nal: "NalSpec | None"


@dataclass(frozen=True)
class EncoderSpec:
    """A codec as ffmpeg encodes it."""

    encoder: str
    encoder_args: tuple[str, ...]
    container: str
    bitrate_args: tuple[str, ...]
    quality: "dict[str, str]"
    profiles: "dict[str, dict[str, str]]"
    default_profile: str
    keyint: int
    variants: "dict[str, tuple[str, tuple[str, ...]]]"


@dataclass(frozen=True)
class VideoCodec:
    """One video codec: its wire spec and encoder spec, flattened."""

    name: str
    payload_type: int
    rtx_payload_type: int
    encoder: str
    encoder_args: tuple[str, ...]
    davey_codec: "davey.Codec"
    nal: "NalSpec | None" = None
    container: str = "h264"
    priority: int = 1000
    bitrate_args: tuple[str, ...] = ("-b:v", "-maxrate", "-bufsize")
    quality: "dict[str, str]" = field(default_factory=dict)
    profiles: "dict[str, dict[str, str]]" = field(default_factory=dict)
    default_profile: Annotated[str, "The profile used when the caller names none."] = (
        "balanced"
    )
    keyint: int = 60
    variants: "dict[str, tuple[str, tuple[str, ...]]]" = field(default_factory=dict)

    @property
    def wire(self) -> "WireSpec":
        """What negotiation and RTP need: independent of how frames are encoded."""
        return WireSpec(
            self.name,
            self.payload_type,
            self.rtx_payload_type,
            self.priority,
            self.davey_codec,
            self.nal,
        )

    @property
    def encoding(self) -> "EncoderSpec":
        """What ffmpeg needs: independent of how frames travel."""
        return EncoderSpec(
            self.encoder,
            self.encoder_args,
            self.container,
            self.bitrate_args,
            self.quality,
            self.profiles,
            self.default_profile,
            self.keyint,
            self.variants,
        )

    def encoder_for(self, profile: str) -> "tuple[str, tuple[str, ...]]":
        if profile in ("", "software"):
            return self.encoder, self.encoder_args
        try:
            return self.variants[profile]
        except KeyError:
            raise ValueError(f"{self.name} has no {profile} encoder") from None


VIDEO_CODECS: dict[str, VideoCodec] = {
    "H264": VideoCodec(
        name="H264",
        payload_type=105,
        rtx_payload_type=106,
        priority=3000,
        encoder="libx264",
        encoder_args=(
            "-profile:v",
            "baseline",
            "-bsf:v",
            "h264_metadata=aud=insert",
            "-pix_fmt",
            "yuv420p",
            "-bf",
            "0",
            "-force_key_frames",
            "expr:gte(t,n_forced*1)",
            "-forced-idr",
            "1",
            "-preset",
            "veryfast",
            "-tune",
            "zerolatency",
        ),
        davey_codec=davey.Codec.h264,
        container="h264",
        quality={
            "b": "0",
            "crf": "23",
            "x264-params": (
                "vbv-maxrate={bitrate_kbps}:vbv-bufsize={buf_kb}"
                ":keyint={keyint}:min-keyint={keyint}:scenecut=0"
                ":nal-hrd=cbr:sliced-threads=0"
            ),
        },
        profiles={
            "high": {"preset": "medium", "crf": "20"},
            "fast": {"preset": "superfast", "crf": "28"},
        },
        nal=NalSpec(
            shift=0,
            mask=0x1F,
            header_size=1,
            access_unit_delimiter=9,
            vcl_types=frozenset({1, 2, 3, 4, 5}),
            parameter_set_types=frozenset({7, 8}),
            keyframe_types=frozenset({5}),
        ),
        variants={
            "nvenc": (
                "h264_nvenc",
                (
                    "-profile:v",
                    "baseline",
                    "-aud",
                    "1",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "p4",
                    "-spatial-aq",
                    "0",
                    "-temporal-aq",
                    "0",
                ),
            ),
        },
    ),
    "H265": VideoCodec(
        name="H265",
        payload_type=103,
        rtx_payload_type=104,
        priority=2000,
        encoder="libx265",
        encoder_args=(
            "-bsf:v",
            "hevc_metadata=aud=insert",
            "-pix_fmt",
            "yuv420p",
            "-bf",
            "0",
            "-force_key_frames",
            "expr:gte(t,n_forced*1)",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-x265-params",
            "aud=1:repeat-headers=1:bframes=0:scenecut=0",
        ),
        profiles={
            "high": {"preset": "faster", "crf": "20"},
            "fast": {"preset": "ultrafast", "crf": "30"},
        },
        davey_codec=davey.Codec.h265,
        container="hevc",
        nal=NalSpec(
            shift=1,
            mask=0x3F,
            header_size=2,
            access_unit_delimiter=35,
            vcl_types=frozenset(range(0, 32)),
            parameter_set_types=frozenset({32, 33, 34}),
            keyframe_types=frozenset(range(16, 22)),
        ),
        variants={
            "nvenc": (
                "hevc_nvenc",
                (
                    "-pix_fmt",
                    "yuv420p",
                    "-aud",
                    "1",
                    "-preset",
                    "p4",
                    "-spatial-aq",
                    "0",
                    "-temporal-aq",
                    "0",
                    "-tag:v",
                    "hvc1",
                ),
            ),
        },
    ),
    "VP8": VideoCodec(
        name="VP8",
        payload_type=107,
        rtx_payload_type=108,
        priority=4000,
        encoder="libvpx",
        encoder_args=(
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
            "-auto-alt-ref",
            "0",
            "-lag-in-frames",
            "0",
            "-error-resilient",
            "1",
            "-pix_fmt",
            "yuv420p",
        ),
        profiles={
            "high": {"b": "{bitrate_bps}", "crf": "20", "cpu-used": "8"},
            "balanced": {"b": "{bitrate_bps}", "crf": "30", "cpu-used": "12"},
            "fast": {"b": "{bitrate_bps}", "crf": "40", "cpu-used": "16"},
        },
        davey_codec=davey.Codec.vp8,
        container="ivf",
        quality={
            "b": "0",
            "cq-level": "30",
            "rc_buf_sz": "{buf_ms}",
            "rc_buf_initial_sz": "{buf_ms}",
            "rc_buf_optimal_sz": "{half_buf_ms}",
            "rc_max_quantizer": "40",
            "kf_max_q": "40",
            "kf_min_dist": "{keyint}",
            "kf_max_dist": "{keyint}",
        },
    ),
    "VP9": VideoCodec(
        name="VP9",
        payload_type=109,
        rtx_payload_type=110,
        priority=5000,
        encoder="libvpx-vp9",
        encoder_args=(
            "-profile:v",
            "0",
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
            "-row-mt",
            "1",
            "-auto-alt-ref",
            "0",
            "-lag-in-frames",
            "0",
            "-error-resilient",
            "1",
            "-pix_fmt",
            "yuv420p",
        ),
        profiles={
            "high": {"cpu-used": "5", "crf": "24"},
            "fast": {"cpu-used": "8", "crf": "36"},
        },
        davey_codec=davey.Codec.vp9,
        container="ivf",
        quality={
            "b": "0",
            "cq-level": "30",
            "rc_buf_sz": "{buf_ms}",
            "rc_buf_initial_sz": "{buf_ms}",
            "rc_buf_optimal_sz": "{half_buf_ms}",
            "rc_max_quantizer": "40",
            "kf_max_q": "40",
            "kf_min_dist": "{keyint}",
            "kf_max_dist": "{keyint}",
        },
    ),
    "AV1": VideoCodec(
        name="AV1",
        payload_type=101,
        rtx_payload_type=102,
        priority=1000,
        encoder="libsvtav1",
        encoder_args=(
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "12",
            "-force_key_frames",
            "expr:gte(t,n_forced*1)",
        ),
        quality={
            "crf": "35",
            "svtav1-params": (
                "pred-struct=1:buf-sz={buf_ms}:buf-initial-sz={buf_ms}"
                ":buf-optimal-sz={half_buf_ms}:keyint={keyint}:scenecut=0"
            ),
        },
        bitrate_args=(),
        profiles={
            "high": {"preset": "8", "crf": "28"},
            "fast": {"preset": "12", "crf": "42"},
        },
        davey_codec=davey.Codec.av1,
        container="ivf",
        nal=None,
    ),
}


def _davey_key(codec: "davey.Codec") -> str:
    return str(codec)


_BY_DAVEY: "dict[str, VideoCodec]" = {
    _davey_key(codec.davey_codec): codec for codec in VIDEO_CODECS.values()
}


def register_codec(codec: VideoCodec, *aliases: str) -> None:
    """Make `codec` negotiable and encodable."""
    VIDEO_CODECS[codec.name] = codec
    _BY_DAVEY[_davey_key(codec.davey_codec)] = codec
    for alias in (codec.name.lower(), *aliases):
        ALIASES[alias] = codec.name


def video_codec(name: "VideoCodec | str") -> VideoCodec:
    """Resolve a codec to its `VideoCodec`."""
    if isinstance(name, VideoCodec):
        return name
    key = ALIASES.get(name.strip().lower().replace("-", "").replace(".", ""), "")
    if key not in VIDEO_CODECS:
        raise ValueError(
            f"unsupported video codec {name!r}; choose one of {', '.join(VIDEO_CODECS)}"
        )
    return VIDEO_CODECS[key]


def codec_for_davey(codec: "davey.Codec") -> VideoCodec:
    """The `VideoCodec` matching a davey media codec, or a clear error."""
    try:
        return _BY_DAVEY[_davey_key(codec)]
    except (KeyError, TypeError):
        raise ValueError(f"{codec!r} is not a video codec we send") from None


__all__ = [
    "OPUS_PAYLOAD_TYPE",
    "VIDEO_CODECS",
    "EncoderSpec",
    "NalSpec",
    "VideoCodec",
    "WireSpec",
    "codec_for_davey",
    "nal_type",
    "register_codec",
    "video_codec",
]


def nal_type(spec: NalSpec, nalu: bytes) -> int:
    return (nalu[0] >> spec.shift) & spec.mask
