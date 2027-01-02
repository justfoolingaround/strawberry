"""What to stream, and how to open it again."""

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Annotated, cast, override

from av.container import InputContainer

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.core.media.accel import SOFTWARE_ONLY, Acceleration
from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.encode.constants import (
    DEFAULT_BITRATE,
    PEAK_BITRATE_FACTOR,
    REDUCED_BITRATE,
)
from strawberry_remote.core.media.source.constants import (
    HIGH_BITRATE_MIN_FPS,
    HIGH_BITRATE_MIN_HEIGHT,
    PENDING_WAIT_SECONDS,
    WAIT_TICK_SECONDS,
)
from strawberry_remote.core.media.source.errors import NoSuchStream as NoSuchStream
from strawberry_remote.core.media.source.errors import (
    SourceUnavailable as SourceUnavailable,
)
from strawberry_remote.core.media.source.errors import brief
from strawberry_remote.core.media.source.probe import Probe
from strawberry_remote.core.media.source.pyav_source import BufferLanding, PyAVSource
from strawberry_remote.core.media.source.types import (
    FrameOverlay,
    PacketReader,
    StreamPlan,
)
from strawberry_remote.core.media.subtitles import LiveCues
from strawberry_remote.core.media.subtitles.constants import STREAM

logger = get_logger("sources")


@dataclass(frozen=True)
class VideoPlan:
    """The numbers every part of the video path has to agree on."""

    width: int
    height: int
    fps: int
    bitrate: int
    bitrate_max: int

    @classmethod
    def from_probe(
        cls, probe: Probe, *, width: int = 0, height: int = 0
    ) -> "VideoPlan":
        """Choose what to encode, from what the source is."""
        if not probe.video:
            raise NoSuchStream("the source has no video stream")

        largest = max(probe.video, key=lambda v: v.width * v.height)
        chosen_width = width or largest.width
        chosen_height = height or largest.height

        fps = max(1, round(largest.fps))

        high = chosen_height >= HIGH_BITRATE_MIN_HEIGHT or fps >= HIGH_BITRATE_MIN_FPS
        bitrate = DEFAULT_BITRATE if high else REDUCED_BITRATE
        return cls(
            width=chosen_width,
            height=chosen_height,
            fps=fps,
            bitrate=bitrate,
            bitrate_max=int(bitrate * PEAK_BITRATE_FACTOR),
        )


class SubtitleFile(Frozen):
    """A subtitle file a lookup found beside the media: its address and name."""

    url: str
    name: str
    language: str | None = None
    forced: bool = False


@dataclass(frozen=True)
class Opened:
    """One acquisition: what the source is, where from, and the handles."""

    probe: Probe
    video: str
    audio: "str | None"
    container: InputContainer | None = None
    audio_container: InputContainer | None = None
    title: Annotated[
        str | None, "what the media calls itself, when the backend knows (yt-dlp does)"
    ] = None
    subtitles: tuple[SubtitleFile, ...] = ()


