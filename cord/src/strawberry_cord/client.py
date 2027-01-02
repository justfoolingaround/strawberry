"""The websocket and REST client of one Straw Player node."""

import asyncio
import contextlib
import secrets
import ssl
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import cast, final

import aiohttp
from pydantic import SecretStr, ValidationError

from strawberry_cord.constants import (
    API_PREFIX,
    AUTHORIZATION,
    HOLD_SECONDS,
    MEDIA_TIMEOUT_SECONDS,
    PROTOCOL_VERSION,
    READY_WAIT_SECONDS,
    RECONNECT_BACKOFF,
    REPLACED_CLOSE_CODE,
    REQUEST_TIMEOUT_SECONDS,
    SESSION_ID_BYTES,
    STILL_WIDTH,
    UNREACHABLE_SECONDS,
)
from strawberry_cord.logs import get_logger
from strawberry_cord.models import (
    SERVER_MESSAGE,
    SESSIONS,
    Draining,
    ErrorBody,
    MediaInfo,
    NodeInfo,
    PositionReply,
    ProbeRequest,
    Ready,
    ServerMessage,
    Session,
    SessionMessage,
    SessionPatch,
    SessionUpdate,
    SkipRequest,
    Stats,
    StatsMessage,
    StillRequest,
    Wire,
)
from strawberry_cord.tracks import Media, locate

logger = get_logger("cord.client")

type Subscriber = Callable[[SessionMessage], None]
type ReadyListener = Callable[[Ready], None]
type GoneListener = Callable[[str], None]


class PlayerError(RuntimeError):
    """The player refused a request, or could not be reached."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        reason: str = "",
        code: str = "",
    ) -> None:
        super().__init__(message)
        self.status: int | None = status
        self.reason: str = reason or message
        """What to tell a person: the player's own words, where it gave some."""
        self.code: str = code
        """What the player calls it (`no_capacity`, `limit_reached`, ...)."""


class NotConnected(PlayerError):
    """There is no connection to the player (yet, or just now)."""


