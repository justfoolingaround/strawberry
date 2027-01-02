"""The webtorrent engine: Node's `webtorrent` library, driven through a small bridge."""

import asyncio
import itertools
import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal, final

from pydantic import BaseModel, ValidationError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.webtorrent.constants import (
    ANSWER_GRACE_SECONDS,
    BRIDGE,
    ENGINE_STOPPED,
    HASH_PREFIX,
    MILLISECONDS,
    MODULE_ENV,
    NO_NODE,
    NOT_ANSWERING,
    PIPE_CHUNK_BYTES,
    PROTOCOL_LINE_BYTES,
    RELEASE_SECONDS,
    SAFE_DIAGNOSTIC,
    START_EXIT,
    START_FAILURE,
    START_SECONDS,
    START_TIMEOUT,
    STOP_SECONDS,
    STOP_WAIT_SECONDS,
)
from strawberry_remote.ext.webtorrent.engines import (
    EngineError,
    TorrentFile,
    TorrentInfo,
    TorrentStream,
)
from strawberry_remote.ext.webtorrent.privacy import scrub

logger = get_logger("ext.webtorrent")


def find_module() -> Path | None:
    """The webtorrent library's entry file, from the environment or beside the CLI."""
    named = os.environ.get(MODULE_ENV)
    if named:
        path = Path(named)
        return path if path.is_file() else None
    command = shutil.which("webtorrent")
    if command is None:
        return None
    start = Path(command).resolve().parent
    for folder in (start, *start.parents):
        candidates = (
            folder / "node_modules" / "webtorrent" / "index.js",
            folder.parent / "webtorrent" / "index.js"
            if folder.name == "node_modules"
            else None,
        )
        found = next((p for p in candidates if p is not None and p.is_file()), None)
        if found is not None:
            return found
    return None


class _File(BaseModel, frozen=True):
    index: int
    path: str
    length: int


class _Subtitle(BaseModel, frozen=True):
    index: int
    url: str


class _Answer(BaseModel, frozen=True):
    id: int | None = None
    ok: bool = True
    error: str | None = None
    ready: bool | None = None
    infoHash: str | None = None
    name: str | None = None
    files: list[_File] | None = None
    url: str | None = None
    subtitles: list[_Subtitle] | None = None


async def _lines(stream: asyncio.StreamReader, what: str) -> AsyncIterator[bytes]:
    """The stream's lines; one longer than the reader's limit is skipped, not fatal."""
    skipping = False
    while True:
        try:
            line = await stream.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if exc.partial and not skipping:
                yield exc.partial
            return
        except asyncio.LimitOverrunError as exc:
            if not skipping:
                logger.warning("skipped an over-long line of {}", what)
            _ = await stream.read(exc.consumed)
            skipping = True
            continue
        if skipping:
            skipping = False
            continue
        yield line


def _started(ready: asyncio.Future[_Answer]) -> bool:
    """The bridge announced itself, so its end is news rather than a failed start."""
    return (
        not ready.cancelled()
        and ready.exception() is None
        and bool(ready.result().ready)
    )


def _start_reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return START_TIMEOUT.format(seconds=START_SECONDS)
    if isinstance(exc, OSError):
        return f"its download folder failed ({type(exc).__name__})"
    return str(exc)


