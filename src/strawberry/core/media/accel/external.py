"""H.264 encoding through the system's ffmpeg program, raw pictures in on stdin and
Annex B out on stdout: it is built for this machine's drivers, and PyAV's is not."""

import functools
import io
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import IO, Annotated, final

from av import VideoFrame

from strawberry.common.logs import context_thread, get_logger
from strawberry.core.media.accel.backend import EncoderFailed, EncoderRequest, Picture
from strawberry.core.media.accel.constants import (
    ENCODER_FLAG,
    ENCODERS_LIST_SECONDS,
    HARDWARE_PROFILE,
    NVENC_H264,
    PIPE_CHUNK_BYTES,
    QSV_H264,
    STDERR_LINES,
    STOP_SECONDS,
    SYSTEM_PREFIX,
    SYSTEM_STALL_SECONDS,
    SYSTEM_START_SECONDS,
    SYSTEM_WATCH_SECONDS,
)
from strawberry.core.media.codecs.specs import NalSpec
from strawberry.core.media.containers.annexb import NalPacketIterator
from strawberry.core.media.containers.constants import NAL_START_CODE

logger = get_logger("sources")


def system_name(name: str) -> str | None:
    """The ffmpeg encoder behind a `ffmpeg:` name, or None for other names."""
    return name.removeprefix(SYSTEM_PREFIX) if name.startswith(SYSTEM_PREFIX) else None


