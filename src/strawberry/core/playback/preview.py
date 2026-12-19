"""A look at what is being sent, for someone not in the channel.

It decodes the very access units the sender puts on the wire, so what it shows
is what viewers get: the slate, a remuxed file and a re-encode all look the same
to it, and a picture that is wrong on the wire is wrong here too. That costs a
decode, so nothing is decoded unless somebody is listening; the sender's side
of it is one cheap `offer` per frame.
"""

import contextlib
import fractions
import queue
import threading
import time
from collections.abc import Callable
from typing import Literal, final

import av
from av.packet import Packet
from av.video.codeccontext import VideoCodecContext
from av.video.frame import VideoFrame

from strawberry.common.logs import get_logger
from strawberry.core.media.codecs.specs import VideoCodec
from strawberry.core.media.frames import Timed, VideoPayload
from strawberry.core.media.typed_av import as_video_decoder, as_video_encoder
from strawberry.core.playback.constants import (
    BACKLOG,
    DECODERS,
    DEFAULT_FPS,
    DEFAULT_WIDTH,
    START_CODE,
)

logger = get_logger("preview")


Listener = Callable[[bytes], None]


def _open_video_context(name: str, mode: Literal["r", "w"]) -> VideoCodecContext:
    context = av.CodecContext.create(name, mode)
    if not isinstance(context, VideoCodecContext):
        raise TypeError(f"{name} is not a video codec")
    return context


def _decode(decoder: VideoCodecContext, data: bytes) -> list[VideoFrame] | str:
    """The pictures in one access unit, or why it could not be decoded."""
    try:
        return as_video_decoder(decoder).decode(Packet(data))
    except Exception as exc:
        return str(exc)


@final
class Preview:
    def __init__(
        self,
        codec: VideoCodec,
        *,
        width: int = DEFAULT_WIDTH,
        fps: float = DEFAULT_FPS,
    ) -> None:
        self._name = DECODERS.get(codec.name)
        self.width = width
        self._interval = 1 / fps
        self._lock = threading.Lock()
        self._listeners: list[Listener] = []
        self._queue: queue.Queue[bytes | None] = queue.Queue(BACKLOG)
        self._thread: threading.Thread | None = None
        self._stopped = False
        self.latest: bytes | None = None

    @property
    def supported(self) -> bool:
        return self._name is not None

    @property
    def wanted(self) -> bool:
        return bool(self._listeners)

    def listen(self, listener: Listener) -> Callable[[], None]:
        """Call `listener(jpeg)` (from a worker thread) for each picture.
        Returns the function that stops it."""
        with self._lock:
            self._listeners.append(listener)
            if self._thread is None and self.supported and not self._stopped:
                self._thread = threading.Thread(
                    target=self._work, name="preview", daemon=True
                )
                self._thread.start()
        if (latest := self.latest) is not None:
            listener(latest)

        def stop() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return stop

    def close(self) -> None:
        self._stopped = True
        with contextlib.suppress(queue.Empty, queue.Full):
            self._queue.put_nowait(None)

    def offer(self, item: Timed[VideoPayload]) -> None:
        """One picture's worth of what is being sent. Never blocks."""
        if not self._listeners or self._stopped:
            return
        payload = item.payload
        data = (
            START_CODE + START_CODE.join(payload)
            if isinstance(payload, list)
            else payload
        )
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            with contextlib.suppress(queue.Empty, queue.Full):
                while not self._queue.empty():
                    _ = self._queue.get_nowait()

    def _work(self) -> None:
        assert self._name is not None
        decoder = self._decoder()
        jpeg = _jpeg_encoder()
        last = 0.0
        skipped = 0
        while not self._stopped:
            try:
                data = self._queue.get(timeout=0.5)
            except queue.Empty:
                if not self._listeners:
                    decoder = self._decoder()
                continue
            if data is None:
                return
            if not self._listeners:
                continue
            decoded = _decode(decoder, data)
            if isinstance(decoded, str):
                if skipped == 0:
                    logger.debug(
                        "preview cannot decode yet, skipping until one decodes: {}",
                        decoded,
                    )
                skipped += 1
                continue
            if skipped:
                logger.debug("preview decoding again after skipping {}", skipped)
                skipped = 0
            frames = decoded
            now = time.monotonic()
            for frame in frames:
                if now - last < self._interval:
                    continue
                last = now
                picture = self._encode(jpeg, frame)
                if picture:
                    self.latest = picture
                    self._tell_listeners(picture)

    def _tell_listeners(self, picture: bytes) -> None:
        for listener in list(self._listeners):
            try:
                listener(picture)
            except Exception:
                logger.exception("preview listener failed")

    def _decoder(self) -> VideoCodecContext:
        assert self._name is not None
        return _open_video_context(self._name, "r")

    def _encode(
        self, jpeg: Callable[[int, int], VideoCodecContext], frame: VideoFrame
    ) -> bytes | None:
        height = max(2, round(frame.height * self.width / frame.width / 2) * 2)
        small = frame.reformat(width=self.width, height=height, format="yuvj420p")
        small.pts = 0
        small.time_base = fractions.Fraction(1, 1)
        try:
            context = jpeg(self.width, height)
            packets = as_video_encoder(context).encode(small)
        except Exception:
            logger.opt(exception=True).debug("jpeg encode failed")
            return None
        return bytes(packets[0]) if packets else None


def _jpeg_encoder() -> Callable[[int, int], VideoCodecContext]:
    """An MJPEG encoder per picture: each is independent, and the size can
    change (a new item, a new aspect) without a reconfigure."""

    def make(width: int, height: int) -> VideoCodecContext:
        context = _open_video_context("mjpeg", "w")
        context.width = width
        context.height = height
        context.pix_fmt = "yuvj420p"
        context.time_base = fractions.Fraction(1, 1)
        context.options = {"qscale": "6"}
        return context

    return make
