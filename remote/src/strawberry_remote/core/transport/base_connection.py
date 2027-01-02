"""The media half of a connection: RTP senders, SSRCs, transport crypto, RTX.

`BaseConnection` is the `PacketSink` its `RtpSender`s send into. The senders
are handed the sink per call and keep no reference to it, so neither side owns
the other. StreamConnection adds what is specific to a live connection: the
websocket, the UDP endpoint and the DAVE session.
"""

import functools
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Annotated, Protocol

from nacl.bindings import (
    crypto_aead_aes256gcm_decrypt,
    crypto_aead_aes256gcm_encrypt,
    crypto_aead_xchacha20poly1305_ietf_decrypt,
    crypto_aead_xchacha20poly1305_ietf_encrypt,
)

from strawberry_remote.common.logs import Log, get_logger
from strawberry_remote.core.media.codecs.constants import OPUS_PAYLOAD_TYPE
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS, VideoCodec
from strawberry_remote.core.media.codecs.specs import video_codec as resolve_codec
from strawberry_remote.core.media.feedback.constants import (
    RTX_CACHE_MAX_PACKETS,
    RTX_MAX_PER_NACK,
    RTX_MAX_PER_SECOND,
)
from strawberry_remote.core.media.feedback.rtx import CachedPacket, NackGate, RtxCache
from strawberry_remote.core.media.frames import Frame, FrameData, Media
from strawberry_remote.core.media.packetize import (
    OpusPacketizer,
    VP9Packetizer,
    video_packetizer,
)
from strawberry_remote.core.media.rtp import HeaderExtension, RtpSender
from strawberry_remote.core.transport.constants import (
    AES_TRANSPORT_MODE,
    INITIAL_LITE_NONCE,
    REPORT_INTERVAL,
    RTCP_HEADER_LEN,
    SUPPORTED_MODES,
    TRANSPORT_MODE,
)
from strawberry_remote.core.transport.state import (
    CodecAdvertisement,
    ConnectionSnapshot,
    FeedbackCounters,
    FeedbackTotals,
    HeartbeatStats,
    MediaTotals,
    ReportWindow,
    SendStats,
)

logger = get_logger("base_connection")


@dataclass(frozen=True)
class EncryptionMode:
    """One of Discord's `aead_*_rtpsize` transport modes."""

    encrypt: Callable[[bytes, bytes, bytes, bytes], bytes]
    decrypt: Callable[[bytes, bytes, bytes, bytes], bytes]
    nonce_size: Annotated[int, "Nonce length the cipher wants, counter included."]
    available: Annotated[
        Callable[[], bool],
        "Whether this build and CPU can actually run it",
    ] = lambda: True

    def nonce(self, counter: int) -> bytes:
        return counter.to_bytes(4, "little") + b"\x00" * (self.nonce_size - 4)


@functools.cache
def _aes_gcm_usable() -> bool:
    try:
        _ = crypto_aead_aes256gcm_encrypt(b"x", b"", bytes(12), bytes(32))
    except Exception as exc:
        logger.debug("AES-256-GCM is not available in this libsodium: {}", exc)
        return False
    return True


ENCRYPTION_MODES: "dict[str, EncryptionMode]" = {
    TRANSPORT_MODE: EncryptionMode(
        crypto_aead_xchacha20poly1305_ietf_encrypt,
        crypto_aead_xchacha20poly1305_ietf_decrypt,
        24,
    ),
    AES_TRANSPORT_MODE: EncryptionMode(
        crypto_aead_aes256gcm_encrypt,
        crypto_aead_aes256gcm_decrypt,
        12,
        available=_aes_gcm_usable,
    ),
}


def register_cipher(
    name: str, mode: EncryptionMode, *, preferred: bool = False
) -> None:
    """Add a transport cipher; `preferred` puts it ahead of the existing ones."""
    ENCRYPTION_MODES[name] = mode
    order = [m for m in SUPPORTED_MODES if m != name]
    order.insert(0 if preferred else len(order), name)
    SUPPORTED_MODES[:] = order


def usable_modes(offered: "Iterable[str]") -> list[str]:
    """The modes to choose from: offered by the server, runnable here, and in
    our order of preference."""
    offered = set(offered)
    return [
        mode
        for mode in SUPPORTED_MODES
        if mode in offered and ENCRYPTION_MODES[mode].available()
    ]


