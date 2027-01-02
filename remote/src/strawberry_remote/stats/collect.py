"""Assemble one statistics reading from the player's parts."""

import asyncio
import time
from collections.abc import Callable
from typing import Literal

from strawberry_remote.core.media.source import VideoPlan
from strawberry_remote.core.transport.state import ConnectionSnapshot
from strawberry_remote.engine import AnyPlayback
from strawberry_remote.stats.constants import BITS_PER_BYTE, KILOBIT
from strawberry_remote.stats.models import (
    BufferOut,
    DropsOut,
    FeedbackOut,
    LatencyOut,
    StatsOut,
    StreamOut,
)
from strawberry_remote.stats.process import LoopLag, ProcessMeter
from strawberry_remote.stats.sampler import RateMeter, Totals

type MediaKind = Literal["stream", "voice"]


def _latency(
    gateway_ms: float | None, link: ConnectionSnapshot | None, kind: MediaKind | None
) -> LatencyOut:
    if link is None:
        return LatencyOut(gateway_ms=gateway_ms)
    beat = link.heartbeat
    return LatencyOut(
        gateway_ms=gateway_ms,
        media_ms=beat.last_ms,
        media_average_ms=beat.average_ms,
        media_worst_ms=beat.worst_ms,
        media_kind=kind,
        heartbeats_sent=beat.sent,
        heartbeats_acked=beat.acked,
    )


def _feedback(link: ConnectionSnapshot) -> FeedbackOut:
    totals = link.feedback
    return FeedbackOut(
        nack_messages=totals.nack_messages,
        nack_requested=totals.nack_requested,
        nack_answered=totals.nack_answered,
        pli=totals.pli,
        fir=totals.fir,
        other=totals.other,
        rtx_resent=link.rtx_resent,
        rtx_cached=link.rtx_cached,
    )


def _buffer(playback: AnyPlayback) -> BufferOut:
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
        self._video: RateMeter = RateMeter(clock)
        self._audio: RateMeter = RateMeter(clock)

    def start(self) -> None:
        self._lag.start(asyncio.get_running_loop())

    def stop(self) -> None:
        self._lag.stop()

    def forget_rates(self) -> None:
        """A new connection starts its totals again from nothing."""
        self._video.reset()
        self._audio.reset()

    def collect(
        self,
        *,
        connected: bool,
        gateway_ms: float | None,
        playback: AnyPlayback | None,
        plan: VideoPlan | None,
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
        measured = playback.stats()
        link = measured.connection
        stream = (
            StreamOut(
                width=plan.width,
                height=plan.height,
                fps=plan.fps,
                bitrate_kbps=plan.bitrate // int(KILOBIT),
                codec=playback.codec.name if playback.codec is not None else None,
            )
            if plan is not None
            else None
        )
        update: dict[str, object] = {
            "stream": stream,
            "drops": DropsOut(
                source_video=measured.dropped_video,
                source_audio=measured.dropped_audio,
                slips=measured.slips,
                stalls=stalls,
            ),
            "buffer": _buffer(playback),
        }
        if link is not None:
            update.update(
                latency=_latency(gateway_ms, link, kind),
                video=self._video.read(
                    Totals(link.video.frames, link.video.packets, link.video.bytes)
                ),
                audio=self._audio.read(
                    Totals(link.audio.frames, link.audio.packets, link.audio.bytes)
                ),
                feedback=_feedback(link),
            )
        return base.model_copy(update=update)
