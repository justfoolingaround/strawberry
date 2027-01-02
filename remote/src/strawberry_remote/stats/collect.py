"""Assemble one statistics reading from the player's parts."""

import asyncio
import time
from collections.abc import Callable
from typing import Literal

from strawberry_cord import Plan, Playback, StreamStats

from strawberry_remote.stats.constants import BITS_PER_BYTE, KILOBIT
from strawberry_remote.stats.models import (
    BufferOut,
    DropsOut,
    FeedbackOut,
    LatencyOut,
    MediaOut,
    StatsOut,
    StreamOut,
)
from strawberry_remote.stats.process import LoopLag, ProcessMeter
from strawberry_remote.stats.sampler import RateMeter, Totals

type MediaKind = Literal["stream", "voice"]


def _latency(
    gateway_ms: float | None, media_ms: float | None, kind: MediaKind | None
) -> LatencyOut:
    return LatencyOut(
        gateway_ms=gateway_ms,
        media_ms=media_ms,
        media_kind=None if media_ms is None else kind,
    )


def _feedback(counted: StreamStats) -> FeedbackOut:
    return FeedbackOut(
        nack_messages=counted.nacks, pli=counted.plis, rtx_resent=counted.rtx
    )


def _buffer(playback: Playback) -> BufferOut:
    until = playback.buffered_until
    counted = playback.buffer_bytes
    return BufferOut(
        seconds_ahead=(
            round(max(0.0, until - playback.position), 1) if until is not None else None
        ),
        bytes_ahead=counted[0] if counted is not None else None,
        fill_kbps=(
            round(counted[1] * BITS_PER_BYTE / KILOBIT, 1)
            if counted is not None
            else None
        ),
    )


class StatsCollector:
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._wall: Callable[[], float] = wall
        self._started: float = clock()
        self._clock: Callable[[], float] = clock
        self._lag: LoopLag = LoopLag()
        self._process: ProcessMeter = ProcessMeter(self._lag, clock)
        self._audio: RateMeter = RateMeter(clock)

    def start(self) -> None:
        self._lag.start(asyncio.get_running_loop())

    def stop(self) -> None:
        self._lag.stop()

    def collect(
        self,
        *,
        connected: bool,
        gateway_ms: float | None,
        playback: Playback | None,
        plan: Plan | None,
        kind: MediaKind | None,
        stalls: int,
    ) -> StatsOut:
        self.start()
        base = StatsOut(
            at=self._wall(),
            uptime_seconds=round(self._clock() - self._started, 1),
            connected=connected,
            streaming=playback is not None,
            latency=_latency(gateway_ms, None, kind),
            process=self._process.read(),
        )
        if playback is None:
            return base
        counted = playback.stats() or StreamStats(session_id="")
        stream = (
            StreamOut(
                width=plan.width,
                height=plan.height,
                fps=plan.fps,
                bitrate_kbps=plan.bitrate // int(KILOBIT),
                codec=playback.codec,
            )
            if plan is not None
            else None
        )
        ping = playback.state.ping
        sound = Totals(counted.audio_sent, counted.audio_sent, 0)
        return base.model_copy(
            update={
                "stream": stream,
                "latency": _latency(gateway_ms, None if ping < 0 else ping, kind),
                "video": MediaOut(
                    frames=counted.frames_sent,
                    fps=round(counted.fps, 1),
                    kbps=round(counted.bitrate / KILOBIT, 1),
                ),
                "audio": self._audio.read(sound),
                "feedback": _feedback(counted),
                "drops": DropsOut(
                    source_video=counted.frames_dropped,
                    slips=counted.slips,
                    stalls=stalls,
                ),
                "buffer": _buffer(playback),
            }
        )