def rtpsize_nonce(counter: int, mode: str = TRANSPORT_MODE) -> bytes:
    """The on-wire 4-byte counter, zero-padded to the cipher's nonce length."""
    return ENCRYPTION_MODES[mode].nonce(counter)


def _aead_encrypt(
    message: bytes, aad: bytes, nonce: bytes, key: bytes, mode: str
) -> bytes:
    return ENCRYPTION_MODES[mode].encrypt(message, aad, nonce, key)


def _aead_decrypt(
    ciphertext: bytes, aad: bytes, nonce: bytes, key: bytes, mode: str
) -> bytes:
    return ENCRYPTION_MODES[mode].decrypt(ciphertext, aad, nonce, key)


def encrypt_rtp(
    header: bytes,
    payload: bytes,
    key: bytes,
    counter: int,
    mode: str = TRANSPORT_MODE,
) -> bytes:
    """Encrypt one RTP packet."""
    if header[0] & 0x10:
        aad, message = bytes(header + payload[:4]), bytes(payload[4:])
    else:
        aad, message = bytes(header), bytes(payload)
    ciphertext = _aead_encrypt(message, aad, rtpsize_nonce(counter, mode), key, mode)
    return aad + ciphertext + counter.to_bytes(4, "little")


def decrypt_rtp(
    packet: bytes, key: bytes, mode: str = TRANSPORT_MODE
) -> tuple[bytes, bytes]:
    """Inverse of `encrypt_rtp`; returns (header, payload-after-header)."""
    header_size = 12 + 4 * (packet[0] & 0x0F)
    if packet[0] & 0x10:
        header_size += 4
    header, ciphertext = packet[:header_size], packet[header_size:-4]
    counter = int.from_bytes(packet[-4:], "little")
    message = _aead_decrypt(ciphertext, header, rtpsize_nonce(counter, mode), key, mode)
    return header, message


def decrypt_rtcp(packet: bytes, key: bytes, mode: str = TRANSPORT_MODE) -> bytes:
    """Decrypt one RTCP packet, returning it whole: header plus body."""
    if len(packet) < RTCP_HEADER_LEN + 4 + 16:
        raise ValueError("RTCP packet too short")
    header = packet[:RTCP_HEADER_LEN]
    ciphertext = packet[RTCP_HEADER_LEN:-4]
    counter = int.from_bytes(packet[-4:], "little")
    body = _aead_decrypt(ciphertext, header, rtpsize_nonce(counter, mode), key, mode)
    return header + body


class _DaveHandle(Protocol):
    """The slice of the DAVE session this class reads: the current MLS session."""

    @property
    def session_or_none(self) -> object | None: ...


