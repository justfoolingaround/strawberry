"""The statistics display's wire shape: what `GET /api/stats` returns."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field


class LatencyOut(BaseModel):
    gateway_ms: Annotated[
        float | None, Field(description="Discord gateway heartbeat round trip")
    ] = None
    media_ms: Annotated[
        float | None, Field(description="the media connection's latest heartbeat")
    ] = None
    media_average_ms: float | None = None
    media_worst_ms: float | None = None
    media_kind: Annotated[
        Literal["stream", "voice"] | None,
        Field(description="which media connection is open"),
    ] = None
    heartbeats_sent: int = 0
    heartbeats_acked: int = 0


class MediaOut(BaseModel):
    frames: int = 0
    packets: int = 0
    bytes: int = 0
    fps: float = 0.0
    packets_per_second: float = 0.0
    kbps: float = 0.0


class FeedbackOut(BaseModel):
    nack_messages: int = 0
    nack_requested: int = 0
    nack_answered: int = 0
    pli: int = 0
    fir: int = 0
    other: int = 0
    rtx_resent: int = 0
    rtx_cached: int = 0


class DropsOut(BaseModel):
    source_video: Annotated[
        int, Field(description="decoded video frames discarded: the sender fell behind")
    ] = 0
    source_audio: int = 0
    slips: Annotated[
        int, Field(description="times a sender dropped its backlog to catch up")
    ] = 0
    stalls: Annotated[int, Field(description="buffering screens shown")] = 0


class BufferOut(BaseModel):
    seconds_ahead: float | None = None
    bytes_ahead: int | None = None
    fill_kbps: float | None = None


class StreamOut(BaseModel):
    width: int
    height: int
    fps: int
    bitrate_kbps: int
    codec: str | None


class ThreadOut(BaseModel):
    name: str
    cpu_percent: Annotated[
        float, Field(description="share of ONE core, like cpu_percent")
    ]


class ProcessOut(BaseModel):
    cpu_percent: Annotated[
        float, Field(description="100 is one whole core, so it can pass 100")
    ] = 0.0
    cores: Annotated[
        list[float],
        Field(
            description="load of each core of the whole machine, not just this process"
        ),
    ] = []
    busiest_threads: Annotated[
        list[ThreadOut],
        Field(description="what makes up cpu_percent, busiest first"),
    ] = []
    memory_mb: float | None = None
    threads: int = 0
    loop_lag_ms: Annotated[
        float, Field(description="the worst delay of the event loop since last read")
    ] = 0.0


class StatsOut(BaseModel):
    at: float
    uptime_seconds: float
    connected: bool
    streaming: bool
    stream: StreamOut | None = None
    latency: LatencyOut = LatencyOut()
    video: MediaOut = MediaOut()
    audio: MediaOut = MediaOut()
    feedback: FeedbackOut = FeedbackOut()
    drops: DropsOut = DropsOut()
    buffer: BufferOut = BufferOut()
    process: ProcessOut = ProcessOut()