@final
class PlayerClient:
    """Our one connection to a player and the REST API beside it. A lost connection
    is made again; `on_ready` tells what the player still had."""

    def __init__(
        self,
        http: aiohttp.ClientSession,
        base_url: str,
        token: SecretStr,
        *,
        tls: ssl.SSLContext | None = None,
        hold: int = HOLD_SECONDS,
        backoff: tuple[float, ...] = RECONNECT_BACKOFF,
        patience: float = UNREACHABLE_SECONDS,
    ) -> None:
        """`hold`: how long the player plays on without us. After `patience` seconds
        without it, `on_gone` listeners hear of it (we go on trying)."""
        self.base_url: str = base_url.rstrip("/")
        self.stats: Stats | None = None
        self.resumes: int = 0
        self.lost_at: float = time.monotonic()
        """When the connection was last lost (monotonic)."""
        self._http = http
        self._token = token
        self._tls: ssl.SSLContext | bool = True if tls is None else tls
        self._hold = hold
        self._backoff = backoff
        self._patience = patience
        self._subscribers: dict[str, Subscriber] = {}
        self._ready_listeners: list[ReadyListener] = []
        self._gone_listeners: list[GoneListener] = []
        self._connected = asyncio.Event()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._tidying: set[asyncio.Task[None]] = set()
        self._closing = False

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def open(self) -> bool:
        """Whether `connect` has been called (and `close` not since)."""
        return self._reader is not None and not self._reader.done()

    def _headers(self) -> dict[str, str]:
        return {AUTHORIZATION: f"Bearer {self._token.get_secret_value()}"}

    async def connect(self) -> Ready:
        """Connect, and stay connected until `close`."""
        self._closing = False
        ready = await self._open_socket()
        self._reader = asyncio.create_task(self._read_forever(), name="cord")
        return ready

    async def close(self) -> None:
        """Close the socket; what still plays ends when its hold is over."""
        self._closing = True
        self._connected.clear()
        reader, self._reader = self._reader, None
        if reader is not None:
            _ = reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        ws, self._ws = self._ws, None
        if ws is not None:
            _ = await ws.close()

    def subscribe(self, session_id: str, subscriber: Subscriber) -> Callable[[], None]:
        """Send a session's updates and events to `subscriber`; returns the undo."""
        self._subscribers[session_id] = subscriber

        def unsubscribe() -> None:
            _ = self._subscribers.pop(session_id, None)

        return unsubscribe

    def on_ready(self, listener: ReadyListener) -> Callable[[], None]:
        """Tell `listener` of every `ready` after the first."""
        return _added(self._ready_listeners, listener)

    def on_gone(self, listener: GoneListener) -> Callable[[], None]:
        """Tell `listener` why, if the player stays away or is another's now."""
        return _added(self._gone_listeners, listener)

    async def _open_socket(self) -> Ready:
        try:
            ws = await self._http.ws_connect(
                f"{self.base_url}{API_PREFIX}/events",
                headers=self._headers(),
                params={"hold": str(self._hold)},
                ssl=self._tls,
            )
        except aiohttp.WSServerHandshakeError as exc:
            raise PlayerError(
                f"the player refused the connection ({exc.status})", exc.status
            ) from exc
        except (aiohttp.ClientError, OSError) as exc:
            raise PlayerError(f"could not reach the player: {exc}") from exc
        try:
            ready = await asyncio.wait_for(self._first_ready(ws), READY_WAIT_SECONDS)
        except BaseException:
            _ = await ws.close()
            raise
        self._ws = ws
        if ready.resumed:
            self.resumes += 1
        logger.info(
            "connected to the player ({} sessions of ours, nothing missed: {})",
            len(ready.sessions),
            ready.resumed,
        )
        self._connected.set()
        self._end_strays(ready)
        return ready

    def _end_strays(self, ready: Ready) -> None:
        """End sessions nobody here knows: an earlier run of this program left them."""
        for session in ready.sessions:
            if session.id in self._subscribers:
                continue
            logger.info("ending a session left from before")
            task = asyncio.create_task(self._end_quietly(session.id))
            self._tidying.add(task)
            task.add_done_callback(self._tidying.discard)

    async def _end_quietly(self, session_id: str) -> None:
        with contextlib.suppress(PlayerError):
            await self.end(session_id)

    async def _first_ready(self, ws: aiohttp.ClientWebSocketResponse) -> Ready:
        message = await ws.receive()
        if message.type is not aiohttp.WSMsgType.TEXT:
            raise PlayerError(
                f"the player closed the socket before ready ({message.type})"
            )
        parsed = SERVER_MESSAGE.validate_json(cast("str", message.data))
        if not isinstance(parsed, Ready):
            raise PlayerError(f"the player spoke before ready: {parsed.op}")
        if parsed.version != PROTOCOL_VERSION:
            raise PlayerError(
                f"the player speaks protocol {parsed.version}, not {PROTOCOL_VERSION}"
            )
        return parsed

    async def _read_forever(self) -> None:
        failures, told = 0, False
        while not self._closing:
            ws = self._ws
            if ws is not None:
                await self._read(ws)
                self._connected.clear()
                self._ws, self.lost_at = None, time.monotonic()
                if self._closing:
                    return
                if ws.close_code == REPLACED_CLOSE_CODE:
                    logger.error("another program uses the player with our token")
                    self._gone("another program took over the player")
                    return
                logger.warning("the connection to the player closed; reconnecting")
            await asyncio.sleep(self._backoff[min(failures, len(self._backoff) - 1)])
            try:
                ready = await self._open_socket()
            except PlayerError as exc:
                failures += 1
                logger.warning("reconnecting to the player failed: {}", exc)
                away = time.monotonic() - self.lost_at
                if away >= self._patience and not told:
                    told = True
                    self._gone("the player does not answer any more")
                continue
            failures, told = 0, False
            for listener in list(self._ready_listeners):
                listener(ready)

    def _gone(self, why: str) -> None:
        for listener in list(self._gone_listeners):
            listener(why)

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for message in ws:
            if message.type is not aiohttp.WSMsgType.TEXT:
                continue
            try:
                parsed = SERVER_MESSAGE.validate_json(cast("str", message.data))
            except ValidationError as exc:
                logger.warning(
                    "a message from the player did not parse: {}",
                    exc.errors()[0]["msg"],
                )
                continue
            self._dispatch(parsed)

    def _dispatch(self, message: ServerMessage) -> None:
        match message:
            case Ready():
                logger.warning("an unexpected ready on an open connection; ignored")
            case StatsMessage():
                self.stats = message
            case Draining(left_ms=left):
                logger.warning("the player stops in {:.0f} s", left / 1000)
            case SessionUpdate():
                self._tell(message)
            case _:
                logger.debug("player event {}", message.type)
                self._tell(message)

    def _tell(self, message: SessionMessage) -> None:
        subscriber = self._subscribers.get(message.session_id)
        if subscriber is None:
            return
        try:
            subscriber(message)
        except Exception:
            logger.exception("a session's subscriber failed")

    async def _ready(self) -> None:
        """Wait a moment for a reconnect, if the connection is down."""
        if self._connected.is_set():
            return
        try:
            _ = await asyncio.wait_for(self._connected.wait(), READY_WAIT_SECONDS)
        except TimeoutError:
            raise NotConnected("the player cannot be reached now") from None

    async def _request(
        self,
        method: str,
        path: str,
        body: Wire | None = None,
        *,
        patience: float = REQUEST_TIMEOUT_SECONDS,
    ) -> bytes | None:
        """One REST call; the reply's body, or None for 404 on a GET."""
        url = f"{self.base_url}{API_PREFIX}{path}"
        try:
            async with self._http.request(
                method,
                url,
                headers=self._headers(),
                json=None if body is None else body.wire(),
                ssl=self._tls,
                timeout=aiohttp.ClientTimeout(total=patience),
            ) as reply:
                data = await reply.read()
                if reply.status == HTTPStatus.NOT_FOUND and method == "GET":
                    return None
                if not reply.ok:
                    raise _refusal(method, path, reply.status, data)
                return data
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            raise PlayerError(f"{method} {path.split('/')[1]} failed: {exc}") from exc

    async def node(self) -> NodeInfo:
        data = await self._request("GET", "/node")
        if data is None:
            raise PlayerError(
                "no player of this version is there", HTTPStatus.NOT_FOUND
            )
        return NodeInfo.model_validate_json(data)

    async def fetch_stats(self) -> Stats:
        data = await self._request("GET", "/stats")
        return Stats() if data is None else Stats.model_validate_json(data)

    async def probe(self, item: Media) -> MediaInfo:
        """What is in `item`'s file or address. Needs no session."""
        body = ProbeRequest(url=locate(item.url), headers=item.headers)
        data = await self._request(
            "POST", "/probe", body, patience=MEDIA_TIMEOUT_SECONDS
        )
        return MediaInfo.model_validate_json(data or b"{}")

    async def still(
        self, item: Media, at: float = 0.0, *, width: int = STILL_WIDTH
    ) -> bytes | None:
        """A JPEG of `item` at `at` seconds; None if it has no picture."""
        body = StillRequest(
            url=locate(item.url), headers=item.headers, at=at, max_width=width
        )
        try:
            return await self._request(
                "POST", "/still", body, patience=MEDIA_TIMEOUT_SECONDS
            )
        except PlayerError as exc:
            if exc.status == HTTPStatus.NOT_FOUND:
                return None
            raise

    async def sessions(self) -> tuple[Session, ...]:
        data = await self._request("GET", "/sessions")
        return () if data is None else SESSIONS.validate_json(data)

    async def session(self, session_id: str) -> Session | None:
        data = await self._request("GET", f"/sessions/{session_id}")
        return None if data is None else Session.model_validate_json(data)

    async def create(self, session_id: str, patch: SessionPatch) -> Session:
        """Start a session under an id of our making (see `new_session_id`)."""
        await self._ready()
        data = await self._request("PUT", f"/sessions/{session_id}", patch)
        return Session.model_validate_json(data or b"{}")

    async def update(self, session_id: str, patch: SessionPatch) -> Session:
        await self._ready()
        data = await self._request("PATCH", f"/sessions/{session_id}", patch)
        return Session.model_validate_json(data or b"{}")

    async def end(self, session_id: str) -> None:
        """End a session; one that is gone already is fine."""
        _ = await self._request("DELETE", f"/sessions/{session_id}")

    async def skip(self, session_id: str, seconds: float) -> float:
        await self._ready()
        path = f"/sessions/{session_id}/skip"
        data = await self._request("POST", path, SkipRequest(seconds=seconds))
        reply = PositionReply.model_validate_json(data or b"{}")
        return reply.position or 0.0

    async def refresh(self, session_id: str) -> float | None:
        await self._ready()
        data = await self._request("POST", f"/sessions/{session_id}/refresh")
        return PositionReply.model_validate_json(data or b"{}").position

    async def preview(self, session_id: str) -> bytes | None:
        """The last picture sent, as JPEG; None until there is one."""
        return await self._request("GET", f"/sessions/{session_id}/preview")


def new_session_id() -> str:
    return secrets.token_hex(SESSION_ID_BYTES)


def _added[T](listeners: list[T], listener: T) -> Callable[[], None]:
    """Append `listener`; returns how to take it out again."""
    listeners.append(listener)

    def remove() -> None:
        if listener in listeners:
            listeners.remove(listener)

    return remove


def _refusal(method: str, path: str, status: int, data: bytes) -> PlayerError:
    try:
        body = ErrorBody.model_validate_json(data)
        reason, code = body.message or body.code, body.code
    except ValidationError:
        reason = code = ""
    where = path.split("/")[1]
    told = f"{method} {where}: {status} {reason}".rstrip()
    return PlayerError(told, status, reason, code)
