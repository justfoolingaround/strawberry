"""Sources for Straw Link's tests: looked up to addresses, with nothing opened."""

from typing import override

from strawberry_remote.core.media.source import (
    Opened,
    ProbedAudio,
    ProbedVideo,
    Source,
    VideoPlan,
)
from strawberry_remote.core.media.source.probe import Probe
from strawberry_remote.core.media.source.slate import SlateSource, blank

VIDEO = ProbedVideo(
    codec="h264",
    width=640,
    height=360,
    fps=30.0,
    frame_rate="30/1",
    duration=None,
    bit_rate=None,
)
AUDIO = ProbedAudio(
    codec="aac", sample_rate=48000, channels=2, duration=None, bit_rate=None
)
PLAN = VideoPlan(
    width=320, height=180, fps=30, bitrate=1_000_000, bitrate_max=1_500_000
)


class Looked(Source):
    """A source whose lookup found `video` (and `audio`), of `duration` seconds."""

    def __init__(
        self,
        video: str,
        audio: str | None = None,
        *,
        duration: float | None = 60.0,
        title: str | None = "An item",
        sound: bool = True,
    ) -> None:
        self._found = Opened(
            probe=Probe(
                video=(VIDEO,),
                audio=(AUDIO,) if sound else (),
                container_duration=duration,
            ),
            video=video,
            audio=audio,
            title=title,
        )
        super().__init__()

    @override
    def acquire(self) -> Opened:
        return self._found


def slate(
    colour: tuple[int, int, int] = (0, 0, 0), title: str | None = None
) -> tuple[SlateSource, list]:
    """A slate that draws a flat `colour`; change `paint[0]` to change its picture."""
    paint = [colour]
    return SlateSource(lambda _t, w, h: blank(w, h, paint[0]), PLAN, title=title), paint
