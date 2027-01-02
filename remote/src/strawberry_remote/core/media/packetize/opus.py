"""Opus RTP (RFC 7587): one packet per RTP payload."""

from __future__ import annotations

from typing import ClassVar, final, override

from strawberry_remote.core.media.frames import Frame, FrameData, Media
from strawberry_remote.core.media.packetize.base import Packetizer
from strawberry_remote.core.media.packetize.constants import FRAME_SAMPLES


@final
class OpusPacketizer(Packetizer):
    codec: ClassVar[str] = "opus"
    media: ClassVar[Media] = "audio"
    clock_rate: ClassVar[int] = 48000
    marks_frame_end: ClassVar[bool] = False

    @override
    def packetize(self, frame: Frame, budget: int) -> list[bytes]:
        return [self.expect(frame, FrameData).data]

    @override
    def describe(self, payload: bytes) -> str:
        return f"opus {len(payload)}B"

    @override
    def ticks(self, fps: float) -> int:
        return FRAME_SAMPLES
