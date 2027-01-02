"""The local server: fetches for the player, with the right headers and Python's TLS."""

import asyncio
import base64
import hashlib
import hmac
import secrets
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import final
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from aiohttp.test_utils import unused_port
from yarl import URL

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.streamproxy.constants import (
    CHUNK_BYTES,
    CONNECT_SECONDS,
    FOLLOW_PATH,
    HOST,
    MP4_TYPE,
    PASSED_HEADERS,
    POLL_SECONDS,
    QUEUED_SEGMENTS,
    READ_SECONDS,
    SEGMENT_SUFFIX,
    SESSION_LIMIT,
    SHUTDOWN_SECONDS,
    SIGNATURE_BYTES,
    STALL_SECONDS,
    STREAM_TYPE,
)
from strawberry_remote.ext.streamproxy.follow import (
    Init,
    Piece,
    followable,
    next_segments,
)
from strawberry_remote.ext.streamproxy.playlist import (
    Numbering,
    SegmentFilter,
    is_playlist,
    rewrite,
)
from strawberry_remote.ext.streamproxy.settings import ProxySettings
from strawberry_remote.ext.streamproxy.timeline import Timeline

logger = get_logger("ext.streamproxy")


@dataclass
class Session:
    """One stream: the headers its server wants, and where its playlists stand."""

    ident: str
    headers: Mapping[str, str]
    segments: SegmentFilter | None = None
    numbering: dict[str, Numbering] = field(default_factory=dict)
    timeline: Timeline = field(default_factory=Timeline)
    """Of the stream last followed in this session (a new follow starts it over)."""


def _encode(address: str) -> str:
    return base64.urlsafe_b64encode(address.encode()).decode().rstrip("=")


def _decode(text: str) -> str:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()


