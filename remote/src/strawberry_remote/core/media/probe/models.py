"""What a probe is asked to do, and what it found."""

from typing import Literal

from strawberry_remote.common.models import Frozen
from strawberry_remote.core.media.accel import SOFTWARE, Acceleration, ScaleMode

type ProbeKind = Literal["fixture", "encode", "decode", "pipeline"]
type ProbeStatus = Literal["ok", "unavailable", "failed", "timeout", "invalid"]


class ProbeJob(Frozen):
    """One isolated measurement."""

    kind: ProbeKind
    width: int
    height: int
    fps: int
    encoder: str = SOFTWARE
    decoder: str = SOFTWARE
    scale: ScaleMode = "bicubic"
    clip: str = ""
    bitrate: int = 0

    @property
    def label(self) -> str:
        size = f"{self.width}x{self.height}@{self.fps}"
        if self.kind == "encode":
            return f"encode {self.encoder} {size}"
        if self.kind == "decode":
            return f"decode {self.decoder} {size}"
        if self.kind == "pipeline":
            return f"pipeline {self.decoder} -> {self.encoder} {size}"
        return f"clip {size}"


class ProbeResult(Frozen):
    """A measurement, or why there is none: safe to show and to share."""

    job: ProbeJob
    status: ProbeStatus
    reason: str = ""
    explanation: str = ""
    remedy: str = ""
    fps: float = 0.0
    cores: float = 0.0
    realtime: float = 0.0
    frames: int = 0
    keyframes: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class Reason(Frozen):
    """A short code, what it means here, and what would fix it."""

    code: str
    explanation: str
    remedy: str = ""


class PlanPoint(Frozen):
    """A picture size and rate a device can keep up with."""

    width: int
    height: int
    fps: int

    @property
    def label(self) -> str:
        return f"{self.height}p{self.fps}"


class Qualified(Frozen):
    """A plan point, with the decoder and encoder that make it, and how fast."""

    point: PlanPoint
    encoder: str
    decoder: str
    realtime: float
    cores: float
    source: PlanPoint | None = None
    """What was decoded, when it was not `point` itself (scaled or rate-cut)."""


class Recommendation(Frozen):
    """What this device should use, from what it was measured to do."""

    encoder: str = SOFTWARE
    decoders: tuple[tuple[str, str], ...] = ()
    scale: ScaleMode = "bicubic"
    qualified: tuple[Qualified, ...] = ()
    prefer_codecs: tuple[str, ...] = ()
    rationale: tuple[str, ...] = ()
    transitions: tuple[Qualified, ...] = ()
    """Points made from the largest clip, when the device cannot send that clip
    as it is: what a big source can be turned into."""

    def acceleration(self) -> Acceleration:
        return Acceleration(
            encoder=self.encoder, decoders=self.decoders, scale=self.scale
        )

    def best(self, fps: int) -> PlanPoint | None:
        """The largest point made at `fps` (a point makes any lower rate too); else
        the fastest below it. None when nothing qualified."""
        able = [q.point for q in self.qualified if q.point.fps >= fps]
        if able:
            return max(able, key=lambda p: (p.width * p.height, -p.fps))
        below = [q.point for q in self.qualified]
        return max(below, key=lambda p: (p.fps, p.width * p.height), default=None)


class Survey(Frozen):
    """Every probe run on one device, the device, and what it adds up to."""

    version: int
    machine: str
    cpus: int
    pyav: str
    libavcodec: str
    results: tuple[ProbeResult, ...]
    recommendation: Recommendation
    made_at: float = 0.0
