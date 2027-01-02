"""Strawberry Stream Connection (DAVE-capable)
===========================================
"""

import asyncio
import base64
import socket
import struct
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from http import HTTPStatus
from typing import Annotated, Unpack, cast, override

import aiohttp
import davey
from tenacity import (
    AsyncRetrying,
    RetryError,
    wait_fixed,
)

from strawberry_remote.common.logs import Log, get_logger
from strawberry_remote.common.net.websocket import SocketReader
from strawberry_remote.core.media.crypto.dave import DaveSessionManager
from strawberry_remote.core.media.feedback.rtcp import (
    parse_rtcp_nack,
    rtcp_kind,
)
from strawberry_remote.core.media.frames import Media
from strawberry_remote.core.media.pace.pacer import Pacer
from strawberry_remote.core.transport.base_connection import (
    BaseConnection,
    decrypt_rtcp,
    usable_modes,
)
from strawberry_remote.core.transport.constants import (
    ANNOUNCED_MAX_BITRATE,
    DAVE_WAIT_SECONDS,
    DISCOVERY_REQUEST_LENGTH,
    DISCOVERY_REQUEST_TYPE,
    RESUME_ATTEMPTS,
    RESUME_DELAY,
    RTP_CODECS,
    UDP_DISCOVERY_REQUEST,
    UDP_SEND_BUFFER_BYTES,
    UNCONFIRMED_RESUMES,
    VOICE_TERMINAL_CLOSE_CODES,
    WS_SEND_WAIT_SECONDS,
)
from strawberry_remote.core.transport.payloads import (
    ClientDisconnectPayload,
    ClientsConnectPayload,
    ExecuteTransitionPayload,
    HeartbeatPayload,
    HelloPayload,
    IdentifyPayload,
    MediaConnectionOptions,
    PrepareEpochPayload,
    PrepareTransitionPayload,
    ReadyPayload,
    ResumeInfo,
    SelectProtocolPayload,
    SessionDescriptionPayload,
    SpeakingPayload,
    VideoPayload,
    VoiceOpCodes,
    VoicePacket,
    WireMessage,
    media_sink_wants,
    parse_packet,
    payload_dict,
    typed_payload,
)

logger = get_logger("stream_connection")

type ReconnectFn = Callable[[], Awaitable[aiohttp.ClientWebSocketResponse]]

struct.pack_into(
    ">HHI",
    UDP_DISCOVERY_REQUEST,
    0,
    DISCOVERY_REQUEST_TYPE,
    DISCOVERY_REQUEST_LENGTH,
    0,
)


