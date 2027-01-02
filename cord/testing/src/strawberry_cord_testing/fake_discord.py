"""A fake Discord, in process, that speaks the real protocols.

Three listeners on loopback, the same three a client meets:

  * the REST + gateway websocket   (HELLO/IDENTIFY/READY, voice state, Go Live
    stream create/delete, heartbeats with sequence numbers)
  * the voice websocket, v8        (HELLO/IDENTIFY/READY/SELECT_PROTOCOL/
    SESSION_DESCRIPTION, DAVE's binary MLS opcodes, heartbeats)
  * the UDP media endpoint         (IP discovery, then `aead_*_rtpsize` RTP)

It is also the *viewer*: it decrypts the transport layer, reassembles frames
per codec and, when DAVE is on, joins the MLS group as a real second member
(the fake plays the voice gateway's external sender and signs the Add
proposal), so frames are decrypted with a genuine cross-member `davey`
session. Nothing here imports the sender's own packetizers or crypto helpers.

Tests drive the real client against it and assert on what a viewer would
actually have received - frame counts, decodability, ordering, A/V timing -
instead of a human watching a Discord client.
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated

import davey
from aiohttp import WSMsgType, web
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import rtp

AES = "aead_aes256_gcm_rtpsize"
XCHACHA = "aead_xchacha20_poly1305_rtpsize"

DAVE_MAGIC = b"\xfa\xfa"


IDENTIFY, SELECT_PROTOCOL, READY, HEARTBEAT, SESSION_DESCRIPTION = 0, 1, 2, 3, 4
SPEAKING, HEARTBEAT_ACK, RESUME, HELLO, RESUMED = 5, 6, 7, 8, 9
CLIENTS_CONNECT, VIDEO, MEDIA_SINK_WANTS = 11, 12, 15
DAVE_TRANSITION_READY, DAVE_EXECUTE_TRANSITION = 23, 22
DAVE_EXTERNAL_SENDER, DAVE_KEY_PACKAGE, DAVE_PROPOSALS = 25, 26, 27
DAVE_COMMIT_WELCOME, DAVE_ANNOUNCE_COMMIT = 28, 29


def _is_dave_frame(data: bytes) -> bool:
    """Does `data` end in DAVE's supplemental footer?

    The magic marker alone is two bytes and an unencrypted Opus frame ends in
    them about once in 65 536. The byte before the marker is the footer's
    own length, and the footer repeats that length at its start-minus-three,
    which makes a chance match vanishingly unlikely.
    """
    if len(data) < 12 or not data.endswith(DAVE_MAGIC):
        return False
    size = data[-3]
    return 11 <= size <= len(data) and data[-size:][-3] == size


def _varint(n: int) -> bytes:
    """MLS variable-length integer (RFC 9420 section 2.1.2)."""
    if n < 1 << 6:
        return bytes([n])
    if n < 1 << 14:
        return (0x4000 | n).to_bytes(2, "big")
    return (0x80000000 | n).to_bytes(4, "big")


def _vec(data: bytes) -> bytes:
    return _varint(len(data)) + data


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    """(value, bytes used) for an MLS variable-length integer."""
    prefix = data[pos] >> 6
    size = {0: 1, 1: 2, 2: 4}[prefix]
    value = int.from_bytes(data[pos : pos + size], "big") & ((1 << (8 * size - 2)) - 1)
    return value, size


def split_commit_welcome(data: bytes) -> tuple[bytes, bytes]:
    """Split `commit + welcome` as the client sends it (op 28).

    The two are concatenated with no length between them. A Welcome is
    `cipher_suite(2) secrets<V> encrypted_group_info<V>`, so the split is the
    offset at which a well-formed Welcome parses to exactly the last byte - a
    far stronger test than a byte pattern.
    """
    for start in range(4, len(data) - 4):
        if data[start : start + 2] != b"\x00\x02":
            continue
        try:
            first, used = _read_varint(data, start + 2)
            pos = start + 2 + used + first
            second, used = _read_varint(data, pos)
            if pos + used + second == len(data):
                return data[:start], data[start:]
        except (IndexError, KeyError):
            continue
    return data, b""


class ExternalSender:
    """The voice gateway's MLS identity: it signs the proposals clients obey."""

    def __init__(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        public = self._key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        self.blob = _vec(public) + struct.pack(">H", 1) + _vec(b"\x00")

    def add_proposal(self, group_id: bytes, epoch: int, key_package: bytes) -> bytes:
        """An MLSMessage(PublicMessage) carrying `Add(key_package)`."""
        framed = (
            _vec(group_id)
            + struct.pack(">Q", epoch)
            + b"\x02"  # sender_type: external
            + struct.pack(">I", 0)
            + _vec(b"")
            + b"\x02"  # content_type: proposal
            + struct.pack(">H", 1)  # proposal_type: add
            + key_package
        )
        tbs = struct.pack(">HH", 1, 1) + framed
        signed = _vec(b"MLS 1.0 FramedContentTBS") + _vec(tbs)
        signature = self._key.sign(signed, ec.ECDSA(hashes.SHA256()))
        return struct.pack(">HH", 1, 1) + framed + _vec(signature)


@dataclass
class ReceivedFrame:
    media: str
    ssrc: int
    data: bytes
    encrypted: bool
    rtp_timestamp: int
    first_sequence: int
    last_sequence: int
    packets: int
    arrived: float


class _Socket:
    """A server-side websocket that can be told to close with a given code.

    Closing an aiohttp server websocket from another task races the request
    handler returning, and the handler's own teardown sends close code 1000
    first. So the close is requested here and carried out by the one task that
    is reading the socket, which sends exactly the code that was asked for.
    """

    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self._code = 1000
        self._wake = asyncio.Event()

    def request_close(self, code: int) -> None:
        self._code = code
        self._wake.set()

    async def messages(self):
        while True:
            receive = asyncio.ensure_future(self.ws.receive())
            wake = asyncio.ensure_future(self._wake.wait())
            done, _ = await asyncio.wait(
                {receive, wake}, return_when=asyncio.FIRST_COMPLETED
            )
            if wake in done:
                receive.cancel()
                await asyncio.gather(receive, return_exceptions=True)
                await self.ws.close(code=self._code)
                return
            wake.cancel()
            message = receive.result()
            if message.type in (
                WSMsgType.CLOSE,
                WSMsgType.CLOSING,
                WSMsgType.CLOSED,
                WSMsgType.ERROR,
            ):
                return
            yield message


@dataclass
class GatewaySession:
    """A gateway session: outlives the websockets that carry it, like the real one."""

    ws: web.WebSocketResponse
    sock: _Socket | None = None
    sequence: int = 0
    ops: list[dict] = field(default_factory=list)
    heartbeats: list = field(default_factory=list)
    identified: dict | None = None
    session_id: str = ""
    connections: int = 1
    resumes: list[dict] = field(default_factory=list)
    history: list[tuple[int, str, object]] = field(default_factory=list)

    async def send(self, op: int, d=None, t: str | None = None) -> None:
        payload: dict = {"op": op, "d": d}
        if t is not None:
            self.sequence += 1
            payload["t"], payload["s"] = t, self.sequence
            self.history.append((self.sequence, t, d))
        if not self.ws.closed:
            await self.ws.send_json(payload)

    async def dispatch(self, t: str, d) -> None:
        await self.send(0, d, t)

    async def drop(self, code: int = 4000) -> None:
        """Close the socket from the server side, as a network blip would."""
        assert self.sock is not None
        self.sock.request_close(code)
        await asyncio.sleep(0.05)

    async def send_reconnect(self) -> None:
        await self.send(7, None)

    async def send_invalid_session(self, resumable: bool) -> None:
        await self.send(9, resumable)


class VoiceSession:
    """One voice websocket + its media: a voice channel or a Go Live stream."""

    def __init__(
        self,
        fake: FakeDiscord,
        ws: web.WebSocketResponse,
        sock: _Socket,
        *,
        index: int,
    ) -> None:
        self.fake = fake
        self.ws = ws
        self.sock = sock
        self.index = index
        self.connections = 1
        self.resumes: list[dict] = []
        self.kind = "voice"
        self.seq = 0
        self.ssrc = 1000 + index * 10
        self.video_ssrc = self.ssrc + 1
        self.rtx_ssrc = self.ssrc + 2
        self.key = bytes((index * 7 + i) & 0xFF for i in range(32))
        self.mode: str | None = None
        self.codec: str | None = None
        self.group_id = 0
        self.user_id = 0
        self.udp_addr: tuple | None = None

        self.identify: dict | None = None
        self.select_protocol: dict | None = None
        self.ops: list[tuple[int, object]] = []
        self.binary_ops: list[tuple[int, bytes]] = []
        self.heartbeats: list = []
        self.closed = asyncio.Event()
        self.media_started = asyncio.Event()

        self.stats: dict[int, rtp.StreamStats] = {}
        self.packets: list[rtp.RtpPacket] = []
        self.frames: dict[str, list[ReceivedFrame]] = {"audio": [], "video": []}
        self.rtx_packets: list[rtp.RtpPacket] = []
        self.rtcp_in: list[bytes] = []
        self.undecryptable = 0
        self.unknown_ssrc = 0
        self.dave_failures: list[str] = []
        self.descriptor_failures: Annotated[
            list[str], "payload descriptors that disagree with the frame they came with"
        ] = []
        self._pending: dict[int, list[rtp.RtpPacket]] = {}
        self._rtcp_counter = 0x10000

        self.viewer: davey.DaveSession | None = None
        self.epoch = 0
        self.transition_ids = iter(range(1, 1 << 15))
        self.executed_transitions: list[int] = []
        self._pending_transition: int | None = None

    async def send_json(self, op: int, d=None) -> None:
        self.seq += 1
        if not self.ws.closed:
            await self.ws.send_json({"op": op, "d": d, "seq": self.seq})

    async def send_binary(self, op: int, payload: bytes) -> None:
        self.seq += 1
        if not self.ws.closed:
            await self.ws.send_bytes(struct.pack(">HB", self.seq, op) + payload)

    def attach(self, ws: web.WebSocketResponse, sock: _Socket) -> None:
        """A RESUME: the session carries on over a new socket."""
        self.ws, self.sock = ws, sock
        self.connections += 1

    async def handle_message(self, msg) -> None:
        if msg.type is WSMsgType.TEXT:
            packet = json.loads(msg.data)
            await self._on_json(packet["op"], packet.get("d"))
        elif msg.type is WSMsgType.BINARY:
            await self._on_binary(msg.data[0], msg.data[1:])

    async def _on_json(self, op: int, d) -> None:
        self.ops.append((op, d))
        if op == IDENTIFY:
            await self._on_identify(d)
        elif op == SELECT_PROTOCOL:
            await self._on_select_protocol(d)
        elif op == HEARTBEAT:
            self.heartbeats.append(d)
            if self.fake.ack_voice_heartbeats:
                await self.send_json(
                    HEARTBEAT_ACK, {"t": d.get("t") if isinstance(d, dict) else d}
                )
        elif op == VIDEO:
            await self._on_video(d)
        elif op == DAVE_TRANSITION_READY:
            await self._on_transition_ready(d["transition_id"])

    async def _on_identify(self, d: dict) -> None:
        if d["token"] in self.fake.dead_tokens:
            await self.ws.close(code=4006, message=b"session no longer valid")
            return
        self.identify = d
        self.user_id = int(d["user_id"])
        server_id = str(d["server_id"])
        stream = self.fake.rtc_servers.get(server_id)
        if stream is not None:
            self.kind = "stream"
            self.group_id = int(server_id) - 1
        else:
            self.group_id = int(self.fake.channel_id)
        self.fake.voice_sessions.append(self)
        wanted = d.get("streams") or []
        streams = []
        if wanted:
            streams.append(
                {
                    "type": wanted[0].get("type", "video"),
                    "rid": wanted[0].get("rid", "100"),
                    "ssrc": self.video_ssrc,
                    "rtx_ssrc": self.rtx_ssrc,
                    "active": False,
                    "quality": 100,
                }
            )
        await self.send_json(
            READY,
            {
                "ssrc": self.ssrc,
                "ip": "127.0.0.1",
                "port": self.fake.udp_port,
                "modes": list(self.fake.modes),
                "streams": streams,
                "experiments": ["fake_experiment"],
                "rtc_connection_id": f"fake-rtc-{self.index}",
            },
        )

    async def _on_select_protocol(self, d: dict) -> None:
        self.select_protocol = d
        mode = self.fake.select_mode or d["data"]["mode"]
        if mode not in self.fake.modes and mode != self.fake.select_mode:
            await self.ws.close(code=4016, message=b"unknown encryption mode")
            return
        self.mode = mode
        video = [c for c in d.get("codecs", []) if c.get("type") == "video"]
        if self.fake.force_codec:
            self.codec = self.fake.force_codec
        elif video:
            self.codec = min(video, key=lambda c: c.get("priority", 1 << 30))["name"]
        await self.send_json(
            SESSION_DESCRIPTION,
            {
                "audio_codec": "opus",
                "video_codec": self.codec,
                "mode": mode,
                "secret_key": list(self.key),
                "dave_protocol_version": 1 if self.fake.dave else 0,
                "media_session_id": f"fake-media-{self.index}",
                "keyframe_interval": 1000,
            },
        )
        if self.fake.dave:
            await self._start_dave()

    async def _on_video(self, d: dict) -> None:
        streams = d.get("streams") or []
        self.fake.video_announcements.append(d)
        active = [s for s in streams if s.get("active")]
        if active:
            await self.send_json(
                MEDIA_SINK_WANTS,
                {
                    "any": 100,
                    str(self.video_ssrc): 100,
                    "pixelCounts": {str(self.video_ssrc): 0},
                },
            )

    async def _start_dave(self) -> None:
        sender = self.fake.external_sender
        self.viewer = davey.DaveSession(1, self.fake.viewer_id, self.group_id)
        self.viewer.set_external_sender(sender.blob)
        self.viewer.set_passthrough_mode(True, 600)
        await self.send_json(CLIENTS_CONNECT, {"user_ids": [str(self.fake.viewer_id)]})
        await self.send_binary(DAVE_EXTERNAL_SENDER, sender.blob)

    async def _on_binary(self, op: int, payload: bytes) -> None:
        self.binary_ops.append((op, payload))
        if op == DAVE_KEY_PACKAGE and self.viewer is not None:
            proposal = self.fake.external_sender.add_proposal(
                struct.pack(">Q", self.group_id),
                self.epoch,
                self.viewer.get_serialized_key_package(),
            )
            await self.send_binary(DAVE_PROPOSALS, b"\x00" + _vec(proposal))
        elif op == DAVE_COMMIT_WELCOME and self.viewer is not None:
            commit, welcome = split_commit_welcome(payload)
            transition_id = next(self.transition_ids)
            self._pending_transition = transition_id
            tid = transition_id.to_bytes(2, "big")
            if welcome:
                self.viewer.process_welcome(welcome)
                self.epoch += 1
            await self.send_binary(DAVE_ANNOUNCE_COMMIT, tid + commit)

    async def _on_transition_ready(self, transition_id: int) -> None:
        if transition_id == self._pending_transition:
            self.executed_transitions.append(transition_id)
            await self.send_json(
                DAVE_EXECUTE_TRANSITION, {"transition_id": transition_id}
            )

    def on_datagram(self, data: bytes, now: float) -> None:
        if len(data) >= 2 and 192 <= data[1] <= 223:
            self.rtcp_in.append(data)
            return
        if len(data) < 12 or self.mode is None:
            return
        try:
            packet = rtp.decrypt_rtp_packet(data, self.key, self.mode)
        except Exception:
            self.undecryptable += 1
            return
        self.packets.append(packet)
        self.stats.setdefault(packet.ssrc, rtp.StreamStats()).note(packet, now)
        self.media_started.set()

        if packet.ssrc == self.ssrc:
            self._on_audio(packet, now)
        elif packet.ssrc == self.video_ssrc:
            self._on_video_packet(packet, now)
        elif packet.ssrc == self.rtx_ssrc:
            self.rtx_packets.append(packet)
        else:
            self.unknown_ssrc += 1

    def _on_audio(self, packet: rtp.RtpPacket, now: float) -> None:
        self._emit("audio", packet.ssrc, packet.payload, [packet], now)

    def _on_video_packet(self, packet: rtp.RtpPacket, now: float) -> None:
        group = self._pending.setdefault(packet.ssrc, [])
        group.append(packet)
        if not packet.marker:
            return
        del self._pending[packet.ssrc]
        try:
            frame = rtp.DEPACKETIZERS[self.codec or "H264"]([p.payload for p in group])
        except Exception as exc:
            self.dave_failures.append(f"depacketize: {exc!r}")
            return
        self._emit("video", packet.ssrc, frame, group, now)

    def _emit(
        self, media: str, ssrc: int, data: bytes, group: list, now: float
    ) -> None:
        encrypted = _is_dave_frame(data)
        if encrypted:
            if self.viewer is None or not self.viewer.ready:
                self.dave_failures.append("encrypted frame before the viewer joined")
                return
            try:
                kind = (
                    davey.MediaType.audio if media == "audio" else davey.MediaType.video
                )
                data = self.viewer.decrypt(self.user_id, kind, data)
            except Exception as exc:
                self.dave_failures.append(f"decrypt: {exc!r}")
                return
        if media == "video" and self.codec == "VP9":
            self._check_vp9_descriptor(group, data)
        self.frames[media].append(
            ReceivedFrame(
                media=media,
                ssrc=ssrc,
                data=data,
                encrypted=encrypted,
                rtp_timestamp=group[0].timestamp,
                first_sequence=group[0].sequence,
                last_sequence=group[-1].sequence,
                packets=len(group),
                arrived=now,
            )
        )

    def _check_vp9_descriptor(self, group: list, frame: bytes) -> None:
        """What a receiver reads from the descriptor must be true of the frame.

        The frame type comes from the *decrypted* frame, which is the only one
        whose header means anything: DAVE leaves VP9 entirely encrypted.
        """
        descriptor = group[0].payload[0]
        inter = bool((frame[0] >> 2) & 1)
        if bool(descriptor & 0x40) != inter:
            self.descriptor_failures.append(
                f"P={bool(descriptor & 0x40)} on a {'delta' if inter else 'key'} frame"
            )
        for packet in group:
            payload = packet.payload
            if not payload[0] & 0x02:
                self.descriptor_failures.append("a packet without the SS block")
            elif payload[1] != 0x10 or struct.unpack(">HH", payload[2:6]) != (320, 240):
                self.descriptor_failures.append(f"bad SS block {payload[1:6].hex()}")

    def _send_rtcp(self, plaintext: bytes) -> None:
        assert self.udp_addr is not None and self.mode is not None
        self._rtcp_counter += 1
        datagram = rtp.encrypt_rtcp_packet(
            plaintext[:8], plaintext[8:], self.key, self.mode, self._rtcp_counter
        )
        self.fake.udp.sendto(datagram, self.udp_addr)

    def send_pli(self) -> None:
        self._send_rtcp(rtp.rtcp_pli(2, self.video_ssrc))

    def send_nack(self, sequences: list[int]) -> None:
        self._send_rtcp(rtp.rtcp_nack(2, self.video_ssrc, sequences))

    async def close_ws(self, code: int = 1000) -> None:
        self.sock.request_close(code)
        await asyncio.sleep(0.05)

    def video_frames(self) -> list[ReceivedFrame]:
        return self.frames["video"]

    def audio_frames(self) -> list[ReceivedFrame]:
        return self.frames["audio"]


class _UdpEndpoint(asyncio.DatagramProtocol):
    def __init__(self, fake: FakeDiscord) -> None:
        self.fake = fake
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def sendto(self, data: bytes, addr) -> None:
        assert self.transport is not None
        self.transport.sendto(data, addr)

    def datagram_received(self, data: bytes, addr) -> None:
        fake = self.fake
        if len(data) == 74 and data[:2] == b"\x00\x01":
            ssrc = int.from_bytes(data[4:8], "big")
            for session in fake.voice_sessions:
                if session.ssrc == ssrc:
                    session.udp_addr = addr
                    response = bytearray(74)
                    response[0:2] = b"\x00\x02"
                    response[2:4] = (70).to_bytes(2, "big")
                    response[4:8] = data[4:8]
                    ip = addr[0].encode()
                    response[8 : 8 + len(ip)] = ip
                    response[72:74] = addr[1].to_bytes(2, "big")
                    self.sendto(bytes(response), addr)
            return
        if fake.udp_filter is not None and fake.udp_filter(data):
            fake.udp_dropped += 1
            return
        fake.udp_received += 1
        for session in fake.voice_sessions:
            if session.udp_addr == addr:
                session.on_datagram(data, time.monotonic())
                return


class FakeDiscord:
    """Start with `async with FakeDiscord() as fake:`."""

    def __init__(
        self,
        *,
        user_id: int = 158049329150427136,
        viewer_id: int = 427310423890473011,
        guild_id: str = "100000000000000001",
        channel_id: str = "927310423890473011",
        modes: tuple[str, ...] = (AES, XCHACHA),
        dave: bool = True,
        force_codec: str | None = None,
        select_mode: str | None = None,
        heartbeat_ms: int = 400,
    ) -> None:
        self.user_id = user_id
        self.viewer_id = viewer_id
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.modes = modes
        self.dave = dave
        self.force_codec = force_codec
        self.select_mode = select_mode
        self.heartbeat_ms = heartbeat_ms

        self.external_sender = ExternalSender()
        self.gateways: list[GatewaySession] = []
        self.gateway_connections = 0
        self.ack_heartbeats = True
        self.ack_voice_heartbeats = True
        # take a voice RESUME, then hang up without ever saying RESUMED
        self.drop_resumes = False
        self.voice_sessions: list[VoiceSession] = []
        self.rtc_servers: dict[str, str] = {}
        self.streams: dict[str, dict] = {}
        self.video_announcements: Annotated[
            list[dict],
            "stream requests to leave unanswered (Discord loses some, especially one made straight after deleting the same stream)",
        ] = []
        self.private_channels: Annotated[
            list[dict],
            "direct messages and group chats, in both shapes READY has had: the people inline, or only their ids with the people listed apart",
        ] = [
            {
                "id": "900000000000000001",
                "type": 1,
                "last_message_id": "900000000000000500",
                "recipients": [
                    {"id": "7001", "username": "alice", "global_name": "Alice"}
                ],
            },
            {
                "id": "900000000000000002",
                "type": 3,
                "name": None,
                "last_message_id": "900000000000009000",
                "recipient_ids": ["7002", "7003"],
            },
            {
                "id": "900000000000000003",
                "type": 3,
                "name": "Movie night",
                "last_message_id": "900000000000000100",
                "recipient_ids": ["7002"],
            },
            {"id": "900000000000000004", "type": 0},
        ]
        self.private_users: list[dict] = [
            {"id": "7002", "username": "bob", "global_name": None},
            {"id": "7003", "username": "carol", "global_name": "Carol"},
        ]
        self.voice_states: Annotated[
            list[dict] | None,
            "who is in the voice channels, as READY's `voice_states` tells it: a list of {'channel_id', 'user_id'}. None leaves the key out (a payload that says nothing about it), [] says the channels are empty.",
        ] = None
        self.guild_icon: Annotated[
            str | None, "the hash READY gives the server's icon (none by default)"
        ] = None
        self.ignore_stream_creates: int = 0
        self.stream_delete_delay: Annotated[
            float, "hold the confirmation of a deletion back this long"
        ] = 0.0
        self.stream_events: list[tuple[str, dict]] = []
        self.previews: list[bytes] = []
        self.voice_state_updates: list[dict] = []
        self.hidden_channels: set[str] = set()  # joining these gets no answer

        self.udp_filter: Callable[[bytes], bool] | None = None
        self.udp_received = 0
        self.udp_dropped = 0

        self.voice_token = "fake-voice-token"
        self.stream_token = "fake-stream-token"
        self.dead_tokens: Annotated[
            set[str], "connections identifying with one of these are closed (4006)"
        ] = set()

        self._voice_count = 0
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self.udp: _UdpEndpoint = _UdpEndpoint(self)
        self.port = 0
        self.udp_port = 0
        self._tasks: set[asyncio.Task] = set()

    @property
    def token(self) -> str:
        user = base64.b64encode(str(self.user_id).encode()).decode().rstrip("=")
        return f"{user}.fake.signature"

    @property
    def api_endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/v9"

    @property
    def gateway_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/gateway"

    @property
    def voice_endpoint(self) -> str:
        return f"ws://127.0.0.1:{self.port}/"

    async def __aenter__(self) -> FakeDiscord:
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/gateway", self._gateway_ws)
        app.router.add_get("/", self._voice_ws)
        app.router.add_get("/api/v9/gateway", self._http_gateway)
        app.router.add_get("/api/v9/voice/regions", self._http_regions)
        app.router.add_post("/api/v9/streams/{key}/preview", self._http_preview)
        self._app = app
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = self._runner.addresses[0][1]

        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(
            lambda: self.udp, local_addr=("127.0.0.1", 0)
        )
        assert self.udp.transport is not None
        self.udp_port = self.udp.transport.get_extra_info("sockname")[1]
        # Room for a key frame while this process is busy, as a real client has: packets lost
        # here would look like the sender's loss.
        self.udp.transport.get_extra_info("socket").setsockopt(
            socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20
        )

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self.udp.transport is not None:
            self.udp.transport.close()
        if self._runner is not None:
            await self._runner.cleanup()

    async def _http_gateway(self, request: web.Request) -> web.Response:
        return web.json_response({"url": self.gateway_url})

    async def _http_regions(self, request: web.Request) -> web.Response:
        return web.json_response(
            [
                {
                    "id": "fake-region",
                    "name": "Fake",
                    "optimal": True,
                    "deprecated": False,
                    "vip": False,
                }
            ]
        )

    async def _http_preview(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.previews.append(body["thumbnail"].encode())
        return web.Response(status=204)

    async def _gateway_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.gateway_connections += 1
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": self.heartbeat_ms}})
        gw: GatewaySession | None = None
        sock = _Socket(ws)
        async for msg in sock.messages():
            if msg.type is not WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if gw is None:
                gw = await self._first_gateway_message(ws, data)
                if gw is None:
                    continue
                gw.sock = sock
            gw.ops.append(data)
            if data["op"] in (2, 6):
                continue
            await self._on_gateway_op(gw, data["op"], data.get("d"))
        return ws

    async def _first_gateway_message(self, ws, data: dict) -> GatewaySession | None:
        """IDENTIFY starts a session; RESUME re-attaches to one."""
        if data["op"] == 2:
            gw = GatewaySession(ws, session_id=f"fake-session-{len(self.gateways)}")
            gw.identified = data["d"]
            self.gateways.append(gw)
            gw.ops.append(data)
            await self._send_ready(gw)
            return gw
        if data["op"] == 6:
            d = data["d"]
            gw = next(
                (g for g in self.gateways if g.session_id == d["session_id"]), None
            )
            if gw is None:
                await ws.send_json({"op": 9, "d": False})
                return None
            gw.ws = ws
            gw.connections += 1
            gw.resumes.append(d)
            gw.ops.append(data)
            for seq, kind, payload in list(gw.history):
                if seq > (d.get("seq") or 0):
                    await ws.send_json({"op": 0, "t": kind, "s": seq, "d": payload})
            await gw.dispatch("RESUMED", {})
            return gw
        return None

    async def _send_ready(self, gw: GatewaySession) -> None:
        await gw.dispatch(
            "READY",
            {
                "v": 9,
                "user": {"id": str(self.user_id)},
                "session_id": gw.session_id,
                "guilds": [
                    {
                        "id": self.guild_id,
                        "name": "Fake Guild",
                        "icon": self.guild_icon,
                        "channels": [{"id": self.channel_id, "type": 2}],
                        **(
                            {"voice_states": self.voice_states}
                            if self.voice_states is not None
                            else {}
                        ),
                    }
                ],
                "private_channels": self.private_channels,
                "users": self.private_users,
                "resume_gateway_url": self.gateway_url,
            },
        )

    async def _on_gateway_op(self, gw: GatewaySession, op: int, d) -> None:
        if op == 1:
            gw.heartbeats.append(d)
            if self.ack_heartbeats:
                await gw.send(11)
        elif op == 4:
            self.voice_state_updates.append(d)
            await self._on_voice_state(gw, d)
        elif op == 18:
            await self._on_stream_create(gw, d)
        elif op == 19:
            self.stream_events.append(("delete", d))
            self.streams.pop(d["stream_key"], None)
            if self.stream_delete_delay:

                async def late(d=d) -> None:
                    await asyncio.sleep(self.stream_delete_delay)
                    self.stream_events.append(("delete-ack", d))
                    await gw.dispatch("STREAM_DELETE", {"stream_key": d["stream_key"]})

                self._late = asyncio.ensure_future(late())
            else:
                self.stream_events.append(("delete-ack", d))
                await gw.dispatch("STREAM_DELETE", {"stream_key": d["stream_key"]})
        elif op == 22:
            self.stream_events.append(("paused", d))

    async def _on_voice_state(self, gw: GatewaySession, d: dict) -> None:
        channel_id = d.get("channel_id")
        if channel_id in self.hidden_channels:
            return
        state = {
            "member": {"user": {"id": str(self.user_id)}},
            "user_id": str(self.user_id),
            "channel_id": channel_id,
            "guild_id": d.get("guild_id"),
            "suppress": False,
            "session_id": gw.session_id,
            "self_video": bool(d.get("self_video")),
            "self_mute": bool(d.get("self_mute")),
            "self_deaf": bool(d.get("self_deaf")),
            "request_to_speak_timestamp": None,
            "mute": False,
            "deaf": False,
            "connected_at": 0,
        }
        if not d.get("guild_id"):
            state = {
                k: state[k]
                for k in (
                    "user_id",
                    "channel_id",
                    "session_id",
                    "self_video",
                    "self_mute",
                    "self_deaf",
                )
            }
        await gw.dispatch("VOICE_STATE_UPDATE", state)
        if channel_id is not None:
            await gw.dispatch(
                "VOICE_SERVER_UPDATE",
                {
                    "token": self.voice_token,
                    "guild_id": d.get("guild_id"),
                    **({"channel_id": channel_id} if not d.get("guild_id") else {}),
                    "endpoint": self.voice_endpoint,
                },
            )

    async def _on_stream_create(self, gw: GatewaySession, d: dict) -> None:
        if self.ignore_stream_creates > 0:
            self.ignore_stream_creates -= 1
            self.stream_events.append(("ignored", d))
            return
        stream_type = d["type"]
        key = ":".join(
            filter(
                None,
                [stream_type, d.get("guild_id"), d["channel_id"], str(self.user_id)],
            )
        )
        rtc_server_id = str(10**18 + len(self.rtc_servers) * 2 + 1000)
        self.rtc_servers[rtc_server_id] = key
        self.streams[key] = {"rtc_server_id": rtc_server_id, "create": d}
        self.stream_events.append(("create", d))
        await gw.dispatch(
            "STREAM_CREATE",
            {
                "stream_type": stream_type,
                "stream_key": key,
                "rtc_server_id": rtc_server_id,
                "viewer_ids": [],
                "region": d.get("preferred_region") or "fake-region",
                "paused": False,
            },
        )
        await gw.dispatch(
            "STREAM_SERVER_UPDATE",
            {
                "stream_key": key,
                "token": self.stream_token,
                "endpoint": self.voice_endpoint,
            },
        )

    async def _voice_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sock = _Socket(ws)
        await ws.send_json(
            {"op": HELLO, "d": {"heartbeat_interval": self.heartbeat_ms}}
        )
        session: VoiceSession | None = None
        try:
            async for msg in sock.messages():
                if session is None:
                    if msg.type is not WSMsgType.TEXT:
                        continue
                    packet = json.loads(msg.data)
                    if packet["op"] == RESUME:
                        session = self._find_voice_session(packet["d"])
                        if session is None:
                            await ws.close(
                                code=4006, message=b"session no longer valid"
                            )
                            return ws
                        session.attach(ws, sock)
                        session.resumes.append(packet["d"])
                        session.ops.append((RESUME, packet["d"]))
                        if self.drop_resumes:
                            await ws.close(code=1001, message=b"going away")
                            return ws
                        await session.send_json(RESUMED, None)
                        continue
                    self._voice_count += 1
                    session = VoiceSession(self, ws, sock, index=self._voice_count)
                await session.handle_message(msg)
        finally:
            if session is not None:
                session.closed.set()
        return ws

    def _find_voice_session(self, resume: dict) -> VoiceSession | None:
        for session in self.voice_sessions:
            ident = session.identify or {}
            if str(ident.get("session_id")) == str(resume.get("session_id")) and str(
                ident.get("server_id")
            ) == str(resume.get("server_id")):
                return session
        return None

    async def wait_for(
        self, predicate: Callable[[], bool], timeout: float = 20.0, what: str = ""
    ) -> None:
        """Poll until `predicate()` holds; fail with a useful message if not."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(
            f"timed out after {timeout}s waiting for {what or predicate}"
        )

    async def wait_for_session(
        self, kind: str = "stream", timeout: float = 20.0
    ) -> VoiceSession:
        await self.wait_for(
            lambda: any(s.kind == kind for s in self.voice_sessions),
            timeout,
            f"a {kind} voice session",
        )
        return next(s for s in self.voice_sessions if s.kind == kind)