@functools.cache
def system_encoders() -> frozenset[str]:
    """The encoders the system ffmpeg has; empty when there is no ffmpeg."""
    program = shutil.which("ffmpeg")
    if program is None:
        return frozenset()
    try:
        listed = subprocess.run(
            [program, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=ENCODERS_LIST_SECONDS,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.info("the system ffmpeg did not list its encoders: {}", exc)
        return frozenset()
    found: set[str] = set()
    for line in listed.splitlines():
        flags, _, rest = line.strip().partition(" ")
        if flags.startswith(ENCODER_FLAG) and rest:
            found.add(rest.split()[0])
    return frozenset(found)


def system_args(name: str, request: EncoderRequest) -> list[str]:
    """ffmpeg's arguments for `name`: low latency, no B-frames, a 1 s GOP, and an
    access unit delimiter before each picture, which is how pictures are told apart."""
    fps = request.framerate
    if name == NVENC_H264:
        tuned = ["-preset", "p4", "-tune", "ll", "-rc", "cbr", "-zerolatency", "1",
                 "-forced-idr", "1", "-delay", "0"]  # fmt: skip
    elif name == QSV_H264:
        tuned = ["-vf", "format=nv12", "-preset", "veryfast", "-look_ahead", "0",
                 "-async_depth", "1"]  # fmt: skip
    else:
        raise ValueError(f"no system ffmpeg setup for {name!r}")
    return [
        "-hide_banner", "-nostdin", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "yuv420p",
        "-s", f"{request.width}x{request.height}", "-r", str(fps), "-i", "pipe:0",
        "-an", "-c:v", name, "-g", str(fps), "-bf", "0", "-b:v", str(request.bitrate),
        "-maxrate", str(request.peak), "-bufsize", str(request.buffer_bits),
        *tuned, "-profile:v", HARDWARE_PROFILE,
        "-bsf:v", "h264_metadata=aud=insert", "-flush_packets", "1",
        "-f", "h264", "pipe:1",
    ]  # fmt: skip


def _pipe(stream: IO[bytes] | None) -> IO[bytes]:
    if stream is None:
        raise EncoderFailed("the system ffmpeg has no pipe to talk over")
    return stream


@final
class SystemEncoder:
    """One ffmpeg process making one stream; pictures come out in order."""

    def __init__(self, name: str, request: EncoderRequest) -> None:
        program = shutil.which("ffmpeg")
        spec = request.codec.nal
        if program is None or spec is None:
            raise EncoderFailed(f"the system ffmpeg cannot make {request.codec.name}")
        self.name: str = name
        self._spec: NalSpec = spec
        self._bitrate: int = request.bitrate
        self._child: subprocess.Popen[bytes] = subprocess.Popen(
            [program, *system_args(name, request)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._lock: threading.Lock = threading.Lock()
        self._pending: Annotated[
            deque[tuple[int | None, float]],
            "each picture given and not yet made: its pts, and when it went in",
        ] = deque()
        self._ready: list[Picture] = []
        self._said: deque[str] = deque(maxlen=STDERR_LINES)
        self._ended: Annotated[threading.Event, "its output reached its end"] = (
            threading.Event()
        )
        self._output_closed: float | None = None
        self._closing: Annotated[
            threading.Event, "we are ending it: its input closed, or it is stopped"
        ] = threading.Event()
        self._writing: float | None = None
        self._last_written: Annotated[
            float | None, "when the last picture went in: a pause is ours, not its"
        ] = None
        self._made_any: bool = False
        self._first_out: Annotated[
            float | None,
            "when the first picture came out: the start's backlog ages from it",
        ] = None
        self._stalled: str | None = None
        self._threads: tuple[threading.Thread, ...] = (
            context_thread(self._read, name="system-encoder-out"),
            context_thread(self._listen, name="system-encoder-err"),
            context_thread(self._watch, name="system-encoder-watch"),
        )
        for thread in self._threads:
            thread.start()
        logger.info(
            "encoding on the system ffmpeg's {} {}x{}@{}",
            name,
            request.width,
            request.height,
            request.framerate,
        )

    @property
    def pix_fmt(self) -> str:
        return "yuv420p"

    @property
    def bit_rate(self) -> int:
        return self._bitrate

    def _why(self) -> str:
        if self._stalled is not None:
            return self._stalled
        if self._ended.is_set() and self._child.poll() is None:
            return "its output closed while it kept running"
        said = " ".join(self._said).strip()
        code = self._child.poll()
        return said or (
            f"it exited with code {code}" if code is not None else "no answer"
        )

    def _read(self) -> None:
        """Cut stdout into access units: each starts at a delimiter."""
        units = NalPacketIterator(self._spec)
        fd = _pipe(self._child.stdout).fileno()
        try:
            while True:
                chunk = os.read(fd, PIPE_CHUNK_BYTES)
                for unit in units.iter_access_units(chunk):
                    self._finish(unit)
                if not chunk:
                    break
        except OSError as exc:
            logger.debug("the system encoder's output closed: {}", exc)
        finally:
            self._output_closed = time.monotonic()
            self._ended.set()

    def _watch(self) -> None:
        """Kill a child that stopped reading, stopped making pictures or closed its
        output while alive, so a producer blocked on it wakes with an error. Runs
        until we end the child ourselves, not merely until its output ends."""
        while not self._closing.wait(SYSTEM_WATCH_SECONDS):
            if self._child.poll() is not None:
                return  # gone: the next encode says why
            why = self._stall(time.monotonic())
            if why is None:
                continue
            self._stalled = why
            logger.warning("the system {} stalled ({}); stopping it", self.name, why)
            self._child.kill()
            return

    def _stall(self, now: float) -> str | None:
        """What is wrong with a living child, or None."""
        closed = self._output_closed
        if closed is not None and now - closed >= SYSTEM_WATCH_SECONDS:
            return "its output closed while it kept running"
        # Until its first picture it may still be opening the device.
        limit = SYSTEM_STALL_SECONDS if self._made_any else SYSTEM_START_SECONDS
        writing = self._writing
        if writing is not None and self._first_out is not None:
            writing = max(writing, self._first_out)
        if writing is not None and now - writing > limit:
            return f"stuck {now - writing:.0f}s taking a picture"
        last = self._last_written
        if last is not None and now - last > limit:
            # We stopped giving it pictures (the buffer is full): the one it holds
            # until the next arrives is waiting on us.
            return None
        with self._lock:
            behind = len(self._pending)
            oldest = self._pending[0][1] if self._pending else None
        if oldest is not None and self._first_out is not None:
            # Pictures taken while it was still opening wait from when it answers.
            oldest = max(oldest, self._first_out)
        if oldest is not None and now - oldest > limit:
            return f"{behind} pictures waiting, the oldest for {now - oldest:.0f}s"
        return None

    def _finish(self, nalus: list[bytes]) -> None:
        key = any(self._spec.type(n) in self._spec.keyframe_types for n in nalus)
        annex_b = b"".join(NAL_START_CODE + n for n in nalus)
        with self._lock:
            pts = self._pending.popleft()[0] if self._pending else None
            self._ready.append(Picture(annex_b, key, pts))
        if self._first_out is None:
            self._first_out = time.monotonic()
        self._made_any = True

    def _listen(self) -> None:
        for line in io.TextIOWrapper(_pipe(self._child.stderr), errors="replace"):
            self._said.append(line.strip())

    def _take(self) -> list[Picture]:
        with self._lock:
            ready, self._ready = self._ready, []
        return ready

    def _drain(self) -> list[Picture]:
        """What it still holds. Raises if it hung or failed finishing: losing the
        end of the stream silently would look like success."""
        self._closing.set()
        try:
            _pipe(self._child.stdin).close()
        except OSError as exc:
            logger.debug("the system encoder's input was already closed: {}", exc)
        try:
            ended = self._ended.wait(STOP_SECONDS)
            _ = self._child.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            ended = False
        if not ended:
            self.close()
            raise EncoderFailed(f"the system {self.name} did not finish; stopped it")
        with self._lock:
            lost = len(self._pending)
        code = self._child.returncode
        if code:
            raise EncoderFailed(
                f"the system {self.name} failed finishing (exit {code}, {lost} "
                + f"pictures never made): {self._why()}"
            )
        if lost:
            logger.warning(
                "the system {} finished without {} of its pictures", self.name, lost
            )
        return self._take()

    def encode(self, frame: VideoFrame | None, /) -> list[Picture]:
        if frame is None:
            return self._drain()
        if self._child.poll() is not None or self._ended.is_set():
            raise EncoderFailed(f"the system {self.name} stopped: {self._why()}")
        packed = frame.reformat(format="yuv420p").to_ndarray().tobytes()
        with self._lock:
            now = time.monotonic()
            last = self._last_written
            if last is not None and now - last > SYSTEM_WATCH_SECONDS:
                # after a pause of ours, what it held has waited from now
                self._pending = deque((pts, now) for pts, _ in self._pending)
            self._pending.append((frame.pts, now))
        stdin = _pipe(self._child.stdin)
        self._writing = time.monotonic()
        try:
            _ = stdin.write(packed)
            stdin.flush()
        except (OSError, ValueError) as exc:
            raise EncoderFailed(
                f"the system {self.name} stopped: {self._why()}"
            ) from exc
        finally:
            self._writing = None
        self._last_written = time.monotonic()
        return self._take()

    def close(self) -> None:
        """Stop the process, let its readers reach the end of its pipes, then close."""
        child = self._child
        self._closing.set()
        if child.poll() is None:
            child.terminate()
            try:
                _ = child.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
                _ = child.wait(STOP_SECONDS)
        self._ended.set()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(STOP_SECONDS)
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is None:
                continue
            try:
                stream.close()
            except OSError as exc:
                logger.debug("a system encoder pipe did not close cleanly: {}", exc)