class UDPProtocol(asyncio.DatagramProtocol):
    """Handles the IP discovery response."""

    def __init__(self, conn: "StreamConnection"):
        self.conn: StreamConnection = conn
        self.discovery: asyncio.Future[tuple[str, int]] | None = (
            conn.loop.create_future()
        )
        self.received: dict[str, int] = {}
        self.bytes_in: int = 0
        self._report_at: float = conn.loop.time()

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.discovery is not None and not self.discovery.done():
            if len(data) >= 74 and data[:2] == b"\x00\x02":
                ip = data[8 : data.index(0, 8)].decode("utf-8")
                port = int.from_bytes(data[-2:], "big")
                self.conn.logger.info("ip discovery: {}:{}", ip, port)
                self.discovery.set_result((ip, port))
                self.discovery = None
            return

        self.bytes_in += len(data)
        self._note_feedback(data)
        kind = self._classify(data)
        self.received[kind] = self.received.get(kind, 0) + 1
        self._report()

    def _classify(self, data: bytes) -> str:
        """Name a packet from its first bytes."""
        if len(data) < 2 or data[0] & 0xC0 != 0x80:
            return f"opaque/{len(data)}B"

        raw = data[1]
        name = rtcp_kind(data)
        if name is not None:
            return f"rtcp {name}"

        payload_type = raw & 0x7F
        codec = RTP_CODECS.get(payload_type)
        if codec is not None:
            marker = "M" if raw & 0x80 else ""
            ssrc = int.from_bytes(data[8:12], "big") if len(data) >= 12 else 0
            return f"rtp {codec}{marker} ssrc={ssrc}"
        return f"opaque pt={payload_type}/{len(data)}B"

    def _note_feedback(self, data: bytes) -> None:
        """Handle RTCP feedback from the media server."""
        if len(data) < 12:
            return
        kind = rtcp_kind(data)
        if kind not in ("NACK", "PLI", "FIR", "SR", "RR"):
            return

        conn = self.conn
        try:
            key = conn.secret_key
            if key is None:
                return
            body = decrypt_rtcp(data, key, conn.transport_mode)
        except Exception as exc:
            logger.debug(
                "could not decrypt an RTCP packet ({} bytes): {}", len(data), exc
            )
            conn.note_rtcp_feedback("rtcp-ish", 0)
            return

        if kind == "NACK":
            self._resend_nacked(body)
        elif kind in ("PLI", "FIR"):
            media_ssrc = int.from_bytes(body[8:12], "big")
            conn.note_rtcp_feedback(kind, media_ssrc)
            if media_ssrc == conn.video_ssrc and conn.resend_keyframe():
                conn.logger.info("replayed the last key frame for a {}", kind)
        else:
            conn.note_rtcp_feedback(kind, int.from_bytes(body[4:8], "big"))

    def _resend_nacked(self, body: bytes) -> None:
        """Rebuild and resend the video packets a NACK asks for."""
        conn = self.conn
        named = list(parse_rtcp_nack(body))
        if not conn.rtx_enabled or not conn.rtx_ssrc or conn.secret_key is None:
            return

        requested = [
            sequence for media_ssrc, sequence in named if media_ssrc == conn.video_ssrc
        ]
        if not requested:
            conn.logger.info(
                "nack named {}, not our video ssrc {} - not resending",
                sorted({media_ssrc for media_ssrc, _ in named}) or "nothing",
                conn.video_ssrc,
            )
            return

        budget = conn.nack_gate.allow(time.monotonic(), len(requested))
        resent = 0
        for sequence in requested:
            if resent >= budget:
                break
            if conn.send_rtx(sequence):
                resent += 1

        sender_ssrc = int.from_bytes(body[4:8], "big")
        conn.note_rtcp_feedback(
            "NACK", sender_ssrc, requested=len(requested), answered=resent
        )
        if resent:
            conn.logger.debug("rtx: resent {}/{} video packets", resent, len(requested))

    def _report(self) -> None:
        now = self.conn.loop.time()
        elapsed = now - self._report_at
        if elapsed < 10:
            return
        summary = ", ".join(f"{k} x{v}" for k, v in sorted(self.received.items()))
        self.conn.logger.info(
            "received {} bytes ({:.1f} kbps): {}",
            f"{self.bytes_in:,}",
            self.bytes_in * 8 / elapsed / 1000,
            summary or "nothing",
        )
        self.received.clear()
        self.bytes_in = 0
        self._report_at = now

    @override
    def error_received(self, exc: Exception) -> None:
        self.conn.logger.warning("UDP error received: {}", exc)

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        if exc is not None:
            self.conn.logger.warning("UDP connection lost: {}", exc)


