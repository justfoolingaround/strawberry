"""Synthetic media for end-to-end tests: a clip with real video + audio.

Generated with PyAV and numpy so the suite needs no ffmpeg binary and no
checked-in binary blobs. The video moves (a bar sweeps across a gradient) so an
encoder produces real inter frames, and the audio is a tone so Opus has
something to code. Each frame is a slice of a precomputed gradient, so a long or
large clip costs only the encode.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import numpy as np

SAMPLE_RATE = 48_000
TONE_HZ = 440


def make_clip(
    path: Path,
    *,
    seconds: float = 3.0,
    width: int = 320,
    height: int = 240,
    fps: int = 30,
    audio: bool = True,
    codec: str = "libx264",
    audio_codec: str = "aac",
    options: dict[str, str] | None = None,
    sample_rate: int = SAMPLE_RATE,
    noise: int = 0,
) -> Path:
    """`options` add to or replace the encoder's (ultrafast, a key frame a second);
    `noise` is the grain's depth, which makes the picture costly to encode."""
    container = av.open(str(path), "w")
    video = container.add_stream(codec, rate=fps)
    video.width, video.height = width, height
    video.pix_fmt = "yuv420p"
    video.options = {"preset": "ultrafast", "g": str(fps), **(options or {})}
    sound = None
    if audio:
        sound = container.add_stream(audio_codec, rate=sample_rate)
        sound.layout = "stereo"

    gradient = 40 + (np.arange(height, dtype=np.uint16) * 120 // height)
    base = np.repeat(gradient[:, None], width, axis=1).astype(np.uint8)
    bar = max(2, width // 26)
    chroma = bytes([128]) * (width * height // 4)
    grain = np.random.default_rng(1)
    for index in range(int(seconds * fps)):
        luma = base.copy()
        centre = (index * 7) % width
        luma[:, max(0, centre - bar) : centre + bar] += 90
        if noise:
            luma += grain.integers(0, noise, luma.shape, dtype=np.uint8)
        frame = av.VideoFrame(width, height, "yuv420p")
        frame.planes[0].update(luma.tobytes())
        frame.planes[1].update(chroma)
        frame.planes[2].update(bytes([110 + index % 40]) * (width * height // 4))
        frame.pts = index
        frame.time_base = Fraction(1, fps)
        container.mux(video.encode(frame))
    container.mux(video.encode())

    if sound is not None:
        total = int(seconds * sample_rate)
        step = 1024
        for position in range(0, total, step):
            count = min(step, total - position)
            wave = 9000 * np.sin(
                2 * np.pi * TONE_HZ * (position + np.arange(count)) / sample_rate
            )
            pcm = np.repeat(wave.astype("<i2")[:, None], 2, axis=1)
            frame = av.AudioFrame(format="s16", layout="stereo", samples=count)
            frame.planes[0].update(pcm.tobytes())
            frame.sample_rate = sample_rate
            frame.pts = position
            container.mux(sound.encode(frame))
        container.mux(sound.encode())
    container.close()
    return path


def remux_to_mkv(clip: Path, path: Path) -> Path:
    """The same packets in a Matroska file, which says its length only in the
    header: its streams carry no duration of their own."""
    with (
        av.open(str(clip)) as source,
        av.open(str(path), "w", format="matroska") as out,
    ):
        wanted = [s for s in source.streams if s.type in ("video", "audio")]
        mapped = {s.index: out.add_stream_from_template(s) for s in wanted}
        for packet in source.demux(*wanted):
            if packet.dts is not None:
                packet.stream = mapped[packet.stream.index]
                out.mux(packet)
    return path


def remux_to_ts(clip: Path, path: Path) -> Path:
    """The same packets as an MPEG-TS broadcast: picture and sound interleaved
    by time, as a live stream carries them (a TS is read in the order written)."""
    with (
        av.open(str(clip)) as source,
        av.open(str(path), "w", format="mpegts") as out,
    ):
        wanted = [s for s in source.streams if s.type in ("video", "audio")]
        mapped = {s.index: out.add_stream_from_template(s) for s in wanted}
        for packet in source.demux(*wanted):
            if packet.dts is not None:
                packet.stream = mapped[packet.stream.index]
                out.mux(packet)
    return path


def fragment(clip: Path, path: Path) -> tuple[bytes, list[bytes]]:
    """The clip as fragmented MP4, one fragment per keyframe: its init section
    (`ftyp` and `moov`) and the fragments (each `moof` with its `mdat`)."""
    with (
        av.open(str(clip)) as source,
        av.open(
            str(path),
            "w",
            format="mp4",
            options={"movflags": "frag_keyframe+empty_moov+default_base_moof"},
        ) as out,
    ):
        wanted = [s for s in source.streams if s.type in ("video", "audio")]
        mapped = {s.index: out.add_stream_from_template(s) for s in wanted}
        for packet in source.demux(*wanted):
            if packet.dts is not None:
                packet.stream = mapped[packet.stream.index]
                out.mux(packet)
    data = path.read_bytes()
    init = b""
    fragments: list[bytes] = []
    at = 0
    while at < len(data):
        size = int.from_bytes(data[at : at + 4], "big")
        kind, box = data[at + 4 : at + 8], data[at : at + size]
        if kind in (b"ftyp", b"moov"):
            init += box
        elif kind == b"moof":
            fragments.append(box)
        elif kind == b"mdat" and fragments:
            fragments[-1] += box
        at += size
    return init, fragments


SYNC_BEEP_SECONDS = 0.04
"""How long each beep of a sync clip lasts."""

SYNC_MARKS = (1.0, 2.3, 3.9)
"""When a sync clip flashes and beeps: spaced unevenly, so sound shifted by any
amount cannot line up with the picture again."""


def make_sync_clip(
    path: Path,
    *,
    seconds: float = 5.0,
    fps: int = 30,
    video: bool = True,
    audio: bool = True,
    audio_from: float = 0.0,
    audio_codec: str = "aac",
) -> Path:
    """A lip-sync test: at each of `SYNC_MARKS` the picture flashes white for one
    frame and a beep starts, together on the file's clock.

    The audio may begin `audio_from` seconds into that clock (a file whose
    streams start at different times); its beeps stay on the shared marks."""
    width, height = 160, 120
    container = av.open(str(path), "w")
    picture = container.add_stream("libx264", rate=fps) if video else None
    if picture is not None:
        picture.width, picture.height = width, height
        picture.pix_fmt = "yuv420p"
        picture.options = {"preset": "ultrafast", "g": str(fps), "bf": "0"}
    sound = container.add_stream(audio_codec, rate=SAMPLE_RATE) if audio else None
    if sound is not None:
        sound.layout = "stereo"
    chroma = bytes([128]) * (width * height // 4)
    if picture is not None:
        for index in range(int(seconds * fps)):
            lit = any(index == round(mark * fps) for mark in SYNC_MARKS)
            frame = av.VideoFrame(width, height, "yuv420p")
            frame.planes[0].update(bytes([235 if lit else 16]) * (width * height))
            frame.planes[1].update(chroma)
            frame.planes[2].update(chroma)
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            container.mux(picture.encode(frame))
        container.mux(picture.encode())
    if sound is not None:
        first = int(audio_from * SAMPLE_RATE)
        total = int(seconds * SAMPLE_RATE)
        step = 1024
        for position in range(first, total, step):
            count = min(step, total - position)
            clock = (position + np.arange(count)) / SAMPLE_RATE
            beeping = np.zeros(count, dtype=bool)
            for mark in SYNC_MARKS:
                beeping |= (clock >= mark) & (clock < mark + SYNC_BEEP_SECONDS)
            wave = 12000 * np.sin(2 * np.pi * 1000 * clock) * beeping
            pcm = np.repeat(wave.astype("<i2")[:, None], 2, axis=1)
            frame = av.AudioFrame(format="s16", layout="stereo", samples=count)
            frame.planes[0].update(pcm.tobytes())
            frame.sample_rate = SAMPLE_RATE
            frame.pts = position
            frame.time_base = Fraction(1, SAMPLE_RATE)
            container.mux(sound.encode(frame))
        container.mux(sound.encode())
    container.close()
    return path
