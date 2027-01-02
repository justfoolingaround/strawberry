"""Build senders and frames for unit tests without a connection."""

from __future__ import annotations

from strawberry_remote.core.media.codecs.specs import video_codec
from strawberry_remote.core.media.frames import AccessUnit, Frame, FrameData, Media
from strawberry_remote.core.media.packetize import (
    OpusPacketizer,
    VP9Packetizer,
    video_packetizer,
)
from strawberry_remote.core.media.rtp import HeaderExtension, RtpSender


def make_sender(
    codec: str,
    *,
    ssrc: int = 222,
    fps: float = 30.0,
    resolution: tuple[int, int] | None = (1920, 1080),
    extension: bool = True,
) -> RtpSender:
    spec = video_codec(codec)
    packetizer = video_packetizer(spec)
    if isinstance(packetizer, VP9Packetizer):
        packetizer.resolution = resolution
    return RtpSender(
        packetizer,
        payload_type=spec.payload_type,
        extension=HeaderExtension() if extension else None,
        ssrc=ssrc,
        fps=fps,
    )


def make_audio_sender(ssrc: int = 111) -> RtpSender:
    return RtpSender(OpusPacketizer(), payload_type=120, ssrc=ssrc)


def frame_of(codec: str, *parts: bytes) -> Frame:
    """H26x takes NAL units; every other codec one blob."""
    if video_codec(codec).nal is not None:
        return AccessUnit(tuple(parts))
    (data,) = parts
    return FrameData(data)


class Sink:
    """A `PacketSink` that keeps what it was given, with no encryption."""

    def __init__(self) -> None:
        self.dump_rtp = False
        self.sent: list[tuple[Media | None, bytes]] = []

    def encrypt_data(self, header: bytes, payload: bytes) -> bytes:
        return header + payload

    def send_packet(self, packet: bytes, media: Media | None = None) -> None:
        self.sent.append((media, packet))

    def note_rtp_packet(
        self, media: Media, size: int, ssrc: int = 0, seq: int = 0
    ) -> None:
        pass

    @property
    def media(self) -> list[bytes]:
        return [p for m, p in self.sent if m is not None]

    @property
    def control(self) -> list[bytes]:
        return [p for m, p in self.sent if m is None]
