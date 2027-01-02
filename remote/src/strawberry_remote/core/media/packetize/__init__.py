"""Packetizers: a frame in, RTP payloads out, one class per payload format.

`PACKETIZERS` binds each codec name to the factory that builds its packetizer;
`register_packetizer` adds a codec without touching this package.
"""

from __future__ import annotations

from collections.abc import Callable

from strawberry_remote.core.media.codecs.specs import (
    VideoCodec,
    register_codec,
    video_codec,
)
from strawberry_remote.core.media.packetize.av1 import AV1Packetizer
from strawberry_remote.core.media.packetize.base import Packetizer
from strawberry_remote.core.media.packetize.nal import (
    H264Packetizer,
    H265Packetizer,
    NalPacketizer,
)
from strawberry_remote.core.media.packetize.opus import OpusPacketizer
from strawberry_remote.core.media.packetize.vpx import (
    VP8Packetizer,
    VP9Packetizer,
    VpxPacketizer,
)

PacketizerFactory = Callable[[VideoCodec], Packetizer]


def _nal_spec(codec: VideoCodec):
    if codec.nal is None:
        raise ValueError(f"{codec.name} has no NAL spec")
    return codec.nal


PACKETIZERS: dict[str, PacketizerFactory] = {
    "H264": lambda codec: H264Packetizer(_nal_spec(codec)),
    "H265": lambda codec: H265Packetizer(_nal_spec(codec)),
    "VP8": lambda codec: VP8Packetizer(),
    "VP9": lambda codec: VP9Packetizer(),
    "AV1": lambda codec: AV1Packetizer(),
}


def register_packetizer(name: str, factory: PacketizerFactory) -> None:
    PACKETIZERS[name] = factory


def register_video_codec(
    codec: VideoCodec, factory: PacketizerFactory, *aliases: str
) -> None:
    """Add a codec end to end: negotiable, encodable and sendable."""
    register_codec(codec, *aliases)
    register_packetizer(codec.name, factory)


def video_packetizer(codec: VideoCodec | str) -> Packetizer:
    """A fresh packetizer for a codec, by name or `VideoCodec`."""
    spec = video_codec(codec)
    try:
        factory = PACKETIZERS[spec.name]
    except KeyError:
        raise ValueError(f"no packetizer for {spec.name!r}") from None
    return factory(spec)


__all__ = [
    "PACKETIZERS",
    "AV1Packetizer",
    "H264Packetizer",
    "H265Packetizer",
    "NalPacketizer",
    "OpusPacketizer",
    "Packetizer",
    "VP8Packetizer",
    "VP9Packetizer",
    "VpxPacketizer",
    "register_packetizer",
    "register_video_codec",
    "video_packetizer",
]
