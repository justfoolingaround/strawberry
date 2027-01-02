"""The Straw Player process: started with a fresh token, watched, restarted."""

import asyncio
import contextlib
import os
import secrets
import shutil
import socket
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import TracebackType
from typing import cast, final

import aiohttp
from pydantic import SecretStr

from strawberry_cord.constants import (
    API_PREFIX,
    AUTHORIZATION,
    BINARY_ENV,
    BINARY_NAME,
    EVERY_FOLDER,
    HOST,
    INFO_POLL_SECONDS,
    INFO_WAIT_SECONDS,
    PLAYER_TOKEN_BYTES,
    PLAYER_TOKEN_ENV,
    RESTART_BACKOFF,
    STABLE_RUN_SECONDS,
    STOP_GRACE_SECONDS,
    SURVEY_ENV,
    TOKEN_ENVS,
)
from strawberry_cord.logs import get_logger
from strawberry_cord.models import NodeInfo

logger = get_logger("cord.process")


class PlayerUnavailable(RuntimeError):
    """The player binary is missing, or would not start and answer."""


def find_binary(configured: Path | None = None) -> Path:
    """The player binary: as configured, else `STRAW_PLAYER`, else on PATH."""
    if configured is not None:
        return configured.expanduser()
    named = os.environ.get(BINARY_ENV)
    if named:
        return Path(named).expanduser()
    found = shutil.which(BINARY_NAME)
    if found is None:
        raise PlayerUnavailable(
            f"{BINARY_NAME} was not found: give its path, set {BINARY_ENV}"
            + " or put it on PATH"
        )
    return Path(found)


def free_port() -> int:
    """A port nothing listens on now (the player binds it a moment later)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        address = cast("tuple[str, int]", probe.getsockname())
        return address[1]


@final
class PlayerProcess:
    """Runs `straw-player serve --port <p>` and keeps it running until `stop`."""

    def __init__(
        self,
        binary: Path | None = None,
        *,
        port: int | None = None,
        survey: Path | None = None,
        media_roots: Sequence[Path] = (EVERY_FOLDER,),
        backoff: tuple[float, ...] = RESTART_BACKOFF,
        info_wait: float = INFO_WAIT_SECONDS,
    ) -> None:
        self.binary: Path = find_binary(binary)
        self.port: int = port if port is not None else free_port()
        self.token: SecretStr = SecretStr(secrets.token_urlsafe(PLAYER_TOKEN_BYTES))
        self.info: NodeInfo | None = None
        self.restarts: int = 0
        self._survey = survey
        self._media_roots = tuple(media_roots)
        self._backoff = backoff
        self._info_wait = info_wait
        self._process: asyncio.subprocess.Process | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._forwarders: set[asyncio.Task[None]] = set()
        self._stopping = False
        self._restarted: list[Callable[[], None]] = []

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def on_restart(self, callback: Callable[[], None]) -> None:
        """Call `callback` after the player was restarted and answers again."""
        self._restarted.append(callback)

    async def start(self) -> NodeInfo:
        """Start the player and wait until `/v2/node` answers."""
        self._stopping = False
        info = await self._launch()
        self._watcher = asyncio.create_task(self._watch(), name="straw-player")
        return info

    async def restart(self) -> NodeInfo:
        """Stop the player and start it again on the same port and token, so it
        reads its survey anew. Its sessions are gone; `Playback` makes them again."""
        await self.stop()
        return await self.start()

    async def stop(self) -> None:
        """Stop the player (terminate, then kill after a grace period)."""
        self._stopping = True
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            _ = watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        await self._terminate()

    async def __aenter__(self) -> "PlayerProcess":
        _ = await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.stop()

    async def _launch(self) -> NodeInfo:
        environment = dict(os.environ)
        environment["NO_COLOR"] = "1"  # its lines go into our log
        for name in TOKEN_ENVS:  # the player never needs the user's token
            _ = environment.pop(name, None)
        if self._survey is not None and self._survey.is_file():
            environment[SURVEY_ENV] = str(self._survey)
        environment[PLAYER_TOKEN_ENV] = self.token.get_secret_value()
        logger.info("starting {} on port {}", self.binary.name, self.port)
        try:
            process = await asyncio.create_subprocess_exec(
                str(self.binary),
                "serve",
                "--port",
                str(self.port),
                "--until-stdin-closes",  # so it never outlives us, however we end
                "--drain-seconds",  # we stop it once we are done with it
                "0",
                *(f"--media-root={root}" for root in self._media_roots),
                env=environment,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,  # a terminal's Ctrl-C is ours to act on
            )
        except OSError as exc:
            raise PlayerUnavailable(
                f"could not start {self.binary.name}: {exc}"
            ) from exc
        self._process = process
        if process.stdout is not None:
            self._forward(process.stdout)
        try:
            self.info = await self._wait_for_info(process)
        except BaseException:
            await self._terminate()
            raise
        logger.info(
            "{} answers: protocol {}, build {}, device {}",
            self.binary.name,
            self.info.version,
            self.info.build or "unknown",
            self.info.device.model or "unknown",
        )
        return self.info

    def _forward(self, stream: asyncio.StreamReader) -> None:
        async def forward() -> None:
            while line := await stream.readline():
                logger.info("player: {}", line.decode(errors="replace").rstrip())

        task = asyncio.create_task(forward(), name="straw-player-output")
        self._forwarders.add(task)
        task.add_done_callback(self._forwarders.discard)

    async def _wait_for_info(self, process: asyncio.subprocess.Process) -> NodeInfo:
        url = f"{self.base_url}{API_PREFIX}/node"
        headers = {AUTHORIZATION: f"Bearer {self.token.get_secret_value()}"}
        deadline = time.monotonic() + self._info_wait
        async with aiohttp.ClientSession() as http:
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    raise PlayerUnavailable(
                        f"{self.binary.name} exited with code {process.returncode}"
                        + " before it answered"
                    )
                with contextlib.suppress(aiohttp.ClientError, OSError):
                    async with http.get(url, headers=headers) as reply:
                        if reply.ok:
                            return NodeInfo.model_validate(await reply.json())
                        raise PlayerUnavailable(
                            f"{self.binary.name} answered with {reply.status}:"
                            + " is it of another version?"
                        )
                await asyncio.sleep(INFO_POLL_SECONDS)
        raise PlayerUnavailable(
            f"{self.binary.name} did not answer within {self._info_wait:.0f}s"
        )

    async def _watch(self) -> None:
        """Restart the player whenever it exits, with a growing wait."""
        failures = 0
        while not self._stopping:
            process = self._process
            started = time.monotonic()
            if process is not None:
                code = await process.wait()
                if self._stopping:
                    return
                logger.error("{} exited with code {}", self.binary.name, code)
            if time.monotonic() - started >= STABLE_RUN_SECONDS:
                failures = 0
            delay = self._backoff[min(failures, len(self._backoff) - 1)]
            failures += 1
            logger.warning("restarting {} in {:.1f}s", self.binary.name, delay)
            await asyncio.sleep(delay)
            try:
                _ = await self._launch()
            except PlayerUnavailable as exc:
                logger.error("the player did not come back: {}", exc)
                self._process = None
                continue
            self.restarts += 1
            for callback in list(self._restarted):
                callback()

    async def _terminate(self) -> None:
        process, self._process = self._process, None
        if process is None or process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            _ = await asyncio.wait_for(process.wait(), STOP_GRACE_SECONDS)
        except TimeoutError:
            logger.warning("{} did not stop; killing it", self.binary.name)
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            _ = await process.wait()
