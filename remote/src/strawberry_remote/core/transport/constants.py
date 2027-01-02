"""Constants of strawberry_remote.core.transport."""

TRANSPORT_MODE = "aead_xchacha20_poly1305_rtpsize"

AES_TRANSPORT_MODE = "aead_aes256_gcm_rtpsize"

SUPPORTED_MODES: list[str] = [AES_TRANSPORT_MODE, TRANSPORT_MODE]

REPORT_INTERVAL = 10.0

INITIAL_LITE_NONCE = 0x8000_0000

RTCP_HEADER_LEN = 8

MEDIA_TYPES = ("audio", "video")

UDP_DISCOVERY_REQUEST = bytearray(74)

ANNOUNCED_MAX_BITRATE = 10_000_000

VOICE_TERMINAL_CLOSE_CODES = frozenset(
    {4003, 4004, 4006, 4009, 4011, 4012, 4014, 4016, 4017, 4020, 4021, 4022}
)

RESUME_ATTEMPTS = 5

RESUME_DELAY = 1.0

UNCONFIRMED_RESUMES = 3
"""Resumes in a row Discord never confirms (RESUMED) before the session is lost."""

WS_SEND_WAIT_SECONDS = 10.0

DAVE_WAIT_SECONDS = 60

RTP_CODECS = {
    111: "opus",
    120: "opus",
    101: "AV1",
    102: "rtx",
    103: "H265",
    104: "rtx",
    105: "H264",
    106: "rtx",
    107: "VP8",
    108: "rtx",
    109: "VP9",
    110: "rtx",
}

DISCOVERY_REQUEST_TYPE = 0x1

DISCOVERY_REQUEST_LENGTH = 0x46

UDP_SEND_BUFFER_BYTES = 4 << 20

MILLISECONDS = 1000.0

HEARTBEAT_SMOOTHING = 0.2
