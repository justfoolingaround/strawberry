"""Where a track's frames go: DAVE encryption, then the connection.

Encrypting and submitting are one step under `send_order`: DAVE numbers a
frame when it is encrypted, so two threads must not interleave the two.
"""

import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Protocol, final, override

import davey

from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.frames import AccessUnit, Frame, FrameData, Media
from strawberry_remote.core.transport.state import ConnectionSnapshot


class _Dave(Protocol):
    @property
    def ready(self) -> bool: ...

    def encrypt_frame(
        self, media_type: davey.MediaType, codec: davey.Codec, frame: bytes
    ) -> bytes: ...


class _VideoSender(Protocol):
    @property
    def fps(self) -> float: ...
    @fps.setter
    def fps(self, value: float) -> None: ...


class SendConnection(Protocol):
    """What playback uses of a connection."""

    @property
    def dave_manager(self) -> _Dave: ...
    @property
    def video_codec(self) -> VideoCodec: ...
    @property
    def video_sender(self) -> _VideoSender: ...
    @property
    def video_ssrc(self) -> int: ...

    video_frame_interval: float
    send_order: threading.Lock

    def snapshot(self) -> ConnectionSnapshot: ...

    def note_encoded_frame(self, media: Media) -> None: ...
    def send_video_frame(self, frame: Frame, pts: float | None = None) -> None: ...
    def send_audio_frame(self, frame: FrameData, pts: float | None = None) -> None: ...
    def bind_clock(self, now: Callable[[], float]) -> None: ...
    def begin_run(self, media: Media, run_start: float) -> None: ...
    def set_video_bitrate(self, bitrate: int) -> None: ...
    async def wait_dave_ready(self) -> None: ...
    async def set_speaking(self, speaking: bool) -> object: ...
    async def set_video_state(
        self,
        state: bool,
        width: int = ...,
        height: int = ...,
        framerate: int = ...,
        *,
        bitrate: int = ...,
    ) -> object: ...


class MediaSink[P](ABC):
    """Takes one stream's payloads, in whatever shape its source yields."""

    media: Media

    def __init__(self, conn: SendConnection) -> None:
        self.conn: SendConnection = conn

    def begin_run(self, run_start: float) -> None:
        """A run of the source starts at `run_start` on the shared clock."""
        self.conn.begin_run(self.media, run_start)

    @abstractmethod
    def send(self, payload: P, pts: float) -> None:
        """Encrypt and send one payload, `pts` seconds into the run."""


@final
class AccessUnitSink(MediaSink[list[bytes]]):
    media: Media = "video"

    @override
    def send(self, payload: list[bytes], pts: float) -> None:
        self.conn.note_encoded_frame("video")
        with self.conn.send_order:
            encrypted = self.conn.dave_manager.encrypt_frame(
                davey.MediaType.video,
                self.conn.video_codec.davey_codec,
                AccessUnit(tuple(payload)).to_annex_b(),
            )
            self.conn.send_video_frame(AccessUnit.from_annex_b(encrypted), pts)


@final
class FrameSink(MediaSink[bytes]):
    media: Media = "video"

    @override
    def send(self, payload: bytes, pts: float) -> None:
        self.conn.note_encoded_frame("video")
        with self.conn.send_order:
            encrypted = self.conn.dave_manager.encrypt_frame(
                davey.MediaType.video, self.conn.video_codec.davey_codec, payload
            )
            self.conn.send_video_frame(FrameData(encrypted, plain=payload), pts)


@final
class AudioSink(MediaSink[bytes]):
    media: Media = "audio"

    @override
    def send(self, payload: bytes, pts: float) -> None:
        self.conn.note_encoded_frame("audio")
        with self.conn.send_order:
            encrypted = self.conn.dave_manager.encrypt_frame(
                davey.MediaType.audio, davey.Codec.opus, payload
            )
            self.conn.send_audio_frame(FrameData(encrypted), pts)
