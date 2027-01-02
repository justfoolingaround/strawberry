"""AV1 RTP (aomediacodec av1-rtp-spec v1.0.0, still an IETF draft)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import ClassVar, final, override

from strawberry_remote.common.bitstream.leb128 import (
    Obu,
    ObuList,
    leb128,
    leb128_size,
    read_leb128,
)
from strawberry_remote.core.media.frames import Frame, FrameData, Media
from strawberry_remote.core.media.packetize.base import Packetizer


@final
class _Packet:
    """One packet's worth of OBUs, before it is rendered to bytes."""

    __slots__: tuple[str, ...] = (
        "first_obu",
        "first_obu_offset",
        "last_obu_size",
        "num_elements",
        "packet_size",
    )

    first_obu: int
    first_obu_offset: int
    last_obu_size: int
    num_elements: int
    packet_size: int

    def __init__(self, first_obu: int) -> None:
        self.first_obu = first_obu
        self.first_obu_offset = 0
        self.num_elements = 0
        self.last_obu_size = 0
        self.packet_size = 0


@final
class AV1Packetizer(Packetizer):
    """AV1 RTP (aomediacodec av1-rtp-spec v1.0.0)."""

    codec: ClassVar[str] = "AV1"
    media: ClassVar[Media] = "video"

    SEQUENCE_HEADER: ClassVar[int] = 1
    TEMPORAL_DELIMITER: ClassVar[int] = 2
    TILE_LIST: ClassVar[int] = 8
    PADDING: ClassVar[int] = 15
    MAX_OBUS_TO_OMIT_SIZE: ClassVar[int] = 3

    def iter_obus(self, data: bytes) -> Iterator[Obu]:
        """Yield (ob_type, obu_bytes) over a temporal unit."""
        pos = 0
        while pos < len(data):
            header = data[pos]
            pos += 1
            if header & 0x80:
                return
            obu_type = (header >> 3) & 0x0F
            prefix = bytes([header & ~0x02])
            if header & 0x04:
                prefix += data[pos : pos + 1]
                pos += 1
            if header & 0x02:
                size, used = read_leb128(data, pos)
                pos += used
            else:
                size = len(data) - pos
            yield obu_type, prefix + data[pos : pos + size]
            pos += size

    @override
    def describe(self, payload: bytes) -> str:
        if not payload:
            return "empty"
        agg = payload[0]
        return (
            f"AV1 Z={agg >> 7} Y={(agg >> 6) & 1} W={(agg >> 4) & 3} N={(agg >> 3) & 1}"
        )

    @override
    def is_keyframe(self, frame: Frame) -> bool:
        """Whether a temporal unit starts a coded video sequence."""
        return any(
            obu_type == self.SEQUENCE_HEADER
            for obu_type, _ in self.iter_obus(self.expect(frame, FrameData).data)
        )

    EVEN_DISTRIBUTION_MIN_SAVING: ClassVar[int] = 10
    EVEN_DISTRIBUTION_OVERHEAD: ClassVar[int] = 1
    AGGREGATION_HEADER_SIZE: ClassVar[int] = 1

    def _max_fragment_size(self, remaining: int) -> int:
        """Largest fragment whose length field still fits in `remaining`."""
        if remaining <= 1:
            return 0
        nbytes = 1
        while True:
            if remaining < (1 << (7 * nbytes)) + nbytes:
                return remaining - nbytes
            nbytes += 1

    def _previous_extra(self, packet: _Packet) -> int:
        """Size field the packet's last element will have to grow by."""
        if packet.packet_size == 0 or packet.num_elements > self.MAX_OBUS_TO_OMIT_SIZE:
            return 0
        return leb128_size(packet.last_obu_size)

    def _packetize(self, obus: ObuList, max_payload_len: int) -> list[_Packet]:
        """Distribute OBUs into packets (av1.rs packetize_internal)."""
        if not obus:
            return []

        if max_payload_len - self.AGGREGATION_HEADER_SIZE < 3:
            raise ValueError("payload too small for an AV1 aggregation header")

        room = max_payload_len - self.AGGREGATION_HEADER_SIZE
        packets = [_Packet(0)]
        remaining = room

        for index, (_obu_type, obu) in enumerate(obus):
            packet = packets[-1]
            extra = self._previous_extra(packet)
            minimum = 2 if packet.num_elements >= self.MAX_OBUS_TO_OMIT_SIZE else 1
            if remaining < extra + minimum:
                packets.append(_Packet(index))
                remaining = room
                extra = 0

            packet = packets[-1]
            packet.packet_size += extra
            remaining -= extra
            packet.num_elements += 1

            must_write_size = packet.num_elements > self.MAX_OBUS_TO_OMIT_SIZE
            size = len(obu)
            required = size + (leb128_size(size) if must_write_size else 0)

            if required <= remaining:
                packet.last_obu_size = size
                packet.packet_size += required
                remaining -= required
                continue

            limit = self._max_fragment_size(remaining) if must_write_size else remaining
            first_fragment = min(size - 1, limit)

            packet = packets[-1]
            if first_fragment == 0:
                packet.num_elements -= 1
                packet.packet_size -= extra
            else:
                packet.packet_size += first_fragment
                if must_write_size:
                    packet.packet_size += leb128_size(first_fragment)
                packet.last_obu_size = first_fragment

            offset = first_fragment
            while offset + room < size:
                middle = _Packet(index)
                middle.num_elements = 1
                middle.first_obu_offset = offset
                middle.last_obu_size = room
                middle.packet_size = room
                packets.append(middle)
                offset += room

            last_fragment = size - offset
            tail = _Packet(index)
            tail.num_elements = 1
            tail.first_obu_offset = offset
            tail.last_obu_size = last_fragment
            tail.packet_size = last_fragment
            packets.append(tail)
            remaining = room - last_fragment

        return packets

    def _packetize_obus(self, obus: ObuList, max_payload_len: int) -> list[_Packet]:
        """Pack, then optionally re-pack at a tighter, more even budget."""
        packets = self._packetize(obus, max_payload_len)
        if len(packets) <= 1:
            return packets

        room = max_payload_len - self.AGGREGATION_HEADER_SIZE
        unused = sum(room - p.packet_size for p in packets if room >= p.packet_size)
        if unused <= len(packets) * self.EVEN_DISTRIBUTION_MIN_SAVING:
            return packets

        reduction = unused // len(packets)
        if max_payload_len <= reduction or reduction <= self.EVEN_DISTRIBUTION_OVERHEAD:
            return packets

        reduced = max_payload_len - reduction + self.EVEN_DISTRIBUTION_OVERHEAD
        if reduced - 1 < 3:
            return packets

        even = self._packetize(obus, reduced)
        return even if len(even) == len(packets) else packets

    def _aggregation_header(self, obus: ObuList, packet: _Packet, index: int) -> int:
        """The one byte that opens every payload (av1.rs aggregation_header)."""
        header = 0

        if packet.first_obu_offset > 0:
            header |= 0x80

        last_index = packet.first_obu + packet.num_elements - 1
        last_offset = packet.first_obu_offset if packet.num_elements == 1 else 0
        if last_offset + packet.last_obu_size < len(obus[last_index][1]):
            header |= 0x40

        if packet.num_elements <= self.MAX_OBUS_TO_OMIT_SIZE:
            header |= packet.num_elements << 4

        if index == 0 and obus[0][0] == self.SEQUENCE_HEADER:
            header |= 0x08

        return header

    def _write_packet(self, obus: ObuList, packet: _Packet, index: int) -> bytes:
        """Render one packet's payload (av1.rs write_packet_payload)."""
        payload = bytearray()
        payload.append(self._aggregation_header(obus, packet, index))

        offset = packet.first_obu_offset
        for position in range(packet.num_elements - 1):
            element = obus[packet.first_obu + position][1]
            fragment = len(element) - offset
            payload.extend(leb128(fragment))
            payload.extend(element[offset : offset + fragment])
            offset = 0

        element = obus[packet.first_obu + packet.num_elements - 1][1]
        if packet.num_elements > self.MAX_OBUS_TO_OMIT_SIZE:
            payload.extend(leb128(packet.last_obu_size))
        payload.extend(element[offset : offset + packet.last_obu_size])

        return bytes(payload)

    @override
    def packetize(self, frame: Frame, budget: int) -> list[bytes]:
        obus = [
            (obu_type, obu)
            for obu_type, obu in self.iter_obus(self.expect(frame, FrameData).data)
            if obu_type not in (self.TEMPORAL_DELIMITER, self.TILE_LIST, self.PADDING)
        ]
        packets = self._packetize_obus(obus, budget)
        return [
            self._write_packet(obus, packet, index)
            for index, packet in enumerate(packets)
        ]
