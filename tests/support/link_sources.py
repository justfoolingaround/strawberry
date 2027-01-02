"""What Straw Link's tests play: media by address, and pictures that can change."""

import io
from dataclasses import dataclass, field

from PIL import Image
from strawberry_link.models import PlanPatch
from strawberry_link.tracks import Media

PLAN = PlanPatch(width=320, height=180, fps=30, bitrate=1_000_000)


def looked(
    url: str,
    audio_url: str | None = None,
    *,
    duration: float | None = 60.0,
    title: str | None = "An item",
    sound: bool = True,
    start: float = 0.0,
) -> Media:
    """Media as a lookup gives it: an address (and its sound apart), `duration`
    seconds long; no duration means live."""
    return Media(
        url=url,
        audio_url=audio_url,
        duration=duration,
        live=duration is None,
        title=title,
        sound=sound,
        start=start,
    )


@dataclass
class Painted:
    """A picture of one flat `colour`, at `PLAN`'s size; change `colour` to change it."""

    colour: tuple[int, int, int] = (0, 0, 0)
    title: str | None = None
    drawn: list[bytes] = field(default_factory=list)

    def render(self) -> bytes:
        out = io.BytesIO()
        Image.new("RGB", (PLAN.width, PLAN.height), self.colour).save(out, "PNG")
        self.drawn.append(out.getvalue())
        return out.getvalue()
