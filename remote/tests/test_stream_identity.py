"""The packetizer must keep the stream identity the server gave us.

READY (op 2) allocates the stream and its `rid`; SESSION_DESCRIPTION (op 4)
rebuilds the packetizer. The rebuild used to drop the rid silently, so every
packet went out stamped with the hardcoded default instead of the allocated
one - and the RID extension is exactly what tells the far end which stream a
packet belongs to.
"""

import pytest

from strawberry_remote.core.transport.base_connection import BaseConnection


def test_rid_and_ssrc_survive_the_session_description_rebuild():
    conn = BaseConnection(video_codec="H265")
    conn.set_ssrc(111, video_ssrc=222, rtx_ssrc=333)
    conn.set_rid("kf9x2")
    conn.set_video_codec("H265")

    assert conn.video_sender.extension.rid == "kf9x2", "the allocated rid was lost"
    assert conn.video_sender.ssrc == 222, "the video ssrc was lost too"
    assert b"kf9x2" in conn.video_sender.extension.build(0), "the rid is not sent"


@pytest.mark.parametrize("rid", ["100", "kf9x2"])
def test_extension_size_matches_what_is_sent(rid):
    """The dump offsets the media by this, so it has to be exact."""
    conn = BaseConnection(video_codec="H265")
    conn.set_rid(rid)
    extension = conn.video_sender.extension
    assert extension.size == len(extension.next())
    assert extension.size % 4 == 0, "an RTP extension block is a whole number of words"