@final
class ProxyServer:
    """Runs on its own thread, so a busy application loop never starves a player."""

    def __init__(self) -> None:
        self._key: bytes = secrets.token_bytes(32)
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock: threading.Lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._runner: web.AppRunner | None = None
        self._http: aiohttp.ClientSession | None = None
        self.port: int = 0
        self.settings: ProxySettings = ProxySettings()
        """Read afresh by every look at a playlist, so a change applies at once."""

    def start(self) -> None:
        """Begin serving (once); returns when the port is known."""
        with self._lock:
            if self._thread is not None:
                return
            ready = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(ready,), name="stream-proxy", daemon=True
            )
            self._thread.start()
        _ = ready.wait(timeout=CONNECT_SECONDS)

    def _run(self, ready: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        loop.run_until_complete(self._serve())
        ready.set()
        loop.run_forever()
        loop.run_until_complete(self._shutdown())
        left = asyncio.all_tasks(loop)
        for task in left:
            _ = task.cancel()
        _ = loop.run_until_complete(asyncio.gather(*left, return_exceptions=True))
        loop.close()

    async def _serve(self) -> None:
        timeout = aiohttp.ClientTimeout(
            total=None, connect=CONNECT_SECONDS, sock_read=READ_SECONDS
        )
        self._http = aiohttp.ClientSession(timeout=timeout, auto_decompress=True)
        app = web.Application()
        _ = app.router.add_get(
            f"/{FOLLOW_PATH}/{{session}}/{{signature}}/{{target}}", self._handle_follow
        )
        _ = app.router.add_get("/{session}/{signature}/{target}", self._handle)
        self._runner = web.AppRunner(
            app, access_log=None, shutdown_timeout=SHUTDOWN_SECONDS
        )
        await self._runner.setup()
        self.port = unused_port()
        await web.TCPSite(self._runner, HOST, self.port).start()
        logger.info("serving streams on port {}", self.port)

    async def _shutdown(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        if self._http is not None:
            await self._http.close()

    def stop(self) -> None:
        loop, thread = self._loop, self._thread
        if loop is not None:
            _ = loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=CONNECT_SECONDS)
        self._thread = None

    def open_session(
        self, headers: Mapping[str, str], segments: SegmentFilter | None
    ) -> Session:
        session = Session(secrets.token_hex(6), dict(headers), segments)
        with self._lock:
            self._sessions[session.ident] = session
            while len(self._sessions) > SESSION_LIMIT:
                _ = self._sessions.popitem(last=False)
        return session

    def address(self, session: Session, upstream: str, fallback: str = "") -> str:
        """The local address that stands for `upstream` within `session`."""
        target = _encode(upstream)
        signature = self._sign(session.ident, target)
        suffix = PurePosixPath(urlparse(upstream).path).suffix or fallback
        return f"http://{HOST}:{self.port}/{session.ident}/{signature}/{target}{suffix}"

    def follow_address(self, session: Session, upstream: str) -> str:
        """A local address serving the live playlist `upstream`'s segments as one
        stream, the way streamlink hands a live stream to a player."""
        target = _encode(upstream)
        signature = self._sign(session.ident, target)
        return (
            f"http://{HOST}:{self.port}/{FOLLOW_PATH}/{session.ident}/{signature}/"
            f"{target}{SEGMENT_SUFFIX}"
        )

    def captured_at(self, address: str, seconds: float) -> float | None:
        """When the moment `seconds` into the followed stream at local `address`
        was captured (Unix time); None for another address or when unknown."""
        parts = urlparse(address).path.strip("/").split("/")
        if len(parts) < 2 or parts[0] != FOLLOW_PATH:
            return None
        with self._lock:
            session = self._sessions.get(parts[1])
        return None if session is None else session.timeline.captured_at(seconds)

    def _sign(self, ident: str, target: str) -> str:
        digest = hmac.new(self._key, f"{ident}/{target}".encode(), hashlib.sha256)
        return digest.hexdigest()[: SIGNATURE_BYTES * 2]

    def _verified(self, request: web.Request) -> tuple[Session, str] | None:
        """The session and real address a local address stands for, if it is ours."""
        ident = request.match_info["session"]
        target, _, _ = request.match_info["target"].partition(".")
        with self._lock:
            session = self._sessions.get(ident)
        signed = hmac.compare_digest(
            self._sign(ident, target), request.match_info["signature"]
        )
        if session is None or not signed:
            return None
        try:
            return session, _decode(target)
        except ValueError:
            return None

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        found = self._verified(request)
        if found is None:
            return web.Response(status=404)
        return await self._relay(request, *found)

    async def _handle_follow(self, request: web.Request) -> web.StreamResponse:
        found = self._verified(request)
        if found is None:
            return web.Response(status=404)
        session, upstream = found
        logger.info("following {} for the player", urlparse(upstream).hostname)
        loop = asyncio.get_running_loop()
        asked = loop.time()
        queue = asyncio.Queue[Piece | None](QUEUED_SEGMENTS)
        timeline = session.timeline = Timeline()
        looking = asyncio.create_task(self._look(session, upstream, queue))
        out = web.StreamResponse()
        headed: Init | None = None
        try:
            while (piece := await queue.get()) is not None:
                if not out.prepared:
                    out.content_type = STREAM_TYPE if piece.init is None else MP4_TYPE
                    _ = await out.prepare(request)
                    logger.info(
                        "the first segment went out {:.1f}s after the player asked",
                        loop.time() - asked,
                    )
                if piece.init is not None and piece.init != headed:
                    if headed is not None:
                        logger.info("a followed stream's init section changed")
                    if not await self._send(
                        session, piece.init.address, out, piece.init.span
                    ):
                        continue
                    headed = piece.init
                timeline.add(piece.seconds, piece.captured)
                if not await self._send(session, piece.address, out):
                    timeline.take_back(piece.seconds)
        except ConnectionResetError:
            logger.info("the player stopped reading a followed stream")
        finally:
            _ = looking.cancel()
        if not out.prepared:
            logger.warning("nothing could be sent for a followed stream")
            return web.Response(status=web.HTTPBadGateway.status_code)
        return out

    async def _look(
        self, session: Session, upstream: str, queue: asyncio.Queue[Piece | None]
    ) -> None:
        """Queue the playlist's new segments until it ends or fails, then the end
        (whatever stops it): a player is never left waiting."""
        try:
            await self._reload(session, upstream, queue)
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("stopped following a playlist ({})", type(exc).__name__)
        except Exception:
            logger.exception("following a playlist failed")
        await queue.put(None)

    async def _reload(
        self, session: Session, upstream: str, queue: asyncio.Queue[Piece | None]
    ) -> None:
        """Reload the playlist on a steady clock, as streamlink does, queueing what
        is new: a reload never waits for a segment to finish arriving."""
        loop = asyncio.get_running_loop()
        newest: int | None = None
        held_since: float | None = None
        last_news = loop.time()
        while True:
            began = loop.time()
            text = await self._again(session, upstream)
            if text is None:
                return
            if not followable(text):
                logger.warning(
                    "a variant list cannot be followed; it lists no segments"
                )
                return
            look = next_segments(
                text,
                upstream,
                newest,
                segments=session.segments,
                edge=self.settings.live_delay,
            )
            if look.held and held_since is None:
                logger.info("every listed segment is cut; waiting the break out")
                held_since = began
            elif not look.held and held_since is not None:
                logger.info(
                    "segments are wanted again after {:.0f}s", began - held_since
                )
                held_since = None
            if (
                held_since is not None
                and began - held_since >= self.settings.ad_break_wait
            ):
                look = next_segments(
                    text, upstream, newest, segments=None, edge=self.settings.live_delay
                )
            for piece in look.fresh:
                await queue.put(piece)
            newest = look.newest
            if look.ended:
                logger.info("a followed stream ended")
                return
            if look.fresh or held_since is not None:
                last_news = began
            elif began - last_news >= STALL_SECONDS:
                logger.warning(
                    "a followed playlist offered nothing new for {:.0f}s "
                    + "({} segments listed); giving up",
                    began - last_news,
                    look.listed,
                )
                return
            await asyncio.sleep(max(0.0, began + look.reload - loop.time()))

    async def _send(
        self,
        session: Session,
        address: str,
        out: web.StreamResponse,
        span: str | None = None,
    ) -> bool:
        """One segment (or `span` of it), written on as it arrives, one still being
        made included; False when the server would not give it."""
        assert self._http is not None
        headers = dict(session.headers)
        if span is not None:
            headers["Range"] = span
        try:
            async with self._http.get(
                URL(address, encoded=True), headers=headers
            ) as reply:
                if reply.status >= web.HTTPBadRequest.status_code:
                    logger.warning(
                        "{} answered {} for a segment; going on without it",
                        urlparse(address).hostname,
                        reply.status,
                    )
                    return False
                async for chunk in reply.content.iter_chunked(CHUNK_BYTES):
                    await out.write(chunk)
                return True
        except ConnectionResetError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning(
                "a segment could not be fetched ({}); going on without it",
                type(exc).__name__,
            )
            return False

    async def _relay(
        self, request: web.Request, session: Session, upstream: str
    ) -> web.StreamResponse:
        assert self._http is not None
        headers = dict(session.headers)
        if "Range" in request.headers:
            headers["Range"] = request.headers["Range"]
        try:
            async with self._http.get(
                URL(upstream, encoded=True), headers=headers
            ) as reply:
                if reply.status >= web.HTTPBadRequest.status_code:
                    logger.warning(
                        "{} answered {}",
                        urlparse(upstream).hostname,
                        reply.status,
                    )
                    return web.Response(status=reply.status)
                first = await reply.content.read(CHUNK_BYTES)
                if is_playlist(first):
                    body = first + await reply.read()
                    return await self._playlist(session, upstream, body.decode())
                return await self._pass_on(request, reply, first)
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("could not fetch for the player: {}", type(exc).__name__)
            return web.Response(status=502)

    async def _pass_on(
        self, request: web.Request, reply: aiohttp.ClientResponse, first: bytes
    ) -> web.StreamResponse:
        out = web.StreamResponse(status=reply.status)
        for name in PASSED_HEADERS:
            if name in reply.headers:
                out.headers[name] = reply.headers[name]
        _ = await out.prepare(request)
        try:
            await out.write(first)
            async for chunk in reply.content.iter_chunked(CHUNK_BYTES):
                await out.write(chunk)
            _ = await out.write_eof()
        except ConnectionResetError:
            # ffmpeg hangs up mid-answer whenever it seeks or closes
            logger.debug("the player hung up mid-answer")
        return out

    async def _playlist(
        self, session: Session, upstream: str, text: str
    ) -> web.Response:
        """The playlist, local and filtered; one filtered to nothing is waited out."""
        numbering = session.numbering.setdefault(upstream, Numbering())
        waited = 0.0
        while True:
            done = rewrite(
                text,
                upstream,
                lambda a, f: self.address(session, a, f),
                numbering,
                segments=session.segments,
            )
            if done.kept or not done.dropped:
                break
            if waited >= self.settings.ad_break_wait:
                logger.warning(
                    "a playlist stayed empty for {}s; passing it whole", waited
                )
                done = rewrite(
                    text,
                    upstream,
                    lambda a, f: self.address(session, a, f),
                    numbering,
                    keep_all=True,
                )
                break
            logger.info(
                "every segment was filtered out ({}); asking again", done.dropped
            )
            await asyncio.sleep(POLL_SECONDS)
            waited += POLL_SECONDS
            text = await self._again(session, upstream) or text
        return web.Response(
            text=done.text, content_type="application/vnd.apple.mpegurl"
        )

    async def _again(self, session: Session, upstream: str) -> str | None:
        assert self._http is not None
        try:
            async with self._http.get(
                URL(upstream, encoded=True), headers=dict(session.headers)
            ) as reply:
                if reply.status < web.HTTPBadRequest.status_code:
                    return await reply.text()
                logger.warning(
                    "{} answered {} for a playlist",
                    urlparse(upstream).hostname,
                    reply.status,
                )
                return None
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("a playlist could not be fetched ({})", type(exc).__name__)
            return None