async def _exhaust(stream: asyncio.StreamReader) -> None:
    while await stream.read(PIPE_CHUNK_BYTES):
        pass


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Kill the bridge and read its pipes to the end: `wait()` needs them closed."""
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            logger.debug("torrent bridge already exited")
    pipes = [p for p in (process.stdout, process.stderr) if p is not None]
    try:
        async with asyncio.timeout(STOP_WAIT_SECONDS):
            _ = await asyncio.gather(process.wait(), *map(_exhaust, pipes))
    except TimeoutError:
        logger.warning("torrent bridge pipes stayed open (pid {})", process.pid)
    except OSError as exc:
        logger.warning("torrent bridge pipes failed ({})", type(exc).__name__)


@final
class WebTorrentEngine:
    """Torrents through one long-lived Node process."""

    def __init__(self, node: str, module: Path, directory: Path | None = None) -> None:
        self._node: str = node
        self._module: Path = module
        self._directory: Path | None = directory
        self._owns_directory: bool = directory is None
        self._process: asyncio.subprocess.Process | None = None
        self._unresponsive: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[_Answer]] = {}
        self._ids = itertools.count(1)
        self._start_lock = asyncio.Lock()
        self._failed_starts = 0
        self._start_error = START_FAILURE
        self._closing = False
        self._tasks: list[asyncio.Task[None]] = []

    @classmethod
    def discover(cls) -> "WebTorrentEngine | None":
        """An engine if Node and the library are both installed, else None."""
        node = shutil.which("node")
        module = find_module()
        if node is None or module is None:
            return None
        return cls(node, module)

    def _healthy(self, process: asyncio.subprocess.Process) -> bool:
        """Running, answering, and both of its pipes still read."""
        return (
            process.returncode is None
            and process is not self._unresponsive
            and all(not task.done() for task in self._tasks)
        )

    async def _running(self) -> asyncio.subprocess.Process:
        failures = self._failed_starts
        async with self._start_lock:
            if failures != self._failed_starts:
                raise EngineError(self._start_error)
            process = self._process
            if process is not None:
                if self._healthy(process):
                    return process
                if process is self._unresponsive:
                    logger.warning(
                        "torrent bridge stopped answering; restarting it (pid {})",
                        process.pid,
                    )
                await self._discard()
            try:
                return await self._start()
            except (OSError, TimeoutError, EngineError) as exc:
                self._failed_starts += 1
                reason = _start_reason(exc)
                self._start_error = f"{START_FAILURE}: {reason}"
                logger.error("torrent bridge failed to start: {}", reason)
                await self._discard()
                raise EngineError(self._start_error) from None
            except asyncio.CancelledError:
                await self._discard()
                raise

    async def _start(self) -> asyncio.subprocess.Process:
        if self._directory is None:
            self._directory = Path(tempfile.mkdtemp(prefix="strawberry-torrent-"))
        loop = asyncio.get_running_loop()
        began = loop.time()
        try:
            process = await asyncio.create_subprocess_exec(
                self._node,
                str(BRIDGE),
                str(self._module),
                str(self._directory),
                str(PROTOCOL_LINE_BYTES),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=PROTOCOL_LINE_BYTES,
            )
        except OSError as exc:
            logger.debug("running Node failed ({})", type(exc).__name__)
            raise EngineError(NO_NODE) from None
        self._process = process
        ready: asyncio.Future[_Answer] = loop.create_future()
        self._tasks = [
            asyncio.create_task(self._read(process, ready)),
            asyncio.create_task(self._drain(process)),
        ]
        answer = await asyncio.wait_for(ready, START_SECONDS)
        if not answer.ready:
            raise EngineError(scrub(answer.error or START_EXIT))
        logger.info(
            "torrent bridge started in {:.1f} s (pid {})",
            loop.time() - began,
            process.pid,
        )
        return process

    def _fail_pending(self) -> None:
        for waiting in self._pending.values():
            if not waiting.done():
                waiting.set_exception(EngineError(ENGINE_STOPPED))
        self._pending.clear()

    async def _read(
        self, process: asyncio.subprocess.Process, ready: asyncio.Future[_Answer]
    ) -> None:
        assert process.stdout is not None
        try:
            async for raw in _lines(process.stdout, "bridge output"):
                self._deliver(raw, ready)
        except OSError as exc:
            logger.warning("bridge output failed ({})", type(exc).__name__)
        finally:
            if not ready.done():
                ready.set_exception(EngineError(START_EXIT))
            elif not self._closing and self._process is process and _started(ready):
                logger.warning(
                    "torrent bridge stopped unexpectedly (pid {})", process.pid
                )
            self._fail_pending()

    def _deliver(self, raw: bytes, ready: asyncio.Future[_Answer]) -> None:
        try:
            answer = _Answer.model_validate_json(raw)
        except ValidationError:
            logger.debug("torrent engine said something unreadable")
            return
        waiting = (
            ready
            if answer.ready is not None
            else self._pending.pop(answer.id, None)
            if answer.id is not None
            else None
        )
        if waiting is not None and not waiting.done():
            waiting.set_result(answer)

    async def _drain(self, process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        try:
            async for raw in _lines(process.stderr, "bridge diagnostics"):
                line = raw.decode(errors="replace").rstrip()
                logger.debug(
                    "webtorrent: {}",
                    line
                    if SAFE_DIAGNOSTIC.fullmatch(line)
                    else "[redacted diagnostic]",
                )
        except OSError as exc:
            logger.warning("bridge diagnostics failed ({})", type(exc).__name__)

    async def _ask(
        self,
        operation: Literal["inspect", "stream", "release", "stop"],
        *,
        timeout: float,
        process: asyncio.subprocess.Process | None = None,
        **fields: object,
    ) -> _Answer:
        process = process or await self._running()
        assert process.stdin is not None
        number = next(self._ids)
        waiting: asyncio.Future[_Answer] = asyncio.get_running_loop().create_future()
        self._pending[number] = waiting
        request = {
            "id": number,
            "op": operation,
            "timeoutMs": int(timeout * MILLISECONDS),
            **fields,
        }
        try:
            logger.debug("torrent request {} ({})", number, operation)
            async with asyncio.timeout(timeout + ANSWER_GRACE_SECONDS):
                process.stdin.write(json.dumps(request).encode() + b"\n")
                await process.stdin.drain()
                answer = await waiting
        except (BrokenPipeError, ConnectionResetError):
            logger.warning("bridge connection lost during {}", operation)
            raise EngineError(ENGINE_STOPPED) from None
        except TimeoutError:
            if process is self._process and process.returncode is None:
                self._unresponsive = process
            logger.error(
                "bridge request {} ({}) got no answer within {:.0f} s; "
                + "the bridge will be restarted",
                number,
                operation,
                timeout + ANSWER_GRACE_SECONDS,
            )
            raise EngineError(NOT_ANSWERING) from None
        finally:
            _ = self._pending.pop(number, None)
        if not answer.ok:
            reason = scrub(answer.error or "the torrent engine failed")
            logger.error("bridge request {} ({}) failed: {}", number, operation, reason)
            raise EngineError(reason)
        return answer

    async def inspect(self, link: str, *, timeout: float) -> TorrentInfo:
        """Fetch torrent metadata within the given time budget."""
        answer = await self._ask("inspect", timeout=timeout, link=link)
        if answer.infoHash is None or answer.files is None:
            raise EngineError("the torrent engine gave an answer without files")
        logger.debug(
            "inspected torrent {} ({} files)",
            answer.infoHash[:HASH_PREFIX],
            len(answer.files),
        )
        return TorrentInfo(
            info_hash=answer.infoHash,
            name=answer.name or answer.infoHash,
            files=tuple(
                TorrentFile(index=f.index, path=f.path, size=f.length)
                for f in answer.files
            ),
        )

    async def stream(
        self, link: str, index: int, *, subtitles: tuple[int, ...], timeout: float
    ) -> TorrentStream:
        """Serve file `index`, held for playback until released, and its subtitles."""
        answer = await self._ask(
            "stream", timeout=timeout, link=link, index=index, subtitles=subtitles
        )
        if answer.url is None:
            raise EngineError("the torrent engine gave no address")
        found = tuple((s.index, s.url) for s in answer.subtitles or ())
        info_hash = answer.url.partition("/webtorrent/")[2].partition("/")[0]
        logger.info(
            "streaming torrent {} file {} ({} of {} subtitle files found)",
            info_hash[:HASH_PREFIX],
            index,
            len(found),
            len(subtitles),
        )
        return TorrentStream(url=answer.url, subtitles=found)

    async def release(self, link: str) -> None:
        """Playback no longer holds the torrent; it may be dropped once unread."""
        process = self._process
        if process is None or not self._healthy(process):
            logger.debug("no torrent bridge to release a torrent from")
            return
        _ = await self._ask(
            "release", timeout=RELEASE_SECONDS, process=process, link=link
        )
        logger.debug("released a torrent from playback")

    async def close(self) -> None:
        """Release resources held for playback."""
        async with self._start_lock:
            process = self._process
            if process is None:
                return
            self._closing = True
            try:
                if self._healthy(process):
                    await self._stop(process)
            finally:
                await self._discard()
                self._closing = False
                logger.info("torrent bridge stopped (pid {})", process.pid)

    async def _stop(self, process: asyncio.subprocess.Process) -> None:
        try:
            _ = await self._ask("stop", timeout=STOP_SECONDS, process=process)
            _ = await asyncio.wait_for(process.wait(), STOP_WAIT_SECONDS)
        except (EngineError, TimeoutError, ProcessLookupError) as exc:
            logger.warning(
                "torrent bridge did not stop cleanly ({})", type(exc).__name__
            )

    async def _discard(self) -> None:
        process, self._process = self._process, None
        self._unresponsive = None
        for task in self._tasks:
            _ = task.cancel()
        _ = await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if process is not None:
            await _reap(process)
        if self._owns_directory and self._directory is not None:
            try:
                shutil.rmtree(self._directory)
            except OSError as exc:
                logger.warning(
                    "could not remove torrent downloads ({})", type(exc).__name__
                )
            self._directory = None


__all__ = ["WebTorrentEngine", "find_module"]