class Source(ABC):
    """A media source."""

    def __init__(self) -> None:
        self.opened: Opened = self.acquire()
        self.cues: Annotated[
            dict[int, LiveCues],
            "by stream index: what each text subtitle stream said, as it was read",
        ] = {
            int(t.location.removeprefix(STREAM)): LiveCues()
            for t in self.opened.probe.subtitles
        }
        self._current: PyAVSource | None = None
        self._lock: threading.Condition = threading.Condition()
        self._codec: VideoCodec | None = None
        self._profile: str | None = None
        self._accel: Acceleration = SOFTWARE_ONLY
        self._picture: Annotated[
            bool, "the picture is sent (False for a voice channel's audio)"
        ] = True
        self._on_discard: Annotated[
            list[Callable[[], None]], "told once when the item is done with"
        ] = []
        self.start_at: Annotated[
            float, "where the next reader starts, in seconds into the media"
        ] = 0.0
        self.overlay: Annotated[
            FrameOverlay | None,
            "drawn on every frame; a source with one is always re-encoded",
        ] = None
        self._plan: StreamPlan | None = None
        self._held: Annotated[
            bool, "the readers may all let go and the pipeline still stays"
        ] = False
        self._pending: Annotated[
            BufferLanding | None,
            "a move within the buffer, waiting for the readers to let go",
        ] = None
        self._built_with: Annotated[
            tuple[object, ...] | None,
            "what the pipeline was built for, to tell if a warmed one still fits",
        ] = None
        self._reuse_urls: Annotated[
            bool, "the next reopen is a seek, not an expiry: the URLs are still good"
        ] = False
        self._holders: Annotated[
            dict[PyAVSource, int],
            "how many readers each pipeline still has out",
        ] = {}
        self._acquiring: Annotated[
            bool, "a reader is opening and building outside the lock"
        ] = False

    @abstractmethod
    def acquire(self) -> Opened:
        """Open the source, or raise `SourceUnavailable`."""

    @property
    def probe(self) -> Probe:
        return self.opened.probe

    @property
    def subtitle_files(self) -> tuple[SubtitleFile, ...]:
        """Subtitle files that came with the lookup (sidecars of a torrent's file)."""
        return self.opened.subtitles

    @property
    def has_audio(self) -> bool:
        """Whether there is audio to send: here, or as a separate URL."""
        return bool(self.probe.audio or self.opened.audio)

    def plan(self) -> StreamPlan:
        return self._plan or VideoPlan.from_probe(self.probe)

    @property
    def title(self) -> str | None:
        return self.opened.title

    @property
    def duration(self) -> float | None:
        """Length in seconds, or None when unknown (a live source)."""
        durations = [v.duration for v in self.probe.video if v.duration]
        durations += [a.duration for a in self.probe.audio if a.duration]
        if self.probe.container_duration:
            durations.append(self.probe.container_duration)
        return max(durations) if durations else None

    @property
    def seekable(self) -> bool:
        """Whether `seek` means anything: the length is known."""
        return self.duration is not None

    def seek(self, seconds: float) -> float:
        """Make the next reader start at `seconds`; returns the position used."""
        duration = self.duration
        if duration is not None:
            seconds = min(seconds, max(0.0, duration - 1.0))
        self.start_at = max(0.0, seconds)
        self._reuse_urls = True
        with self._lock:
            self._pending = None
            self._drop_unread()
        logger.info("seek to {:.1f}s: reopening the source there", self.start_at)
        return self.start_at

    def seek_buffered(self, seconds: float) -> float | None:
        """Seek by moving within what is already buffered, if it is."""
        duration = self.duration
        if duration is not None:
            seconds = min(seconds, max(0.0, duration - 1.0))
        with self._lock:
            current = self._current
            if current is None:
                return None
            landing = current.plan_buffered_seek(max(0.0, seconds))
            if landing is None:
                return None
            holders = sum(self._holders.values())
            if holders == 0:
                applied = current.apply_buffered_seek(landing)
                logger.info(
                    "seek to {:.1f}s: {}",
                    landing.pts,
                    "inside the buffer" if applied else "buffer could not apply it",
                )
                return landing.pts if applied else None
            self._pending = landing
            self.start_at = landing.pts
            self._reuse_urls = True
            logger.info("seek to {:.1f}s: inside the buffer, on next read", landing.pts)
            return landing.pts

    @property
    def buffered_until(self) -> float | None:
        current = self._current
        return current.buffered_until if current is not None else None

    def drops(self) -> tuple[int, int]:
        """Video frames and audio packets dropped by the pipeline so far."""
        current = self._current
        return current.drops() if current is not None else (0, 0)

    def buffer_bytes(self) -> tuple[int, float] | None:
        """Bytes made and waiting, and how fast they are arriving."""
        current = self._current
        return current.buffer_bytes() if current is not None else None

    def buffer_complete(self) -> bool:
        """Nothing more will come into the buffer without reading it."""
        current = self._current
        return current is None or current.buffer_complete()

    def _reopen(self, last: Opened) -> Opened:
        """Open the source again after it was released."""
        if self._reuse_urls:
            self._reuse_urls = False
            container = None
            try:
                probe, container = PyAVSource.probe_open(last.video)
                audio_container = None
                if last.audio and last.audio != last.video:
                    _, audio_container = PyAVSource.probe_open(last.audio)
                return Opened(
                    probe,
                    last.video,
                    last.audio,
                    container,
                    audio_container,
                    last.title,
                )
            except Exception as exc:
                logger.info("reopening for a seek failed ({}); acquiring afresh", exc)
                if container is not None:
                    container.close()  # the picture's half opened; the sound's did not
        return self.acquire()

    def configure(
        self,
        codec: VideoCodec,
        *,
        profile: "str | None" = None,
        plan: "StreamPlan | None" = None,
        accel: Acceleration | None = None,
        picture: bool = True,
    ) -> "Source":
        """Say how to encode, and on what hardware (`None` keeps the last choice);
        without `picture`, only the sound is read."""
        self._plan = plan
        self._codec = codec
        self._profile = profile
        self._picture = picture
        if accel is not None:
            self._accel = accel
        logger.debug(
            "configured for {} (profile {}, plan {}, {})",
            codec,
            profile,
            plan,
            self._accel,
        )
        with self._lock:
            made = self._built_with
            if made is not None and made != self._key(codec, profile):
                self._drop_unread()
        return self

    def _key(self, codec: VideoCodec, profile: str | None) -> tuple[object, ...]:
        """What a built pipeline depends on: if any of it changes, it is rebuilt."""
        return (
            codec,
            profile,
            self.plan(),
            self.start_at,
            self.overlay,
            self._accel,
            self._picture,
        )

    def reader(self, media: str) -> "tuple[PyAVSource, PacketReader]":
        """The source in use, and the reader for `media`."""
        if self._codec is None:
            raise RuntimeError("configure the source before opening it")
        with self._lock:
            deadline = time.monotonic() + PENDING_WAIT_SECONDS
            while self._pending is not None and time.monotonic() < deadline:
                _ = self._lock.wait(WAIT_TICK_SECONDS)
            if self._pending is not None:
                logger.warning("a seek within the buffer did not complete; reopening")
                self._pending = None
                self._current = None
                self.opened = replace(self.opened, container=None, audio_container=None)
            current = self._ensure_current()
            self._holders[current] = self._holders.get(current, 0) + 1
        return current, cast("PacketReader", getattr(current, media))

    def _ensure_current(self) -> PyAVSource:
        """The pipeline in use, made if there is none: called with the lock held, it
        opens and builds outside it, and remakes one a seek made stale meanwhile."""
        while self._current is None:
            if self._acquiring:
                _ = self._lock.wait(WAIT_TICK_SECONDS)
                continue
            codec = self._codec
            if codec is None:
                raise RuntimeError("configure the source before opening it")
            self._acquiring = True
            last = self.opened
            self._lock.release()
            try:
                opened, built, key = self._acquire_pipeline(last, codec)
            finally:
                _ = self._lock.acquire()
                self._acquiring = False
                self._lock.notify_all()
            if key != self._key(codec, self._profile):
                logger.info("the source changed while it was opened; opening again")
                self.opened = replace(opened, container=None, audio_container=None)
                _close_in_background(built)
                continue
            self.opened = opened
            self._current = built
        return self._current

    def _acquire_pipeline(
        self, last: Opened, codec: VideoCodec
    ) -> tuple[Opened, PyAVSource, tuple[object, ...]]:
        """Open (unless `last` is still open) and build; what was opened is closed
        again if the build fails, so the next attempt opens afresh."""
        opened = last if last.container is not None else self._reopen(last)
        key = self._key(codec, self._profile)
        try:
            built = self._build(opened, codec)
        except BaseException:
            with self._lock:
                self.opened = replace(opened, container=None, audio_container=None)
            _close_containers(opened)
            raise
        return opened, built, key

    def release(self, source: object) -> None:
        """Let go of `source`: the next reader acquires afresh."""
        if not isinstance(source, PyAVSource):
            raise TypeError("released something this source did not hand out")
        with self._lock:
            remaining = self._holders.get(source, 1) - 1
            if remaining > 0:
                self._holders[source] = remaining
            else:
                _ = self._holders.pop(source, None)
            failed = source.failure is not None
            if failed and self._current is source:
                self._resume_after(source)
            pending = self._pending if self._current is source else None
            if pending is not None and not failed:
                if remaining > 0:
                    return
                self._pending = None
                if source.apply_buffered_seek(pending):
                    self._lock.notify_all()
                    return
                self._lock.notify_all()
            if self._held and self._current is source and not failed:
                return
            if self._current is source:
                self._current = None
                self.opened = replace(self.opened, container=None, audio_container=None)
            if remaining > 0:
                return
        _close_in_background(source)

    def _resume_after(self, failed: PyAVSource) -> None:
        """After a failure part-way, the next reader reopens where the picture got
        to (a live source rejoins where it is now). Called with the lock held."""
        position = failed.read_until
        self._pending = None
        self._reuse_urls = False
        if not self.seekable or position is None:
            logger.warning("the source failed ({}); reopening it", failed.failure)
            return
        self.start_at = position
        logger.warning(
            "the source failed at {:.1f}s ({}); reopening it there",
            self.start_at,
            failed.failure,
        )

    def hold(self) -> None:
        """Keep the pipeline, and what it has buffered, when the readers let go."""
        with self._lock:
            self._held = True
        logger.debug("holding the buffer while nobody reads")

    def unhold(self) -> None:
        with self._lock:
            self._held = False

    def when_discarded(self, callback: Callable[[], None]) -> None:
        """Call `callback` once, when the item is done with (see `discard`)."""
        self._on_discard.append(callback)

    def discard(self) -> None:
        """Close what `acquire` opened."""
        told, self._on_discard = self._on_discard, []
        for callback in told:
            try:
                callback()
            except Exception:
                logger.exception("a callback on discarding a source failed")
        with self._lock:
            self._held = False
            if self._holders or self._acquiring:
                return
            self._drop_unread()
            opened = self.opened
            self.opened = replace(self.opened, container=None, audio_container=None)
        _close_containers(opened)

    def warm(self) -> None:
        """Start decoding before the first reader arrives (the next item of a queue)."""
        with self._lock:
            if self._codec is None:
                raise RuntimeError("configure the source before warming it")
            current = self._ensure_current()
        current.warm()

    def _drop_unread(self) -> None:
        """Close a pipeline nobody is reading (warmed, then not used as it was
        made). Called with the lock held."""
        current = self._current
        if current is None or self._holders:
            return
        self._current = None
        self.opened = replace(self.opened, container=None, audio_container=None)
        _close_in_background(current)

    def _build(self, opened: Opened, codec: VideoCodec) -> PyAVSource:
        plan = self.plan()
        self._built_with = self._key(codec, self._profile)
        return PyAVSource(
            opened.video,
            codec=codec,
            width=plan.width,
            height=plan.height,
            framerate=plan.fps,
            bitrate=plan.bitrate,
            bitrate_max=plan.bitrate_max,
            profile=self._profile,
            container=opened.container,
            audio_container=opened.audio_container,
            audio_source=opened.audio,
            start_seconds=self.start_at,
            buffered=self.seekable,
            overlay=self.overlay,
            subtitle_sinks=self.cues,
            accel=self._accel,
            picture=self._picture,
        )


def _close_in_background(pipeline: PyAVSource) -> None:
    """Close `pipeline` on a thread of its own: closing waits for its workers."""
    threading.Thread(target=pipeline.close, daemon=True, name="source-close").start()


def _close_containers(opened: Opened) -> None:
    for container in (opened.container, opened.audio_container):
        if container is None:
            continue
        try:
            container.close()
        except Exception as exc:
            logger.debug("closing a container failed: {}", brief(str(exc)))


class PlainSource(Source):
    """A path or URL. Kept because reopening it needs it."""

    def __init__(self, url: str) -> None:
        self.url: str = url
        super().__init__()

    @override
    def acquire(self) -> Opened:
        try:
            probe, container = PyAVSource.probe_open(self.url)
        except Exception as exc:
            raise SourceUnavailable(
                f"cannot open {brief(self.url)!r}: {brief(str(exc))}"
            ) from exc

        if not probe.video:
            container.close()
            raise NoSuchStream(f"{brief(self.url)!r} has no video stream")
        return Opened(probe=probe, video=self.url, audio=None, container=container)
