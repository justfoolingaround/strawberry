"""A viewer's key frame request must be answered.

The only thing a viewer that has lost its picture can do is ask for a new
one. If that request is misread (the RTCP media SSRC lives at body[8:12], not
body[4:8] - that is the *sender's*) it is labelled as another member's and
dropped, and the picture stays black until the encoder happens to emit its
next key frame, up to a whole keyint later.
"""

import struct
from types import SimpleNamespace

import pytest

from strawberry_remote.common.bitstream.leb128 import leb128
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.frames import AccessUnit, FrameData
from strawberry_remote.core.transport.base_connection import (
    TRANSPORT_MODE,
    BaseConnection,
    _aead_encrypt,
    rtpsize_nonce,
)
from strawberry_remote.core.transport.stream_connection import (
    StreamConnection,
    UDPProtocol,
)


class Conn(BaseConnection):
    """The real send path, with the socket replaced by a list."""

    def __init__(self, codec_name):
        super().__init__(video_codec=codec_name)
        self.secret_key = bytes(range(32))
        self.video_sender.ssrc = 77
        self.sent = []

    def send_packet(self, packet, media=None):
        self.sent.append((media, packet))

    def note_rtp_packet(self, *args):
        pass

    def _cache_for_rtx(self, *args):
        pass


def au(*nalus: bytes) -> AccessUnit:
    return AccessUnit(nalus)


def obu(kind: int, payload: bytes) -> bytes:
    return bytes([(kind << 3) | 0x02]) + leb128(len(payload)) + payload


H265_PARAMETER_SETS = (
    b"\x40\x01" + bytes(30),
    b"\x42\x01" + bytes(30),
    b"\x44\x01" + bytes(30),
)
H265_KEY = au(b"\x46\x01\x0a", *H265_PARAMETER_SETS, b"\x26\x01" + bytes(200))
H265_DELTA = au(b"\x46\x01\x0a", b"\x02\x01" + bytes(200))
H264_PARAMETER_SETS = (b"\x67\x42\x00\x1e", b"\x68\xce\x3c\x80")
H264_KEY = au(b"\x09\xf0", *H264_PARAMETER_SETS, b"\x65" + bytes(200))
H264_DELTA = au(b"\x09\xf0", b"\x41" + bytes(200))
AV1_KEY = FrameData(obu(2, b"") + obu(1, bytes(20)) + obu(6, bytes(300)))
AV1_DELTA = FrameData(obu(2, b"") + obu(6, bytes(300)))

CODECS = {
    "H265": (H265_KEY, H265_DELTA),
    "H264": (H264_KEY, H264_DELTA),
    "AV1": (AV1_KEY, AV1_DELTA),
}


@pytest.mark.parametrize("codec", CODECS)
def test_a_key_frame_is_told_from_a_delta_frame(codec):
    """H26x needs parameter sets *and* an IRAP/IDR slice; AV1 has no IDR bit,
    so a sequence header OBU is its only signal (the reference cannot do this
    at all: its codec table has no AV1 entry)."""
    key, delta = CODECS[codec]
    sender = Conn(codec).video_sender
    assert sender.is_keyframe(key)
    assert not sender.is_keyframe(delta)


@pytest.mark.parametrize(
    ("codec", "nalus"),
    [
        pytest.param("H265", H265_KEY.nalus[:4], id="h265-parameter-sets-only"),
        pytest.param("H264", H264_PARAMETER_SETS, id="h264-parameter-sets-only"),
    ],
)
def test_parameter_sets_without_a_slice_are_not_a_key_frame(codec, nalus):
    assert not Conn(codec).video_sender.is_keyframe(AccessUnit(nalus))


@pytest.mark.parametrize("codec", CODECS)
def test_a_key_frame_is_cached_as_sent_replayed_and_kept_through_delta_frames(codec):
    key, delta = CODECS[codec]
    conn = Conn(codec)

    conn.send_video_frame(key)
    assert conn.sent, "nothing was sent"
    assert conn.keyframe == key, "the key frame was not cached as sent"

    conn.send_video_frame(delta)
    assert conn.keyframe == key, "a delta frame overwrote the cached key frame"

    replayed = []
    conn.video_sender.send = lambda sink, frame: replayed.append(frame)
    assert conn.resend_keyframe(), "the cached key frame was not replayable"
    assert replayed == [key], "the replayed frame is not the one that was cached"