class BaseConnection:
    """Media side of a connection: RTP senders, SSRCs, transport crypto, RTX."""

    logger: Log
    secret_key: bytes | None
    nonce: int
    requested_codec: VideoCodec | None
    video_codec: VideoCodec
    video_extension: bool
    ssrc: int
    video_ssrc: int
    rtx_ssrc: int
    transport_mode: Annotated[
        str, "aead cipher for the transport; op 4 says which one the server picked"
    ]
    dump_rtp: Annotated[
        bool, "`--dump-rtp`: print each packet's plaintext structure before encryption"
    ]
    camera_params: Annotated[
        tuple[int, int, int],
        "announced up front for camera sessions",
    ]
    rid: str
    audio_sender: RtpSender
    video_sender: RtpSender
    stats: SendStats
    feedback: FeedbackCounters
    report_window: ReportWindow
    rtx_enabled: bool
    rtx_cache: RtxCache
    nack_gate: NackGate
    dave: _DaveHandle | None = None
    media_stream_type: Annotated[str, "'video' for a camera, 'screen' for Go Live"] = (
        "video"
    )

    def __init__(
        self,
        video_codec: str = "H264",
        video_extension: bool = True,
        clock: Callable[[], float] | None = None,
    ):
        self.logger = get_logger("base_connection")
        self._clock: Callable[[], float] = clock or time.monotonic

        self.secret_key = None
        self.nonce = INITIAL_LITE_NONCE
        self._nonce_lock: threading.Lock = threading.Lock()
        self.send_order: threading.Lock = threading.Lock()
        self._sending_epoch: object = object()

        choice = (video_codec or "").strip().lower()
        self.requested_codec = None if choice in ("", "auto") else resolve_codec(choice)
        self.video_codec = self.requested_codec or next(iter(VIDEO_CODECS.values()))
        self.video_extension = video_extension

        self.ssrc = 0
        self.video_ssrc = 0
        self.rtx_ssrc = 0
        self.transport_mode = TRANSPORT_MODE
        self.dump_rtp = False
        self.camera_params = (1280, 720, 30)
        self._video_resolution: tuple[int, int] | None = None
        self.keyframe: Frame | None = None
        self.keyframe_epoch: object | None = None
        self.rid = "100"

        self.audio_sender = RtpSender(OpusPacketizer(), payload_type=OPUS_PAYLOAD_TYPE)
        self.video_sender = self._build_video_sender()

        self.stats = SendStats()
        self.feedback = FeedbackCounters()
        self.heartbeat: HeartbeatStats = HeartbeatStats(self._clock)
        self._feedback_totals: FeedbackTotals = FeedbackTotals()
        self._rtx_resent: int = 0
        self._opened_at: float = self._clock()
        self.report_window = ReportWindow(self._clock)

        self.rtx_enabled = True
        self.rtx_cache = RtxCache(RTX_CACHE_MAX_PACKETS)
        self.nack_gate = NackGate(RTX_MAX_PER_NACK, RTX_MAX_PER_SECOND)

    def _build_video_sender(self) -> RtpSender:
        """A sender for the current codec, keeping the stream's identity."""
        extension = (
            HeaderExtension(rid=self.rid, stream_type=self.media_stream_type)
            if self.video_extension
            else None
        )
        sender = RtpSender(
            video_packetizer(self.video_codec),
            payload_type=self.video_codec.payload_type,
            extension=extension,
            ssrc=getattr(self, "video_ssrc", 0),
        )
        self._apply_resolution(sender)
        return sender

    def set_rid(self, rid: str) -> None:
        self.rid = rid
        if self.video_sender.extension:
            self.video_sender.extension.rid = rid

    @property
    def video_resolution(self) -> "tuple[int, int] | None":
        return self._video_resolution

    @video_resolution.setter
    def video_resolution(self, value: "tuple[int, int] | None") -> None:
        self.set_video_resolution(value)

    def set_video_resolution(self, value: "tuple[int, int] | None") -> None:
        self._video_resolution = value
        sender: RtpSender | None = getattr(self, "video_sender", None)
        if sender is not None:
            self._apply_resolution(sender)

    def _apply_resolution(self, sender: RtpSender) -> None:
        if isinstance(sender.packetizer, VP9Packetizer):
            sender.packetizer.resolution = self._video_resolution

    def set_video_codec(self, negotiated: "str | None"):
        """Adopt the codec the server picked, if we can encode and send it."""
        if negotiated:
            try:
                self.video_codec = resolve_codec(negotiated)
            except ValueError:
                self.logger.warning(
                    "server negotiated {}, keeping {}",
                    negotiated,
                    self.video_codec.name,
                )
        self.video_sender = self._build_video_sender()
        self.logger.info(
            "video codec: {} (rtp pt {}, ssrc {}, rtx {})",
            self.video_codec.name,
            self.video_codec.payload_type,
            self.video_ssrc,
            self.rtx_ssrc,
        )

    def set_ssrc(
        self,
        ssrc: int,
        video_ssrc: "int | None" = None,
        rtx_ssrc: "int | None" = None,
    ):
        """READY hands out the audio ssrc."""
        self.ssrc = ssrc
        self.video_ssrc = 0 if video_ssrc is None else video_ssrc
        self.rtx_ssrc = 0 if rtx_ssrc is None else rtx_ssrc
        self.audio_sender.ssrc = self.ssrc
        self.video_sender.ssrc = self.video_ssrc

    def encrypt_data(self, header: bytes, payload: bytes) -> bytes:
        assert self.secret_key is not None, "no session key yet"
        self._cache_for_rtx(header, payload)
        with self._nonce_lock:
            self.nonce = (self.nonce + 1) & 0xFFFFFFFF
            counter = self.nonce
        return encrypt_rtp(
            header, payload, self.secret_key, counter, self.transport_mode
        )

    def _cache_for_rtx(self, header: bytes, payload: bytes) -> None:
        """Keep enough of each video packet to rebuild it if it is lost."""
        if not self.rtx_enabled or len(header) < 12:
            return
        if header[1] & 0x7F != self.video_codec.payload_type:
            return
        extension_bytes = 0
        if header[0] & 0x10 and len(payload) >= 4:
            declared = 4 + 4 * int.from_bytes(payload[2:4], "big")
            extension_bytes = min(declared, len(payload))
        self.rtx_cache.record(
            int.from_bytes(header[2:4], "big"),
            CachedPacket(
                bytes(payload[extension_bytes:]),
                bytes(header[4:8]),
                bool(header[1] & 0x80),
            ),
        )

    def send_rtx(self, sequence: int) -> bool:
        """Resend one video packet under the RTX payload type (RFC 4588)."""
        key = self.secret_key
        if not self.rtx_enabled or not self.rtx_ssrc or key is None:
            return False
        entry = self.rtx_cache.get(sequence)
        if entry is None:
            return False

        header = (
            bytes(
                (
                    0x80 | (0x10 if self.video_extension else 0x00),
                    self.video_codec.rtx_payload_type
                    | (0x80 if entry.marker else 0x00),
                )
            )
            + self.rtx_cache.next_sequence().to_bytes(2, "big")
            + entry.timestamp
            + self.rtx_ssrc.to_bytes(4, "big")
        )
        extension = self.video_sender.extension
        body = (
            (extension.next() if extension else b"")
            + sequence.to_bytes(2, "big")
            + entry.payload
        )

        with self._nonce_lock:
            self.nonce = (self.nonce + 1) & 0xFFFFFFFF
            counter = self.nonce
        packet = encrypt_rtp(header, body, key, counter, self.transport_mode)
        self.send_packet(packet, "video")
        self.rtx_cache.sent += 1
        return True

    def send_packet(self, packet: bytes, media: Media | None = None) -> None:
        _ = (packet, media)
        raise NotImplementedError

    def bind_clock(self, now: Callable[[], float]) -> None:
        """Run both streams' RTP clocks off `now`, one media clock for both."""
        self.audio_sender.bind_clock(now)
        self.video_sender.bind_clock(now)

    def begin_run(self, media: Media, run_start: float) -> None:
        """A run of `media`'s source begins at `run_start` on the bound clock."""
        sender = self.audio_sender if media == "audio" else self.video_sender
        sender.begin_run(run_start)

    def order_next_frames(self) -> None:
        """Frames from here are the first under a new DAVE key: a transport
        that reorders media must deliver them in the order they were sent."""

    def _note_epoch(self) -> None:
        epoch = self._dave_epoch()
        if epoch != self._sending_epoch:
            self._sending_epoch = epoch
            self.order_next_frames()

    def send_audio_frame(self, frame: FrameData, pts: float | None = None) -> None:
        """One Opus packet, `pts` seconds into the run."""
        self._note_epoch()
        self.audio_sender.send(self, frame, pts)

    def send_video_frame(self, frame: Frame, pts: float | None = None) -> None:
        """Packetize and send one encoded video frame."""
        self._note_epoch()
        if self.video_sender.is_keyframe(frame):
            self.keyframe = frame
            self.keyframe_epoch = self._dave_epoch()
        self.video_sender.send(self, frame, pts)

    def attach_dave(self, handle: _DaveHandle) -> None:
        self.dave = handle

    def _dave_epoch(self) -> "object | None":
        """The DAVE epoch media is encrypted under, None if there is none."""
        session = self.dave.session_or_none if self.dave is not None else None
        return None if session is None else getattr(session, "epoch", None)

    def resend_keyframe(self) -> bool:
        """Replay the cached key frame, on request from a viewer."""
        frame = self.keyframe
        if frame is None:
            return False
        if self.keyframe_epoch != self._dave_epoch():
            self.keyframe = None
            return False
        self.video_sender.replay(self, frame)
        return True

    def codecs(self) -> list[CodecAdvertisement]:
        """The codec list advertised in select_protocol."""
        video = (
            [self.requested_codec]
            if self.requested_codec is not None
            else list(VIDEO_CODECS.values())
        )
        return [
            {
                "name": OpusPacketizer.codec,
                "type": "audio",
                "priority": 1000,
                "clockRate": 48000,
                "payload_type": OPUS_PAYLOAD_TYPE,
            },
            *[
                {
                    "name": codec.name,
                    "type": "video",
                    "priority": codec.priority,
                    "clockRate": 90000,
                    "payload_type": codec.payload_type,
                    "rtx_payload_type": codec.rtx_payload_type,
                    "encode": True,
                    "decode": True,
                }
                for codec in video
            ],
        ]

    def note_rtcp_feedback(
        self, kind: str, ssrc: int, requested: int = 0, answered: int = 0
    ):
        """Attribute a viewer's RTCP feedback to us or to another member."""
        if kind in ("NACK", "PLI", "FIR"):
            ours = ssrc in (self.ssrc, self.video_ssrc)
            if kind == "NACK" and requested:
                label = (
                    f"nack ours {answered}/{requested}"
                    if ours
                    else f"nack other-member ssrc={ssrc}"
                )
            else:
                label = f"{'ours' if ours else 'other'} {kind.lower()} ssrc={ssrc}"
        else:
            label = f"{kind} ssrc={ssrc}"
        self.feedback.note(label)
        self._count_feedback(kind, ssrc, requested, answered)

    def _count_feedback(
        self, kind: str, ssrc: int, requested: int, answered: int
    ) -> None:
        totals = self._feedback_totals
        ours = ssrc in (self.ssrc, self.video_ssrc)
        if kind == "NACK" and ours:
            self._feedback_totals = replace(
                totals,
                nack_messages=totals.nack_messages + 1,
                nack_requested=totals.nack_requested + requested,
                nack_answered=totals.nack_answered + answered,
            )
        elif kind == "PLI" and ours:
            self._feedback_totals = replace(totals, pli=totals.pli + 1)
        elif kind == "FIR" and ours:
            self._feedback_totals = replace(totals, fir=totals.fir + 1)
        else:
            self._feedback_totals = replace(totals, other=totals.other + 1)

    def snapshot(self) -> ConnectionSnapshot:
        """The connection's counters, for a statistics display."""

        def totals(media: str) -> MediaTotals:
            counters = self.stats.for_media(media)
            return MediaTotals(counters.frames, counters.packets, counters.bytes)

        return ConnectionSnapshot(
            heartbeat=self.heartbeat.reading(),
            video=totals("video"),
            audio=totals("audio"),
            feedback=self._feedback_totals,
            rtx_resent=self._rtx_resent + self.rtx_cache.sent,
            rtx_cached=len(self.rtx_cache),
            seconds_open=self._clock() - self._opened_at,
        )

    def note_encoded_frame(self, media: Media) -> None:
        """Called once per encoded frame handed to a packetizer."""
        self.stats.note_frame(media)

    def note_rtp_packet(
        self, media: Media, size: int, ssrc: int = 0, seq: int = 0
    ) -> None:
        """Called by the senders for every RTP packet they emit."""
        _ = (ssrc, seq)
        self.stats.note_packet(media, size)
        self.maybe_report()

    def maybe_report(self) -> None:
        """Log the periodic send summary and the feedback seen since."""
        if not self.report_window.due(REPORT_INTERVAL):
            return
        window = self.report_window.since()

        feedback = self.feedback.drain()
        if feedback:
            self.logger.info(
                "rtcp feedback: {}",
                "; ".join(f"{k} x{v}" for k, v in sorted(feedback.items())),
            )
        if self.rtx_cache.sent:
            self.logger.info(
                "rtx: {} video packets retransmitted (cache holds {})",
                self.rtx_cache.sent,
                len(self.rtx_cache),
            )
            self._rtx_resent += self.rtx_cache.sent
            self.rtx_cache.sent = 0

        for name in ("video", "audio"):
            packets, total, frames = self.stats.since_last_report(name)
            if not packets:
                continue
            self.logger.info(
                "sent {:5} {:5d} pkts ({:3d}/s), {:5d} frames ({:2d}/s), "
                + "{:>9} bytes ({:.0f} kbps)",
                name,
                packets,
                packets // int(window),
                frames,
                frames // int(window),
                f"{total:,}",
                total * 8 / window / 1000,
            )
        self.report_window.restart()
        self.stats.take_snapshot()
