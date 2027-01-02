"""The websocket and REST client of one Straw Player node."""

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from http import HTTPStatus
from typing import cast, final

import aiohttp
from pydantic import SecretStr, ValidationError

from strawberry_cord.constants import (
    API_PREFIX,
    AUTHORIZATION,
    CLIENT_NAME,
    CLIENT_NAME_HEADER,
    MEDIA_TIMEOUT_SECONDS,
    READY_WAIT_SECONDS,
    RECONNECT_BACKOFF,
    REQUEST_TIMEOUT_SECONDS,
    RESUME_TIMEOUT_SECONDS,
    SESSION_ID,
    STILL_WIDTH,
    USER_ID,
)
from strawberry_cord.logs import get_logger
from strawberry_cord.models import (
    PLAYERS,
    SERVER_MESSAGE,
    ErrorBody,
    GuildMessage,
    Info,
    MediaInfo,
    Player,
    PlayerPatch,
    PlayerUpdate,
    PositionReply,
    ProbeRequest,
    Ready,
    SessionPatch,
    SkipRequest,
    Stats,
    StatsMessage,
    StillRequest,
    Wire,
)
from strawberry_cord.tracks import Media, locate

logger = get_logger("cord.client")

type Subscriber = Callable[[GuildMessage], None]
type ReadyListener = Callable[[Ready], None]


class PlayerError(RuntimeError):
    """The player refused a request, or could not be reached."""

    def __init__(
        self, message: str, status: int | None = None, reason: str = ""
    ) -> None:
        super().__init__(message)
        self.status: int | None = status
        self.reason: str = reason or message
        """What to tell a person: the player's own words, where it gave some."""


class NotConnected(PlayerError):
    """No session with the player is open (yet, or any more)."""