def test_a_key_frame_from_another_epoch_is_not_replayed():
    """Ciphertext is only good under the key it was made with.

    The cache holds the chunks *as sent*, so a key frame cached before a DAVE
    transition is encrypted under the old epoch, and one cached before the
    group existed is not encrypted at all. Replaying either hands the viewer
    bytes it cannot decrypt, which it drops and answers with another PLI -
    the replay loop the log shows right after a transition.
    """

    def dave(epoch: int | None):
        session = None if epoch is None else SimpleNamespace(epoch=epoch)
        return SimpleNamespace(session_or_none=session)

    conn = Conn("H265")

    conn.dave = dave(None)
    conn.send_video_frame(H265_KEY)
    assert conn.keyframe == H265_KEY
    assert conn.resend_keyframe(), "transport-only replay to transport-only is fine"

    conn.dave = dave(1)
    assert conn.resend_keyframe() is False, "a pre-DAVE key frame reached an E2EE peer"
    assert conn.keyframe is None, "the unusable cache should be dropped"

    conn.send_video_frame(H265_KEY)
    assert conn.keyframe_epoch == 1
    assert conn.resend_keyframe(), "same-epoch replay must still work"

    conn.dave = dave(2)
    assert conn.resend_keyframe() is False, "an epoch 1 key frame replayed in epoch 2"


def test_a_newly_wanted_stream_is_greeted_with_a_key_frame_once_per_viewer():
    """op 15 is the first notice that somebody is watching.

    It arrives before the viewer has anything to decode, so acting on it
    saves the round trip the PLI would take to ask for the same key frame.
    The first payload here is the one from the real log.
    """
    replayed = []
    stub = SimpleNamespace(
        video_ssrc=9058,
        _video_wanted=False,
        logger=get_logger("stream_connection"),
        resend_keyframe=lambda: (replayed.append(1), True)[1],
    )

    def wants(payload):
        StreamConnection.on_media_sink_wants(stub, payload)
        return len(replayed)

    assert wants({"pixelCounts": {"9058": 0}, "any": 100, "9058": 100}) == 1
    assert wants({"any": 100, "9058": 100}) == 1, "replayed for a watching viewer"
    wants({"9058": 0})
    assert wants({"9058": 100}) == 2, "a later viewer was not greeted"
    wants({"9058": 0})
    assert wants({"any": 100}) == 3, "the `any` fallback want was ignored"


def test_a_pli_is_answered_only_when_it_names_our_video_by_its_media_ssrc():
    """End to end: an authenticated PLI naming our video must send a key frame.

    The handler used to read the sender's SSRC (body[4:8]), decide the request
    was another member's and do nothing - `other pli ssrc=2 x7` in the log. The
    sender here is 2, so reading the wrong offset answers neither PLI.
    """

    def replays_for(media_ssrc: int) -> int:
        conn = Conn("AV1")
        conn.video_ssrc = 4597
        conn.transport_mode = TRANSPORT_MODE
        replayed = []
        conn.resend_keyframe = lambda: replayed.append(1) or True
        protocol = SimpleNamespace(conn=conn, _resend_nacked=lambda body: None)

        header = struct.pack(">BBH", 0x81, 206, 2) + struct.pack(">I", 2)
        nonce = rtpsize_nonce(1, TRANSPORT_MODE)
        body = struct.pack(">I", media_ssrc)
        ciphertext = _aead_encrypt(body, header, nonce, conn.secret_key, TRANSPORT_MODE)
        UDPProtocol._note_feedback(
            protocol, header + ciphertext + (1).to_bytes(4, "little")
        )
        return len(replayed)

    assert replays_for(4597) == 1, "a PLI naming our video ssrc gave no key frame"
    assert replays_for(9999) == 0, "another member's PLI produced our key frame"