class StreamConnection(BaseConnection):
    SPEAKING_ACTIVE: int = 2

    transport_mode: str
    secret_key: bytes | None

    def __init__(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        user_id: str,
        channel_id: str | None,
        *,
        stream_key: "str | None" = None,
        dave_channel_id: "str | None" = None,
        video_codec: str = "H264",
        video_extension: bool = True,
        camera: bool = False,
        reconnect: "ReconnectFn | None" = None,
        resume: "ResumeInfo | None" = None,
    ):
        super().__init__(video_codec=video_codec, video_extension=video_extension)
        self.camera: bool = camera
        self.logger: Log = get_logger("stream_connection")
        self.loop: asyncio.AbstractEventLoop = asyncio.get_event_loop()
        self.ws: aiohttp.ClientWebSocketResponse = ws
        self._reconnect: ReconnectFn | None = reconnect
        self._resume_info: ResumeInfo | None = resume
        self.lost: Annotated[
            asyncio.Event, "set when the session is gone for good; `lost_code` says why"
        ] = asyncio.Event()
        self.lost_code: int | None = None
        self.resumes: Annotated[int, "websockets opened after the first (resumes)"] = 0
        self._unconfirmed: Annotated[
            int, "resumes sent in a row that Discord never confirmed"
        ] = 0
        self._ws_ready: asyncio.Event = asyncio.Event()
        self._ws_ready.set()
        self._hb_acked: bool = True
        self.on_close: Callable[[], Awaitable[None]] | None = None

        group_id = dave_channel_id or channel_id
        if group_id is None:
            raise TypeError("a channel id is required for the DAVE group")
        self.dave_manager: DaveSessionManager = DaveSessionManager(
            int(user_id),
            int(group_id),
            self._schedule_send_json,
            self._schedule_send_binary,
        )
        self.attach_dave(self.dave_manager)

        self.stream_key: str | None = stream_key

        self.ws_handler_task: asyncio.Task[None] = self.loop.create_task(
            self.handle_incoming()
        )
        self.heartbeat_task: asyncio.Task[None] | None = None
        self.ws_sequence: int = -1

        self.udp_transport: asyncio.DatagramTransport | None = None
        self._send_failed: bool = False
        self.udp_protocol: UDPProtocol | None = None

        self.nonce: int = 0
        self.failed: Annotated[
            Exception | None,
            "set when the handshake cannot succeed",
        ] = None
        self.rtc_connection_id: str | None = None
        self.experiments: list[str] = []
        self._video_wanted: bool = False

        self.transport_ready: asyncio.Event = asyncio.Event()
        self._closed: bool = False
        self.packet_size: int = 1200
        self.video_frame_interval: float = 0.033
        self.pacer: Pacer = Pacer(self.loop, self._send_datagram)

    async def _send_json(self, op: int, data: Mapping[str, object]) -> None:
        if op not in (VoiceOpCodes.HEARTBEAT, VoiceOpCodes.HEARTBEAT_ACK):
            self.logger.debug("send op {}: {}", VoiceOpCodes(op).name, data)
        await self._wait_ws()
        await self.ws.send_json({"op": op, "d": data})

    async def _send_binary(self, op: int, payload: bytes) -> None:
        self.logger.debug("send binary op {} ({} bytes)", op, len(payload))
        await self._wait_ws()
        await self.ws.send_bytes(bytes((op,)) + payload)

    async def _wait_ws(self) -> None:
        """Hold a send while the websocket is being resumed."""
        if not self._ws_ready.is_set():
            _ = await asyncio.wait_for(self._ws_ready.wait(), WS_SEND_WAIT_SECONDS)

    def _schedule_send_json(self, op: int, data: Mapping[str, object]) -> None:
        _ = self.loop.create_task(self._guarded(self._send_json(op, data)))

    def _schedule_send_binary(self, op: int, payload: bytes) -> None:
        _ = self.loop.create_task(self._guarded(self._send_binary(op, payload)))

    async def _guarded(self, coro: Coroutine[object, object, None]) -> None:
        try:
            await coro
        except Exception as e:
            self.logger.warning("Websocket send failed: {}", e)

    async def close(self) -> None:
        """Tear the connection down."""
        self._closed = True
        for task in (self.ws_handler_task, self.heartbeat_task):
            if task is not None:
                _ = task.cancel()
        try:
            if self.on_close is not None:
                callback, self.on_close = self.on_close, None
                await callback()
        finally:
            if not self.ws.closed:
                _ = await self.ws.close()
            await self.pacer.close()
            self._close_udp()

    async def __aenter__(self) -> "StreamConnection":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def handle_incoming(self) -> None:
        """Read the voice websocket; when it ends, resume or give up."""
        try:
            while not self._closed:
                reader = SocketReader(self.ws)
                await self._read_until_closed(reader)
                code = self._close_code(reader)
                self.logger.info("voice websocket closed: code={}", code)
                if self._closed:
                    break
                if not await self._can_resume(code):
                    self._mark_lost(code)
                    return
        finally:
            if self.heartbeat_task is not None:
                _ = self.heartbeat_task.cancel()

    async def _read_until_closed(self, reader: SocketReader) -> None:
        try:
            async for msg in reader.messages():
                await self._on_message(cast("WireMessage", msg))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger.warning("voice websocket read failed: {!r}", exc)

    def _close_code(self, reader: SocketReader) -> int | None:
        if reader.close_code is not None:
            return reader.close_code
        return self.ws.close_code

    async def _can_resume(self, code: int | None) -> bool:
        if self._unconfirmed >= UNCONFIRMED_RESUMES:
            self.logger.error(
                "{} resumes in a row were never confirmed; giving up", self._unconfirmed
            )
            return False
        return (
            self._reconnect is not None
            and self._resume_info is not None
            and code not in VOICE_TERMINAL_CLOSE_CODES
            and await self._resume()
        )

    def _mark_lost(self, code: "int | None") -> None:
        self.lost_code = code
        self.lost.set()
        self.logger.error("voice session lost (code {})", code)

    async def _resume(self) -> bool:
        """Reopen the websocket and RESUME. False once the attempts run out."""
        assert self._reconnect is not None and self._resume_info is not None
        self._ws_ready.clear()
        if self.heartbeat_task is not None:
            _ = self.heartbeat_task.cancel()
        if self._closed:
            return False
        retrying = AsyncRetrying(
            stop=lambda state: self._closed or state.attempt_number >= RESUME_ATTEMPTS,
            wait=wait_fixed(RESUME_DELAY),
            before_sleep=lambda state: self.logger.warning(
                "voice resume attempt {}/{} failed: {!r}",
                state.attempt_number,
                RESUME_ATTEMPTS,
                state.outcome.exception() if state.outcome else None,
            ),
        )
        tries = 0
        try:
            async for attempt in retrying:
                with attempt:
                    self.ws = await self._reconnect()
                    await self.ws.send_json(
                        {
                            "op": VoiceOpCodes.RESUME,
                            "d": {**self._resume_info, "seq_ack": self.ws_sequence},
                        }
                    )
                tries = attempt.retry_state.attempt_number
        except RetryError:
            return False
        self.resumes += 1
        self._unconfirmed += 1
        self._ws_ready.set()
        self.logger.info("voice websocket reopened, resuming (attempt {})", tries)
        return True

    async def _on_message(self, msg: WireMessage) -> None:
        try:
            if msg.type is aiohttp.WSMsgType.BINARY:
                await self._on_binary(cast("bytes", msg.data))
            elif msg.type is aiohttp.WSMsgType.TEXT:
                await self._on_text(msg)
        except Exception:
            self.logger.exception("Error handling voice websocket message")

    async def _on_binary(self, data: bytes) -> None:
        self.ws_sequence = int.from_bytes(data[:2], "big")
        self.logger.debug(
            "recv binary op {} ({} bytes, seq {})",
            data[2],
            len(data),
            self.ws_sequence,
        )
        await self.handle_binary(data[2], data[3:])

    async def _on_text(self, msg: WireMessage) -> None:
        packet = parse_packet(msg.json())
        seq = packet.get("seq")
        if seq:
            self.ws_sequence = seq
        await self.handle_json(packet)

    async def handle_json(self, packet: VoicePacket) -> None:
        op = packet["op"]
        data = payload_dict(packet.get("d"))
        self.logger.debug("recv op {}", VoiceOpCodes(op).name)

        match op:
            case VoiceOpCodes.HELLO:
                hello = typed_payload(HelloPayload, data)
                self.heartbeat_task = self.loop.create_task(
                    self.setup_heartbeat(hello["heartbeat_interval"])
                )

            case VoiceOpCodes.READY:
                await self._on_ready(typed_payload(ReadyPayload, data))

            case VoiceOpCodes.SESSION_DESCRIPTION:
                await self._on_session_description(
                    typed_payload(SessionDescriptionPayload, data)
                )

            case VoiceOpCodes.MEDIA_SINK_WANTS:
                self.on_media_sink_wants(data)

            case VoiceOpCodes.CLIENTS_CONNECT:
                self.dave_manager.on_clients_connect(
                    typed_payload(ClientsConnectPayload, data)["user_ids"]
                )

            case VoiceOpCodes.CLIENT_DISCONNECT:
                self.dave_manager.on_client_disconnect(
                    typed_payload(ClientDisconnectPayload, data)["user_id"]
                )

            case VoiceOpCodes.DAVE_PREPARE_TRANSITION:
                transition = typed_payload(PrepareTransitionPayload, data)
                self.dave_manager.on_prepare_transition(
                    transition["transition_id"], transition["protocol_version"]
                )

            case VoiceOpCodes.DAVE_EXECUTE_TRANSITION:
                self.dave_manager.on_execute_transition(
                    typed_payload(ExecuteTransitionPayload, data)["transition_id"]
                )

            case VoiceOpCodes.DAVE_PREPARE_EPOCH:
                epoch = typed_payload(PrepareEpochPayload, data)
                self.dave_manager.on_prepare_epoch(
                    epoch["epoch"], epoch["protocol_version"]
                )

            case VoiceOpCodes.HEARTBEAT_ACK:
                self._hb_acked = True
                self.heartbeat.ack()
                self.logger.debug("Heartbeat ACK.")

            case VoiceOpCodes.RESUMED:
                self._unconfirmed = 0
                self.logger.info("voice session resumed")

            case _:
                self.logger.debug("voice op {} has no handler: {}", op, data)

    async def _on_ready(self, ready: ReadyPayload) -> None:
        streams = ready.get("streams") or []
        stream = streams[0] if streams else None
        self.logger.info(
            "ready: ssrc {}, video ssrc {} (server streams: {})",
            ready["ssrc"],
            stream["ssrc"] if stream else "none",
            streams or "none",
        )
        if not stream:
            requested = self.requested_codec or self.video_codec
            self.logger.warning(
                "no video stream allocated ({}); video cannot go out on ssrc {} + 1",
                requested.name,
                ready["ssrc"],
            )
        self.set_ssrc(
            ready["ssrc"],
            video_ssrc=stream["ssrc"] if stream else None,
            rtx_ssrc=stream["rtx_ssrc"] if stream else None,
        )
        if stream:
            rid = stream.get("rid")
            if rid:
                self.set_rid(rid)

        offered = ready.get("modes", [])
        modes = usable_modes(offered)
        if not modes:
            self._fail(ValueError(f"Voice server offers no mode we support: {offered}"))
            return
        self.transport_mode = modes[0]
        self.rtc_connection_id = ready.get("rtc_connection_id")
        self.experiments = list(ready.get("experiments") or [])
        await self._setup_udp(ready["ip"], ready["port"], modes[0])

    async def _on_session_description(
        self, description: SessionDescriptionPayload
    ) -> None:
        self.set_video_codec(description.get("video_codec"))
        mode = description["mode"]
        if mode not in usable_modes([mode]):
            self._fail(
                RuntimeError(f"server selected unsupported transport mode {mode!r}")
            )
            return
        self.transport_mode = mode
        self.secret_key = bytes(description["secret_key"])
        self.logger.info(
            "session description: mode={} dave={} audio={} video={}",
            description.get("mode"),
            description.get("dave_protocol_version"),
            description.get("audio_codec"),
            description.get("video_codec"),
        )
        self.transport_ready.set()
        self.dave_manager.on_session_description(
            description.get("dave_protocol_version", 0)
        )
        await self.set_video_state(False)
        if self.camera:
            self.logger.info("announcing camera video to the server")
            await self.set_video_state(True, *self.camera_params)

    def _fail(self, error: Exception) -> None:
        """Fail the handshake now, so the caller sees why rather than a timeout."""
        self.logger.error("{}", error)
        self.failed = error
        self.transport_ready.set()

    @property
    def encryption_mode(self) -> "str | None":
        """The negotiated transport cipher (None until the handshake ends)."""
        return self.transport_mode if self.secret_key is not None else None

    async def handle_binary(self, op: int, payload: bytes) -> None:
        match op:
            case VoiceOpCodes.DAVE_MLS_EXTERNAL_SENDER:
                self.dave_manager.on_external_sender(payload)

            case VoiceOpCodes.DAVE_MLS_PROPOSALS:
                self.dave_manager.on_proposals(payload[0], payload[1:])

            case VoiceOpCodes.DAVE_MLS_ANNOUNCE_COMMIT_TRANSITION:
                transition_id = int.from_bytes(payload[:2], "big")
                self.dave_manager.on_commit(payload[2:], transition_id)

            case VoiceOpCodes.DAVE_MLS_WELCOME:
                transition_id = int.from_bytes(payload[:2], "big")
                self.dave_manager.on_welcome(payload[2:], transition_id)

            case _:
                pass

    async def setup_heartbeat(self, interval: float) -> None:
        self._hb_acked = True
        ws = self.ws
        while not ws.closed:
            if not self._hb_acked:
                self.logger.warning("no voice heartbeat ACK; dropping the websocket")
                try:
                    _ = await asyncio.wait_for(ws.close(code=4000), 5)
                except Exception as exc:
                    self.logger.debug("closing the stalled websocket failed: {}", exc)
                return
            self._hb_acked = False
            heartbeat: HeartbeatPayload = {
                "t": int(time.time() * 1000),
                "seq_ack": self.ws_sequence,
            }
            self.heartbeat.beat()
            await self._send_json(VoiceOpCodes.HEARTBEAT, heartbeat)
            self.send_udp_keepalive()
            await asyncio.sleep(interval / 1000)

    async def _setup_udp(self, ip: str, port: int, transport_mode: str) -> None:
        """Async UDP connection + IP discovery, straight on the event loop."""
        self.logger.info(
            "connecting udp to {}:{} (ssrc {}, mode {})",
            ip,
            port,
            self.ssrc,
            transport_mode,
        )
        transport, protocol = await self.loop.create_datagram_endpoint(
            lambda: UDPProtocol(self), remote_addr=(ip, port)
        )
        sock = cast("socket.socket | None", transport.get_extra_info("socket"))
        if sock is not None:
            try:
                sock.setsockopt(
                    socket.SOL_SOCKET, socket.SO_SNDBUF, UDP_SEND_BUFFER_BYTES
                )
            except OSError as e:
                self.logger.debug("could not raise the udp send buffer: {}", e)
        self.udp_transport, self.udp_protocol = transport, protocol
        self.pacer.start()
        self.logger.info(
            "udp socket bound to {}",
            cast("object", transport.get_extra_info("sockname")),
        )

        request = bytearray(UDP_DISCOVERY_REQUEST)
        struct.pack_into(">I", request, 4, self.ssrc)
        transport.sendto(request)
        self.logger.info("sent ip discovery request")

        assert protocol.discovery is not None
        try:
            async with asyncio.timeout(10):
                our_ip, our_port = await protocol.discovery
        except TimeoutError as e:
            raise RuntimeError(
                f"No IP discovery response from {ip}:{port} within 10s"
            ) from e

        select: SelectProtocolPayload = {
            "protocol": "udp",
            "codecs": self.codecs(),
            "data": {"address": our_ip, "port": our_port, "mode": transport_mode},
        }
        if self.rtc_connection_id:
            select["rtc_connection_id"] = self.rtc_connection_id
        if self.experiments:
            select["experiments"] = self.experiments
        await self._send_json(VoiceOpCodes.SELECT_PROTOCOL, select)

    def on_media_sink_wants(self, data: Mapping[str, object]) -> None:
        """op 15: which of our streams the far end wants, and at what quality."""
        wants, any_want, pixel_counts = media_sink_wants(data)
        self.logger.info(
            "media sink wants: {} (any {}, pixels {})",
            ", ".join(f"ssrc {s} -> {q}" for s, q in sorted(wants.items())) or "none",
            any_want,
            pixel_counts or "none",
        )

        wanted = wants.get(self.video_ssrc, any_want)
        wants_video = isinstance(wanted, int) and wanted > 0
        if wants_video and not self._video_wanted:
            self._video_wanted = True
            if self.resend_keyframe():
                self.logger.info(
                    "video ssrc {} is newly wanted: replayed a key frame",
                    self.video_ssrc,
                )
        elif not wants_video:
            self._video_wanted = False

    def send_udp_keepalive(self) -> None:
        if self.udp_transport is not None:
            self.send_packet(b"\x80\xc8\x00\x00")

    @override
    def send_packet(self, packet: bytes, media: Media | None = None) -> None:
        """Thread-safe: media packets arrive from the playback threads."""
        if self.udp_transport is None:
            if not self._closed:
                raise ValueError("UDP connection not established")
            return

        self.pacer.submit(packet, media)

    @override
    def order_next_frames(self) -> None:
        self.pacer.arm_order()

    def set_video_bitrate(self, bitrate: int) -> None:
        """Derive the packet interval from the video bitrate we encode at."""
        self.pacer.interval = max(
            0.0005, min(0.05, self.packet_size * 8 / max(bitrate, 1))
        )
        self.logger.info(
            "video pacing: {:.2f} ms per packet ({:.0f} packets/s at {} bytes)",
            self.pacer.interval * 1000,
            1 / self.pacer.interval,
            self.packet_size,
        )

    def _send_datagram(self, packet: bytes) -> None:
        """Send one datagram, if there is still a socket to send it on."""
        transport = self.udp_transport
        if transport is None or transport.is_closing():
            return
        try:
            transport.sendto(packet)
        except OSError as exc:
            if not self._send_failed:
                self._send_failed = True
                self.logger.warning(
                    "UDP send failed ({}); dropping packets from now on",
                    exc,
                )

    def _close_udp(self) -> None:
        if self.udp_transport is not None:
            self.udp_transport.close()
            self.udp_transport = None

    async def set_speaking(self, speaking: bool) -> None:
        payload: SpeakingPayload = {
            "speaking": 2 if speaking else 0,
            "delay": 0,
            "ssrc": self.ssrc,
        }
        await self._send_json(VoiceOpCodes.SPEAKING, payload)

    async def wait_dave_ready(self) -> None:
        """Hold media until the DAVE group is up, or give up on it."""
        if not self.dave_manager.protocol_version:
            return
        if not self.dave_manager.connected_user_ids:
            return

        manager = self.dave_manager
        if manager.ready_event.is_set():
            return
        self.logger.info("waiting for the DAVE group before sending media")
        ready = asyncio.ensure_future(manager.ready_event.wait())
        dropped = asyncio.ensure_future(manager.downgraded_event.wait())
        try:
            done, _ = await asyncio.wait(
                {ready, dropped},
                timeout=DAVE_WAIT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            _ = ready.cancel()
            _ = dropped.cancel()
        if not done:
            self.logger.warning(
                "no DAVE group after {}s, streaming transport-only", DAVE_WAIT_SECONDS
            )

    async def set_video_state(
        self,
        state: bool,
        width: int = 1280,
        height: int = 720,
        framerate: int = 30,
        bitrate: "int | None" = None,
    ) -> None:
        if not state:
            withdrawn: VideoPayload = {
                "audio_ssrc": self.ssrc,
                "video_ssrc": 0,
                "rtx_ssrc": 0,
                "streams": [],
            }
            await self._send_json(VoiceOpCodes.VIDEO, withdrawn)
            return

        self.set_video_resolution((width, height))

        if bitrate is None:
            bitrate = ANNOUNCED_MAX_BITRATE

        self.logger.info(
            "video stream: {}x{} @ {}fps, max_bitrate {} bps (ssrc: {}, rtx: {})",
            width,
            height,
            framerate,
            bitrate,
            self.video_ssrc,
            self.rtx_ssrc,
        )

        announced: VideoPayload = {
            "audio_ssrc": self.ssrc,
            "video_ssrc": self.video_ssrc,
            "rtx_ssrc": self.rtx_ssrc,
            "streams": [
                {
                    "type": "video",
                    "rid": "100",
                    "ssrc": self.video_ssrc,
                    "active": True,
                    "quality": 100,
                    "rtx_ssrc": self.rtx_ssrc,
                    "max_bitrate": bitrate,
                    "max_framerate": framerate,
                    "max_resolution": {
                        "type": "fixed",
                        "width": width,
                        "height": height,
                    },
                }
            ],
        }
        await self._send_json(VoiceOpCodes.VIDEO, announced)

    async def set_preview(
        self,
        session: aiohttp.ClientSession,
        api_endpoint: str,
        authorization_token: str,
        preview: bytes,
        preview_type: str = "image/jpeg",
    ) -> bool:
        if self.stream_key is None:
            raise ValueError("Stream key for the stream connection is not set")
        return await upload_stream_preview(
            session,
            api_endpoint,
            authorization_token,
            self.stream_key,
            preview,
            preview_type,
        )


async def upload_stream_preview(
    session: aiohttp.ClientSession,
    api_endpoint: str,
    authorization_token: str,
    stream_key: str,
    preview: bytes,
    preview_type: str = "image/jpeg",
) -> bool:
    """Set the thumbnail Discord shows for a Go Live stream; True if it took it."""
    async with session.post(
        f"{api_endpoint}/streams/{stream_key}/preview",
        headers={"Authorization": authorization_token},
        json={
            "thumbnail": (
                f"data:{preview_type};base64,"
                f"{base64.b64encode(preview).decode('utf-8')}"
            )
        },
    ) as response:
        return response.status == HTTPStatus.NO_CONTENT


class VoiceChannelConnection(StreamConnection):
    """Voice channel audio over the same UDP + DAVE transport."""

    SPEAKING_ACTIVE: int = 1


async def open_media_connection[Connection: StreamConnection](
    session: aiohttp.ClientSession,
    connection_class: type[Connection],
    **kwargs: Unpack[MediaConnectionOptions],
) -> Connection:
    """Connect a media connection and return it transport-ready."""
    endpoint = kwargs["endpoint"]
    url = endpoint if "://" in endpoint else f"wss://{endpoint}/"

    async def open_socket() -> aiohttp.ClientWebSocketResponse:
        return await session.ws_connect(url, params={"v": "8"})

    ws = await open_socket()
    server_id = (
        kwargs.get("rtc_server_id") or kwargs.get("guild_id") or kwargs["channel_id"]
    )
    conn: Connection | None = None
    try:
        identify: IdentifyPayload = {
            "server_id": server_id,
            "user_id": kwargs["user_id"],
            "session_id": kwargs["session_id"],
            "token": kwargs["token"],
            "max_dave_protocol_version": davey.DAVE_PROTOCOL_VERSION,
            "video": True,
            "streams": [
                {
                    "type": kwargs.get("stream_type", "screen"),
                    "rid": "100",
                    "quality": 100,
                }
            ],
        }
        await ws.send_json({"op": VoiceOpCodes.IDENTIFY, "d": identify})

        conn = connection_class(
            ws,
            user_id=kwargs["user_id"],
            channel_id=kwargs["channel_id"],
            stream_key=kwargs.get("stream_key"),
            dave_channel_id=kwargs.get("dave_channel_id"),
            video_codec=kwargs.get("video_codec", "H264"),
            video_extension=kwargs.get("video_extension", True),
            camera=kwargs.get("camera", False),
            reconnect=open_socket,
            resume={
                "server_id": server_id,
                "session_id": kwargs["session_id"],
                "token": kwargs["token"],
            },
        )

        async with asyncio.timeout(30):
            _ = await conn.transport_ready.wait()
        if conn.failed is not None:
            raise conn.failed
        return conn
    except TimeoutError as e:
        await _abandon(ws, conn)
        raise RuntimeError(
            "Voice handshake timed out: no session description received."
        ) from e
    except BaseException:
        await _abandon(ws, conn)
        raise


async def _abandon(
    ws: aiohttp.ClientWebSocketResponse, conn: StreamConnection | None
) -> None:
    """A handshake that failed: close what it opened. The connection, once made,
    may own a UDP transport, a pacer and tasks as well as the socket."""
    try:
        if conn is not None:
            await conn.close()
        elif not ws.closed:
            _ = await ws.close()
    except Exception as exc:
        logger.warning("a failed media handshake did not close cleanly: {!r}", exc)


async def create_stream_connection(
    session: aiohttp.ClientSession, **kwargs: Unpack[MediaConnectionOptions]
) -> StreamConnection:
    """Connect a Go Live stream connection."""
    return await open_media_connection(session, StreamConnection, **kwargs)


async def create_voice_connection(
    session: aiohttp.ClientSession, **kwargs: Unpack[MediaConnectionOptions]
) -> VoiceChannelConnection:
    """Voice channel media connection: audio, and camera video when asked."""
    _ = kwargs.setdefault("stream_type", "video")
    return await open_media_connection(session, VoiceChannelConnection, **kwargs)
