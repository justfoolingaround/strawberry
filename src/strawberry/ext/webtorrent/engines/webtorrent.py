"""The webtorrent engine: Node's `webtorrent` library, driven through a small bridge."""

import asyncio
import itertools
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Literal, final

from pydantic import BaseModel, ValidationError

from strawberry.common.logs import get_logger
from strawberry.ext.webtorrent.constants import (
    ANSWER_GRACE_SECONDS,
    BRIDGE,
    HASH_PREFIX,
    MILLISECONDS,
    MODULE_ENV,
    SAFE_DIAGNOSTIC,
    START_FAILURE,
    STOP_SECONDS,
    STOP_WAIT_SECONDS,
)
from strawberry.ext.webtorrent.engines import (
    EngineError,
    TorrentFile,
    TorrentInfo,
)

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


class _File(BaseModel):
    index: int
    path: str
    length: int


class _Answer(BaseModel):
    id: int | None = None
    ok: bool = True
    error: str | None = None
    ready: bool | None = None
    infoHash: str | None = None
    name: str | None = None
    files: list[_File] | None = None
    url: str | None = None


@final
class WebTorrentEngine:
    """Torrents through one long-lived Node process."""

    def __init__(self, node: str, module: Path, directory: Path | None = None) -> None:
        self._node: str = node
        self._module: Path = module
        self._directory: Path | None = directory
        self._owns_directory: bool = directory is None
        self._process: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[_Answer]] = {}
        self._ids = itertools.count(1)
        self._start_lock = asyncio.Lock()
        self._failed_starts = 0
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

    async def _running(self) -> asyncio.subprocess.Process:
        failures = self._failed_starts
        async with self._start_lock:
            if failures != self._failed_starts:
                raise EngineError(START_FAILURE)
            if self._process is not None:
                if self._process.returncode is None and not self._tasks[0].done():
                    return self._process
                await self._discard()
            try:
                return await self._start()
            except (OSError, TimeoutError, EngineError) as exc:
                self._failed_starts += 1
                logger.error("torrent bridge failed to start ({})", type(exc).__name__)
                await self._discard()
                raise EngineError(START_FAILURE) from None
            except asyncio.CancelledError:
                await self._discard()
                raise

    async def _start(self) -> asyncio.subprocess.Process:
        if self._directory is None:
            self._directory = Path(tempfile.mkdtemp(prefix="strawberry-torrent-"))
        process = await asyncio.create_subprocess_exec(
            self._node,
            str(BRIDGE),
            str(self._module),
            str(self._directory),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._process = process
        ready: asyncio.Future[_Answer] = asyncio.get_running_loop().create_future()
        self._tasks = [
            asyncio.create_task(self._read(process, ready)),
            asyncio.create_task(self._drain(process)),
        ]
        _ = await asyncio.wait_for(ready, ANSWER_GRACE_SECONDS)
        logger.info("torrent bridge started (pid {})", process.pid)
        return process

    def _fail_pending(self) -> None:
        for waiting in self._pending.values():
            if not waiting.done():
                waiting.set_exception(EngineError("the torrent engine stopped"))
        self._pending.clear()

    async def _read(
        self, process: asyncio.subprocess.Process, ready: asyncio.Future[_Answer]
    ) -> None:
        assert process.stdout is not None
        try:
            async for raw in process.stdout:
                self._deliver(raw, ready)
        except (OSError, ValueError) as exc:
            logger.debug("bridge output failed ({})", type(exc).__name__)
        finally:
            if not ready.done():
                ready.set_exception(
                    EngineError("the torrent engine stopped before startup")
                )
            elif (
                not self._closing and self._process is process and not ready.cancelled()
            ):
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
            if answer.ready
            else self._pending.pop(answer.id, None)
            if answer.id is not None
            else None
        )
        if waiting is not None and not waiting.done():
            waiting.set_result(answer)

    async def _drain(self, process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        async for raw in process.stderr:
            line = raw.decode(errors="replace").rstrip()
            logger.debug(
                "webtorrent: {}",
                line if SAFE_DIAGNOSTIC.fullmatch(line) else "[redacted diagnostic]",
            )

    async def _ask(
        self,
        operation: Literal["inspect", "stream", "stop"],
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
            raise EngineError("the torrent engine stopped") from None
        except TimeoutError:
            logger.error("bridge request {} ({}) timed out", number, operation)
            raise EngineError(
                f"the torrent engine did not answer within {timeout:.0f} seconds"
            ) from None
        finally:
            _ = self._pending.pop(number, None)
        if not answer.ok:
            logger.error("bridge request {} ({}) failed", number, operation)
            raise EngineError(answer.error or "the torrent engine failed")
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

    async def stream_url(self, link: str, index: int, *, timeout: float) -> str:
        """Serve an indexed torrent file as it downloads."""
        answer = await self._ask("stream", timeout=timeout, link=link, index=index)
        if answer.url is None:
            raise EngineError("the torrent engine gave no address")
        info_hash = answer.url.partition("/webtorrent/")[2].partition("/")[0]
        logger.info("streaming torrent {} file {}", info_hash[:HASH_PREFIX], index)
        return answer.url

    async def close(self) -> None:
        """Release resources held for playback."""
        async with self._start_lock:
            process = self._process
            if process is None:
                return
            self._closing = True
            try:
                if process.returncode is None and not self._tasks[0].done():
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
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                logger.debug("torrent bridge already exited")
            _ = await process.wait()
        for task in self._tasks:
            _ = task.cancel()
        _ = await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._owns_directory and self._directory is not None:
            try:
                shutil.rmtree(self._directory)
            except OSError as exc:
                logger.warning(
                    "could not remove torrent downloads ({})", type(exc).__name__
                )
            self._directory = None


__all__ = ["WebTorrentEngine", "find_module"]
