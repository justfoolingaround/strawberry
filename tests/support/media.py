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
) -> Path:
    container = av.open(str(path), "w")
    video = container.add_stream(codec, rate=fps)
    video.width, video.height = width, height
    video.pix_fmt = "yuv420p"
    video.options = {"preset": "ultrafast", "g": str(fps)}
    sound = None
    if audio:
        sound = container.add_stream(audio_codec, rate=SAMPLE_RATE)
        sound.layout = "stereo"

    gradient = 40 + (np.arange(height, dtype=np.uint16) * 120 // height)
    base = np.repeat(gradient[:, None], width, axis=1).astype(np.uint8)
    bar = max(2, width // 26)
    chroma = bytes([128]) * (width * height // 4)
    for index in range(int(seconds * fps)):
        luma = base.copy()
        centre = (index * 7) % width
        luma[:, max(0, centre - bar) : centre + bar] += 90
        frame = av.VideoFrame(width, height, "yuv420p")
        frame.planes[0].update(luma.tobytes())
        frame.planes[1].update(chroma)
        frame.planes[2].update(bytes([110 + index % 40]) * (width * height // 4))
        frame.pts = index
        frame.time_base = Fraction(1, fps)
        container.mux(video.encode(frame))
    container.mux(video.encode())

    if sound is not None:
        total = int(seconds * SAMPLE_RATE)
        step = 1024
        for position in range(0, total, step):
            count = min(step, total - position)
            wave = 9000 * np.sin(
                2 * np.pi * TONE_HZ * (position + np.arange(count)) / SAMPLE_RATE
            )
            pcm = np.repeat(wave.astype("<i2")[:, None], 2, axis=1)
            frame = av.AudioFrame(format="s16", layout="stereo", samples=count)
            frame.planes[0].update(pcm.tobytes())
            frame.sample_rate = SAMPLE_RATE
            frame.pts = position
            container.mux(sound.encode(frame))
        container.mux(sound.encode())
    container.close()
    return path