@final
class PlayerClient:
    """Connects, resumes after a lost socket, dispatches, and calls the REST API."""

    def __init__(
        self,
        http: aiohttp.ClientSession,
        base_url: str,
        password: SecretStr,
        *,
        resume_timeout: int = RESUME_TIMEOUT_SECONDS,
        backoff: tuple[float, ...] = RECONNECT_BACKOFF,
    ) -> None:
        self.base_url: str = base_url.rstrip("/")
        self.user_id: str | None = None
        """Whose session is open (or was, until `close`); None before the first."""
        self.session_id: str | None = None
        self.stats: Stats | None = None
        self.resumes: int = 0
        self._http = http
        self._password = password
        self._resume_timeout = resume_timeout
        self._backoff = backoff
        self._subscribers: dict[str, list[Subscriber]] = {}
        self._ready_listeners: list[ReadyListener] = []
        self._connected = asyncio.Event()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._closing = False

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def _headers(self) -> dict[str, str]:
        return {AUTHORIZATION: self._password.get_secret_value()}

    async def connect(self, user_id: str) -> Ready:
        """Open a session as Discord user `user_id`, wait for `ready` and keep the
        session resumable."""
        self._closing = False
        if user_id != self.user_id:
            self.user_id, self.session_id = user_id, None
        ready = await self._open_socket()
        self._reader = asyncio.create_task(self._read_forever(), name="cord")
        return ready

    async def close(self) -> None:
        """Close the socket; the player drops the session after its timeout."""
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

    def subscribe(self, guild_id: str, subscriber: Subscriber) -> Callable[[], None]:
        """Send `guild_id`'s updates and events to `subscriber`; returns the undo."""
        self._subscribers.setdefault(guild_id, []).append(subscriber)

        def unsubscribe() -> None:
            listeners = self._subscribers.get(guild_id, [])
            if subscriber in listeners:
                listeners.remove(subscriber)

        return unsubscribe

    def on_ready(self, listener: ReadyListener) -> Callable[[], None]:
        """Tell `listener` of every `ready` after the first (resumed or not)."""
        self._ready_listeners.append(listener)

        def remove() -> None:
            if listener in self._ready_listeners:
                self._ready_listeners.remove(listener)

        return remove

    async def _open_socket(self) -> Ready:
        headers = self._headers() | {
            USER_ID: self.user_id or "",
            CLIENT_NAME_HEADER: CLIENT_NAME,
        }
        if self.session_id is not None:
            headers[SESSION_ID] = self.session_id
        try:
            ws = await self._http.ws_connect(
                f"{self.base_url}{API_PREFIX}/websocket",
                headers=headers,
            )
        except aiohttp.WSServerHandshakeError as exc:
            raise PlayerError(
                f"the player refused the socket ({exc.status})", exc.status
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
        logger.info("player session {}", "resumed" if ready.resumed else "opened")
        self.session_id = ready.session_id
        await self._configure_resuming()
        self._connected.set()
        return ready

    async def _first_ready(self, ws: aiohttp.ClientWebSocketResponse) -> Ready:
        message = await ws.receive()
        if message.type is not aiohttp.WSMsgType.TEXT:
            raise PlayerError(
                f"the player closed the socket before ready ({message.type})"
            )
        parsed = SERVER_MESSAGE.validate_json(cast("str", message.data))
        if not isinstance(parsed, Ready):
            raise PlayerError(f"the player spoke before ready: {parsed.op}")
        return parsed

    async def _configure_resuming(self) -> None:
        body = SessionPatch(resuming=True, timeout=self._resume_timeout)
        _ = await self._request("PATCH", f"/sessions/{self.session_id}", body)

    async def _read_forever(self) -> None:
        failures = 0
        while not self._closing:
            ws = self._ws
            if ws is not None:
                await self._read(ws)
                self._connected.clear()
                if self._closing:
                    return
                logger.warning("the player socket closed; reconnecting")
            delay = self._backoff[min(failures, len(self._backoff) - 1)]
            await asyncio.sleep(delay)
            try:
                ready = await self._open_socket()
            except PlayerError as exc:
                failures += 1
                self._ws = None
                logger.warning("reconnecting to the player failed: {}", exc)
                continue
            failures = 0
            for listener in list(self._ready_listeners):
                listener(ready)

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

    def _dispatch(self, message: Ready | StatsMessage | GuildMessage) -> None:
        if isinstance(message, Ready):
            logger.warning("an unexpected ready on an open socket; ignored")
            return
        if isinstance(message, StatsMessage):
            self.stats = message
            return
        if not isinstance(message, PlayerUpdate):
            logger.debug("player event {} for guild {}", message.type, message.guild_id)
        for subscriber in list(self._subscribers.get(message.guild_id, [])):
            try:
                subscriber(message)
            except Exception:
                logger.exception("a subscriber of guild {} failed", message.guild_id)

    async def _session(self) -> str:
        """The open session's id, waiting a moment for a reconnect."""
        if not self._connected.is_set():
            try:
                _ = await asyncio.wait_for(self._connected.wait(), READY_WAIT_SECONDS)
            except TimeoutError:
                raise NotConnected("no session with the player is open") from None
        assert self.session_id is not None
        return self.session_id

    async def _request(
        self,
        method: str,
        path: str,
        body: Wire | None = None,
        *,
        params: Mapping[str, str] | None = None,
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
                params=params,
                timeout=aiohttp.ClientTimeout(total=patience),
            ) as reply:
                data = await reply.read()
                if reply.status == HTTPStatus.NOT_FOUND and method == "GET":
                    return None
                if not reply.ok:
                    raise _refusal(method, path, reply.status, data)
                return data
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            raise PlayerError(f"{method} {path.split('/')[-1]} failed: {exc}") from exc

    async def info(self) -> Info:
        data = await self._request("GET", "/info")
        if data is None:
            raise PlayerError("the player has no /v1/info", HTTPStatus.NOT_FOUND)
        return Info.model_validate_json(data)

    async def fetch_stats(self) -> Stats:
        data = await self._request("GET", "/stats")
        if data is None:
            raise PlayerError("the player has no /v1/stats", HTTPStatus.NOT_FOUND)
        return Stats.model_validate_json(data)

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

    async def players(self) -> tuple[Player, ...]:
        data = await self._request("GET", f"/sessions/{await self._session()}/players")
        return () if data is None else PLAYERS.validate_json(data)

    async def player(self, guild_id: str) -> Player | None:
        sid = await self._session()
        data = await self._request("GET", f"/sessions/{sid}/players/{guild_id}")
        return None if data is None else Player.model_validate_json(data)

    async def update_player(
        self, guild_id: str, patch: PlayerPatch, *, no_replace: bool = False
    ) -> Player:
        sid = await self._session()
        data = await self._request(
            "PATCH",
            f"/sessions/{sid}/players/{guild_id}",
            patch,
            params={"noReplace": "true" if no_replace else "false"},
        )
        return Player.model_validate_json(data or b"{}")

    async def destroy_player(self, guild_id: str) -> None:
        sid = await self._session()
        try:
            _ = await self._request("DELETE", f"/sessions/{sid}/players/{guild_id}")
        except PlayerError as exc:
            if exc.status != HTTPStatus.NOT_FOUND:
                raise

    async def skip(self, guild_id: str, seconds: float) -> float:
        sid = await self._session()
        data = await self._request(
            "POST",
            f"/sessions/{sid}/players/{guild_id}/skip",
            SkipRequest(seconds=seconds),
        )
        reply = PositionReply.model_validate_json(data or b"{}")
        return reply.position or 0.0

    async def refresh(self, guild_id: str) -> float | None:
        sid = await self._session()
        data = await self._request(
            "POST", f"/sessions/{sid}/players/{guild_id}/refresh"
        )
        return PositionReply.model_validate_json(data or b"{}").position

    async def preview(self, guild_id: str) -> bytes | None:
        """The last picture sent, as JPEG; None until there is one."""
        sid = await self._session()
        return await self._request("GET", f"/sessions/{sid}/players/{guild_id}/preview")


def _refusal(method: str, path: str, status: int, data: bytes) -> PlayerError:
    try:
        body = ErrorBody.model_validate_json(data)
        reason = body.message or body.error
    except ValidationError:
        reason = ""
    where = path.split("/")[-1]
    told = f"{method} {where}: {status} {reason}".rstrip()
    return PlayerError(told, status, reason)
