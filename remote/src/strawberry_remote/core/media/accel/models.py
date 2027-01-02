"""Which hardware a stream is made with."""

from typing import Literal

from strawberry_remote.common.models import Frozen
from strawberry_remote.core.media.accel.constants import SOFTWARE

type ScaleMode = Literal["bicubic", "bilinear", "fast_bilinear"]


class Acceleration(Frozen):
    """The encoder, the decoder per input family, and the scaler to use."""

    encoder: str = SOFTWARE
    decoders: tuple[tuple[str, str], ...] = ()
    scale: ScaleMode = "bicubic"

    def decoder_for(self, family: str) -> str:
        """The decoder named for input of `family`, else the software one."""
        return next((name for fam, name in self.decoders if fam == family), SOFTWARE)


SOFTWARE_ONLY = Acceleration()
"""Everything on the CPU: what runs when nothing was measured."""
