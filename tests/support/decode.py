"""Decode what a viewer received, to prove it is watchable."""

from __future__ import annotations

import av

_DECODERS = {
    "H264": ["h264"],
    "H265": ["hevc"],
    "VP8": ["vp8"],
    "VP9": ["vp9"],
    "AV1": ["libdav1d", "av1"],
}


def decode_video(codec: str, frames) -> list[av.VideoFrame]:
    """Feed each received frame to a decoder, in order, and collect pictures."""
    ctx = None
    for name in _DECODERS[codec]:
        try:
            ctx = av.CodecContext.create(name, "r")
            break
        except Exception:
            continue
    assert ctx is not None, f"no decoder for {codec}"
    pictures: list[av.VideoFrame] = []
    for frame in frames:
        try:
            pictures.extend(ctx.decode(av.Packet(frame.data)))
        except av.error.InvalidDataError:
            pass
    try:
        pictures.extend(ctx.decode(None))
    except Exception:
        pass
    return pictures


def decode_opus(frames) -> list[av.AudioFrame]:
    ctx = av.CodecContext.create("opus", "r")
    ctx.sample_rate, ctx.layout = 48000, "stereo"
    out: list[av.AudioFrame] = []
    for frame in frames:
        out.extend(ctx.decode(av.Packet(frame.data)))
    return out
