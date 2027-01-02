"""Frame in, datagrams out: the whole RTP send flow in one inspectable place.

    frame --packetizer--> payloads --stream/extension--> RtpPackets
          --sink.encrypt_data--> datagrams --sink.send_packet--> wire

Each arrow is a method that can be called and looked at on its own:
`RtpSender.packets(frame)` runs everything up to the plaintext packets without
touching a connection, which is the debugging entry point.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated, Protocol, final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.feedback.constants import RTCP_HEADER_LEN
from strawberry_remote.core.media.frames import Frame, Media
from strawberry_remote.core.media.packetize.base import Packetizer
from strawberry_remote.core.media.rtp.constants import (
    MTU,
    RTP_HEADER_SIZE,
    TIMESTAMP_MODULO,
    TRANSPORT_OVERHEAD,
)
from strawberry_remote.core.media.rtp.extension import HeaderExtension
from strawberry_remote.core.media.rtp.packet import RtpPacket
from strawberry_remote.core.media.rtp.report import SenderReports
from strawberry_remote.core.media.rtp.stream import RtpStream

logger = get_logger("rtp")


class PacketSink(Protocol):
    """What a sender needs from the connection it sends on."""

    dump_rtp: Annotated[
        bool, "`--dump-rtp`: print each packet's plaintext structure before encryption"
    ]

    def encrypt_data(self, header: bytes, payload: bytes) -> bytes:
        """Transport-encrypt one packet: (RTP header, body) -> datagram."""
        ...

    def send_packet(self, packet: bytes, media: Media | None = None) -> None:
        """Hand a finished datagram to the transport."""
        ...

    def note_rtp_packet(
        self, media: Media, size: int, ssrc: int = 0, seq: int = 0
    ) -> None:
        """Record a packet for the send summary."""
        ...


@final
class RtpSender:
    def __init__(
        self,
        packetizer: Packetizer,
        *,
        payload_type: int,
        extension: HeaderExtension | None = None,
        ssrc: int = 0,
        fps: float = 30.0,
    ) -> None:
        self.packetizer = packetizer
        self.stream = RtpStream(payload_type, packetizer.clock_rate, ssrc)
        self.extension = extension
        self.reports = SenderReports(packetizer.clock_rate)
        self.fps = fps
        self._budget_override: int | None = None
        self._clock: Callable[[], float] | None = None
        self._run_start: float | None = None
        self._base_ticks = 0

    @property
    def ssrc(self) -> int:
        return self.stream.ssrc

    @ssrc.setter
    def ssrc(self, value: int) -> None:
        self.stream.ssrc = value

    @property
    def media(self) -> Media:
        return self.packetizer.media

    @property
    def timestamp(self) -> int:
        return self.stream.timestamp

    def bind_clock(self, now: Callable[[], float]) -> None:
        """Take `now` (timeline seconds) as the clock this stream runs on."""
        self._clock = now

    def begin_run(self, run_start: float) -> None:
        """A run of the source begins at `run_start` on the bound clock."""
        self._run_start = run_start
        self._base_ticks = round(run_start * self.stream.clock_rate)

    @property
    def timed(self) -> bool:
        return self._clock is not None and self._run_start is not None

    def ticks_at(self, pts: float) -> int:
        """The RTP timestamp of a frame `pts` seconds into the run."""
        return (self._base_ticks + round(pts * self.stream.clock_rate)) % (
            TIMESTAMP_MODULO
        )

    def ticks_now(self) -> int:
        """What the RTP clock reads at this instant."""
        if self._clock is None or self._run_start is None:
            return self.stream.timestamp
        return self.ticks_at(self._clock() - self._run_start)

    @property
    def payload_budget(self) -> int:
        """Media bytes per packet."""
        if self._budget_override is not None:
            return self._budget_override
        extension = self.extension.size if self.extension else 0
        return MTU - RTP_HEADER_SIZE - TRANSPORT_OVERHEAD - extension

    @payload_budget.setter
    def payload_budget(self, value: int) -> None:
        self._budget_override = max(1, value)

    def packets(self, frame: Frame) -> list[RtpPacket]:
        """The plaintext packets for one frame."""
        payloads = self.packetizer.packetize(frame, self.payload_budget)
        last = len(payloads) - 1
        packets: list[RtpPacket] = []
        for index, payload in enumerate(payloads):
            extension = self.extension.next() if self.extension else b""
            marker = self.packetizer.marks_frame_end and index == last
            header = self.stream.next_header(
                marker=marker, extension=self.extension is not None
            )
            packets.append(RtpPacket(header, extension, payload))
        return packets

    def send(self, sink: PacketSink, frame: Frame, pts: float | None = None) -> None:
        """Send one frame, `pts` seconds into the current run."""
        timed = pts is not None and self.timed
        if timed:
            assert pts is not None
            self.stream.timestamp = self.ticks_at(pts)
        for packet in self.packets(frame):
            self.transmit(sink, packet)
        if self.reports.due(self.stream.timestamp):
            self.send_sender_report(sink)
        if not timed:
            self.stream.advance(self.packetizer.ticks(self.fps))

    def replay(self, sink: PacketSink, frame: Frame) -> None:
        """Send `frame` again, as a new frame, on request from a viewer."""
        if self.timed:
            self.stream.timestamp = (self.stream.timestamp + 1) % TIMESTAMP_MODULO
            for packet in self.packets(frame):
                self.transmit(sink, packet)
        else:
            self.send(sink, frame)

    def transmit(self, sink: PacketSink, packet: RtpPacket) -> None:
        if sink.dump_rtp:
            logger.trace("{}", self.describe(packet))
        datagram = sink.encrypt_data(packet.header_bytes(), packet.body())
        sink.send_packet(datagram, self.media)
        sink.note_rtp_packet(
            self.media, len(datagram), self.ssrc, packet.header.sequence
        )
        self.reports.note_sent(len(datagram))

    def send_sender_report(self, sink: PacketSink) -> None:
        """Sent unpaced and untagged: RTCP must not queue behind video."""
        if self.timed:
            report = self.reports.build(
                self.ssrc, self.ticks_now(), int(time.time() * 1000)
            )
        else:
            report = self.reports.build(self.ssrc, self.stream.timestamp)
        sink.send_packet(
            sink.encrypt_data(report[:RTCP_HEADER_LEN], report[RTCP_HEADER_LEN:])
        )

    def describe(self, packet: RtpPacket) -> str:
        """One line for `--dump-rtp`."""
        header = packet.header
        return (
            f"RTP pt={header.payload_type} ssrc={header.ssrc} "
            f"seq={header.sequence} ts={header.timestamp} "
            f"{'M' if header.marker else '-'} len={len(packet) - RTP_HEADER_SIZE} "
            f"{self.packetizer.describe(packet.payload)}"
        )

    def is_keyframe(self, frame: Frame) -> bool:
        return self.packetizer.is_keyframe(frame)
