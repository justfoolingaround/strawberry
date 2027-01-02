"""The device survey: what this machine's encoders and decoders keep up with.

`straw-player diag survey` measures, in a process of its own; its answer is the file
a player follows (`PlayerProcess(survey=...)`)."""

import asyncio
import contextlib
import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from strawberry_cord.base import Frozen
from strawberry_cord.constants import (
    SOFTWARE,
    SURVEY_LINE_BYTES,
    SURVEY_STOP_SECONDS,
    TOKEN_ENVS,
)
from strawberry_cord.logs import get_logger
from strawberry_cord.process import PlayerUnavailable

logger = get_logger("cord.survey")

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
    scale: str = "bicubic"
    clip: str = ""
    bitrate: int = 0

    @property
    def label(self) -> str:
        size = f"{self.width}x{self.height}@{self.fps}"
        match self.kind:
            case "encode":
                return f"encode {self.encoder} {size}"
            case "decode":
                return f"decode {self.decoder} {size}"
            case "pipeline":
                return f"pipeline {self.decoder} -> {self.encoder} {size}"
            case "fixture":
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
    scale: str = "bicubic"
    qualified: tuple[Qualified, ...] = ()
    prefer_codecs: tuple[str, ...] = ()
    rationale: tuple[str, ...] = ()
    transitions: tuple[Qualified, ...] = ()
    """Points made from the largest clip, when the device cannot send that clip
    as it is: what a big source can be turned into."""

    def decoder_for(self, family: str) -> str:
        """The decoder advised for a codec family (`h264`): "software" if none is."""
        return dict(self.decoders).get(family, SOFTWARE)

    def best(self, fps: int) -> PlanPoint | None:
        """The largest point made at `fps` (a point makes any lower rate too); else
        the fastest below it. None when nothing qualified."""
        able = [q.point for q in self.qualified if q.point.fps >= fps]
        if able:
            return max(able, key=lambda p: (p.width * p.height, -p.fps))
        below = [q.point for q in self.qualified]
        return max(below, key=lambda p: (p.fps, p.width * p.height), default=None)


class Survey(Frozen):
    """Every probe run on one device, the device, and what it adds up to. Keys this
    version does not know are kept: a player reads them from the saved file."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="allow")

    version: int
    machine: str
    cpus: int
    pyav: str
    """The measuring software and its version (an old name: PyAV measured first)."""
    libavcodec: str
    results: tuple[ProbeResult, ...]
    recommendation: Recommendation
    made_at: float = 0.0


class Bitrate(Frozen):
    """What a stream of this size and rate is encoded at."""

    width: int
    height: int
    fps: int
    bitrate: int


class SurveyFailed(RuntimeError):
    """The survey ended without an answer."""


class _Started(BaseModel):
    type: Literal["started"]


class _Progress(BaseModel):
    type: Literal["progress"]
    result: ProbeResult


class _Done(BaseModel):
    type: Literal["survey"]
    survey: Survey


type _Line = Annotated[_Started | _Progress | _Done, Field(discriminator="type")]

_LINE: TypeAdapter[_Line] = TypeAdapter(_Line)


async def survey(
    binary: Path,
    progress: Callable[[ProbeResult], None] = lambda _result: None,
    *,
    bitrates: Sequence[Bitrate] = (),
) -> Survey:
    """Measure this machine (minutes on a small one), telling `progress` of each probe.
    Cancelled, it returns once the probe in hand is over."""
    command = [str(binary), "diag", "survey", "--until-stdin-closes"]
    if bitrates:
        command += ["--bitrates", json.dumps([b.model_dump() for b in bitrates])]
    environment = {k: v for k, v in os.environ.items() if k not in TOKEN_ENVS}
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            env=environment,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=SURVEY_LINE_BYTES,
            start_new_session=True,  # a terminal's Ctrl-C is ours to act on
        )
    except OSError as exc:
        raise PlayerUnavailable(f"could not start {binary.name}: {exc}") from exc
    made: Survey | None = None
    try:
        assert process.stdout is not None
        async for line in process.stdout:
            match _LINE.validate_json(line):
                case _Progress(result=result):
                    progress(result)
                case _Done(survey=found):
                    made = found
                case _Started():
                    pass
    finally:
        await _end(process)
    if made is None:
        raise SurveyFailed(f"the survey ended with code {process.returncode}")
    return made


async def _end(process: asyncio.subprocess.Process) -> None:
    """Close its input, which stops it after the probe in hand, and wait for that."""
    if process.stdin is not None:
        process.stdin.close()
    try:
        _ = await asyncio.wait_for(process.wait(), SURVEY_STOP_SECONDS)
    except TimeoutError:
        logger.warning("the device survey did not stop; killing it")
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        _ = await process.wait()
