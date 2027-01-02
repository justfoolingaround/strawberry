"""A tiny video with subtitle streams inside it, for tests of embedded tracks."""

import fractions
import io
from pathlib import Path

import av
import numpy as np
from av.stream import Disposition

SRT = (
    "1\n00:00:00,500 --> 00:00:01,500\nHello there\n\n"
    "2\n00:00:01,600 --> 00:00:01,900\nSecond\n"
)
FRAMES = 20


def make_subtitled(
    path: Path, tracks: list[tuple[str, str, Disposition]], srt: str = SRT
) -> Path:
    """An mkv with one text subtitle stream per (language, title, disposition);
    stream number N says the text of `srt` with "Hello" replaced by "Hello N"."""
    out = av.open(str(path), "w")
    video = out.add_stream("libx264", rate=10)
    video.width, video.height, video.pix_fmt = 64, 48, "yuv420p"
    sources = [
        av.open(io.BytesIO(srt.replace("Hello", f"Hello {n}").encode()), format="srt")
        for n, _ in enumerate(tracks, start=1)
    ]
    streams = []
    for source, (language, title, disposition) in zip(sources, tracks, strict=True):
        stream = out.add_stream_from_template(source.streams.subtitles[0])
        stream.metadata["language"] = language
        if title:
            stream.metadata["title"] = title
        stream.disposition = disposition
        streams.append(stream)
    for number in range(FRAMES):
        frame = av.VideoFrame.from_ndarray(
            np.zeros((48, 64, 3), dtype=np.uint8), format="rgb24"
        )
        frame.pts, frame.time_base = number, fractions.Fraction(1, 10)
        for packet in video.encode(frame):
            out.mux(packet)
    for packet in video.encode():
        out.mux(packet)
    for source, stream in zip(sources, streams, strict=True):
        for packet in source.demux(source.streams.subtitles[0]):
            if packet.size:
                packet.stream = stream
                out.mux(packet)
        source.close()
    out.close()
    return path
