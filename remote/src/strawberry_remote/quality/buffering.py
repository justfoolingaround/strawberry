"""What "buffering" says: how much is ready, how much is wanted, how long.

Made for someone watching a log more than a film: the numbers, in the same
words wherever they are shown (the remote, the picture sent to viewers).
"""

from typing import Annotated

from strawberry_remote.common.models import Frozen
from strawberry_remote.quality.constants import (
    AUDIO_BYTES_PER_SECOND,
    RESUME_SECONDS,
    STARVED_AHEAD_SECONDS,
    UNITS,
)


def size_text(count: float) -> str:
    """`2.4MiB`; whole numbers without a decimal (`10MiB`)."""
    value = float(max(0.0, count))
    unit = 0
    while value >= 1024 and unit < len(UNITS) - 1:
        value /= 1024
        unit += 1
    if unit == 0 or round(value, 1) == round(value):
        return f"{round(value)}{UNITS[unit]}"
    return f"{value:.1f}{UNITS[unit]}"


class Buffering(Frozen):
    have: Annotated[int, "bytes ready, and bytes wanted before it carries on"]
    need: int
    eta: Annotated[
        float | None,
        "seconds until `have` reaches `need` at the present rate",
    ]

    @property
    def text(self) -> str:
        """`2.4MiB/10MiB (for approx. 2 seconds)`"""
        base = f"{size_text(self.have)}/{size_text(self.need)}"
        if self.eta is None:
            return f"{base} (stalled)"
        seconds = max(1, round(self.eta))
        unit = "second" if seconds == 1 else "seconds"
        return f"{base} (for approx. {seconds} {unit})"

    @property
    def fraction(self) -> float:
        return 0.0 if self.need <= 0 else min(1.0, self.have / self.need)


def reading(have: int, rate: float, bitrate: int) -> Buffering:
    """How buffering stands, given what is ready, how fast it is arriving, and
    the stream's video bitrate (bits per second)."""
    need = round(RESUME_SECONDS * (bitrate / 8 + AUDIO_BYTES_PER_SECOND))
    missing = max(0, need - have)
    if missing == 0:
        eta: float | None = 0.0
    elif rate > 1.0:
        eta = missing / rate
    else:
        eta = None
    return Buffering(have=have, need=need, eta=eta)


def starved(buffered_until: float | None, position: float) -> bool:
    """Nothing, or next to nothing, is ready beyond where playback has got to."""
    if buffered_until is None:
        return False
    return buffered_until - position < STARVED_AHEAD_SECONDS
