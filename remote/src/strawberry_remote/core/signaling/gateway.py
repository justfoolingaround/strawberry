import asyncio
import base64
import contextlib
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from http import HTTPStatus
from typing import Annotated, cast

import aiohttp
from tenacity import AsyncRetrying, RetryError, wait_exponential

from strawberry_remote.common.logs import Log, get_logger
from strawberry_remote.common.net.websocket import JsonMessage, SocketReader, WebSocket
from strawberry_remote.core.signaling.constants import (
    BOT_TOKEN_PREFIX,
    FATAL_CLOSE_CODES,
    INVALID_SESSION_DELAY,
    RECONNECT_CLOSE_CODE,
    RECONNECT_DELAY,
    RECONNECT_DELAY_MAX,
    RESPONSE_POLL_SECONDS,
    SEND_WAIT_SECONDS,
    SESSION_ENDED_CLOSE_CODES,
    SOCKET_CLOSE_TIMEOUT_SECONDS,
    STREAM_CREATE_ATTEMPTS,
    STREAM_CREATE_WAIT_SECONDS,
    STREAM_DELETE_WAIT_SECONDS,
    VOICE_CAPABILITIES,
)
from strawberry_remote.core.signaling.gateway_types import (
    DiscordGatewayOPCodes,
    GatewayEvent,
    GatewayInfo,
    HelloData,
    IdentifyData,
    OutgoingFrame,
    ReadyData,
    ResumeData,
    StreamCreateData,
    StreamCreateRequest,
    StreamKeyData,
    StreamServerUpdateData,
    StreamSetPausedData,
    VoiceRegion,
    VoiceStateUpdateData,
    payload_of,
)
from strawberry_remote.core.signaling.voice import (
    StreamServer,
    VoiceConnection,
    VoiceServer,
    VoiceState,
)
from strawberry_remote.core.transport import (
    StreamConnection,
    VoiceChannelConnection,
    create_stream_connection,
    create_voice_connection,
)

logger = get_logger("gateway")


def _failure_was_delivered(task: asyncio.Task[None]) -> None:
    """The handler reports why it ended to whoever is waiting on the gateway;
    reading it here keeps asyncio from logging it a second time as lost."""
    if not task.cancelled():
        _ = task.exception()


def _abandoned[T](future: asyncio.Future[T]) -> None:
    """A wait given up on: reading how it ended keeps asyncio from reporting the
    cancellation as a lost error."""
    if not future.cancelled():
        _ = future.exception()


class InvalidToken(ValueError):
    """The token is not shaped like a Discord user token."""


def user_id_of(token: str) -> str:
    """The user id a Discord user token starts with (its first part, in base64)."""
    first, separator, _ = token.partition(".")
    try:
        user_id = base64.b64decode(first + "===").decode("utf-8")
    except ValueError:
        user_id = ""
    if not separator or not user_id.isdigit():
        raise InvalidToken(
            "that is not a Discord user token: it should be three parts joined by "
            + "dots, the first of which is your user id"
        )
    return user_id


class StreamUnavailable(ConnectionError):
    """Discord did not set up the Go Live stream that was asked for."""


class GatewayClosed(ConnectionError):
    """The gateway connection ended and will not be re-established."""

    def __init__(self, code: int | None):
        super().__init__(f"gateway closed (code {code})")
        self.code: int | None = code


class SessionLost(ConnectionError):
    """The gateway session could not be resumed; its state is gone."""


class DiscordVoicePool:
    def __init__(self) -> None:
        self._states: dict[str, VoiceState] = {}
        self._connection: dict[str, VoiceConnection] = {}

        self._futures: dict[str, asyncio.Future[VoiceConnection]] = {}

    def _get_identifier(self, channel_id: str, guild_id: str | None) -> str:
        if guild_id is None:
            return f"private::{channel_id}"

        return f"guild::{guild_id}:{channel_id}"

    def create_future_for_connection(
        self, channel_id: str, guild_id: str | None
    ) -> asyncio.Future[VoiceConnection]:
        future: asyncio.Future[VoiceConnection] = asyncio.Future()
        self._futures[self._get_identifier(channel_id, guild_id)] = future
        return future

    def update_connection(self, server: VoiceServer) -> None:
        for ident, state in self._states.items():
            if state.guild_id == server.guild_id and (
                server.channel_id is None or server.channel_id == state.channel_id
            ):
                conn = VoiceConnection(state=state, server=server)
                future = self._futures.get(ident)
                if future is not None and not future.done():
                    future.set_result(conn)

                self._connection[ident] = conn

    def update_state(self, state: VoiceState) -> None:
        if state.channel_id is None:
            self._states = {
                ident: s
                for ident, s in self._states.items()
                if s.user_id != state.user_id
            }
            return
        identifier = self._get_identifier(state.channel_id, state.guild_id)
        self._states[identifier] = state


GatewayPayload = GatewayEvent


class _Waiter:
    """One pending subscription to a gateway dispatch type."""

    __slots__: tuple[str, ...] = ("event_type", "future")

    def __init__(self, event_type: str, loop: asyncio.AbstractEventLoop) -> None:
        self.event_type: str = event_type
        self.future: asyncio.Future[GatewayPayload] = loop.create_future()


class DiscordGateway:
    DISCORD_API_ENDPOINT: str = "https://discord.com/api/v9"

    GATEWAY_VERSION: int = 9

    def __init__(
        self,
        ws: WebSocket,
        user_id: str,
        *,
        identify: IdentifyData | None = None,
        connect: Callable[[str], Awaitable[WebSocket]] | None = None,
        url: str | None = None,
    ) -> None:
        """`identify` is the IDENTIFY payload."""
        self.logger: Log = get_logger("gateway")
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

        self.sequence: Annotated[
            int | None,
            "sequence number of the last dispatch",
        ] = None
        self.session_id: str | None = None
        self.resume_url: str | None = None

        self.user_id: str = user_id
        self._conn_pool: DiscordVoicePool = DiscordVoicePool()
        self.pending_joins: dict[str, asyncio.Future[VoiceConnection]] = {}
        self.ws: WebSocket = ws

        self._identify: IdentifyData | None = identify
        self._connect: Callable[[str], Awaitable[WebSocket]] | None = connect
        self._url: str | None = url
        self._resuming: bool = False
        self._fresh_session: bool = False
        self._closing: bool = False
        self.reconnects: Annotated[int, "connections made after the first one"] = 0

        self._waiters: list[_Waiter] = []

        self.latency: float = 0
        self.last_heartbeat_sent: float = 0
        self._acked: bool = True
        self._heartbeat_task: asyncio.Task[None] | None = None

        self._connected: asyncio.Event = asyncio.Event()
        if identify is None:
            self._connected.set()

        self._ready_data: asyncio.Future[ReadyData] = self.loop.create_future()
        self.ws_handler_task: asyncio.Task[None] = self.loop.create_task(
            self.handle_incoming()
        )
        self.ws_handler_task.add_done_callback(_failure_was_delivered)

    def wait_for(self, event_type: str) -> "asyncio.Future[GatewayPayload]":
        """Subscribe to the next dispatch of `event_type`."""
        waiter = _Waiter(event_type, self.loop)
        self._waiters.append(waiter)
        return waiter.future

    def _resolve_waiters(self, event_type: str, payload: GatewayPayload) -> None:
        """Deliver `payload` to whoever is waiting for `event_type`."""
        remaining: list[_Waiter] = []
        for waiter in self._waiters:
            if waiter.event_type == event_type and not waiter.future.done():
                waiter.future.set_result(payload)
            elif not waiter.future.done():
                remaining.append(waiter)
        self._waiters = remaining

    def _cancel_waiters(self, reason: BaseException) -> None:
        """Fail every pending subscription rather than leaving it hanging."""
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.set_exception(reason)
        self._waiters.clear()

    async def fetch_ready_state(self) -> ReadyData:
        return await self._ready_data

    async def _request[T](
        self, payloads: list[OutgoingFrame], response: asyncio.Future[T]
    ) -> T:
        """Send `payloads` and wait for `response`, re-sending after a reconnect."""
        generation = self.reconnects
        await self._send_all(payloads)
        while not response.done():
            _ = await asyncio.wait({response}, timeout=RESPONSE_POLL_SECONDS)
            if self.reconnects != generation and not response.done():
                generation = self.reconnects
                await self._send_all(payloads)
        return response.result()

    async def _send_all(self, payloads: list[OutgoingFrame]) -> None:
        for payload in payloads:
            await self._send(payload)

    async def _send(self, payload: OutgoingFrame) -> None:
        """Send on the current socket, waiting out a reconnect in progress."""
        if self._closing:
            raise GatewayClosed(self.ws.close_code)
        _ = await asyncio.wait_for(self._connected.wait(), SEND_WAIT_SECONDS)
        await self.ws.send_json(payload)

    async def join_voice_channel(
        self,
        session: aiohttp.ClientSession,
        channel_id: str,
        guild_id: str | None = None,
        region: str | None = None,
        *,
        self_deaf: bool = True,
    ) -> VoiceConnection:
        """Join a voice channel."""
        del session
        future = self._conn_pool.create_future_for_connection(channel_id, guild_id)
        data: VoiceStateUpdateData = {
            "guild_id": guild_id,
            "channel_id": channel_id,
            "self_mute": False,
            "self_deaf": self_deaf,
            "self_video": False,
            "preferred_region": region or None,
        }
        return await self._request(
            [{"op": DiscordGatewayOPCodes.VOICE_STATE_UPDATE, "d": data}],
            future,
        )

    async def leave_voice_channel(self, guild_id: str | None = None) -> None:
        """Leave whatever voice channel this session is in."""
        data: VoiceStateUpdateData = {
            "guild_id": guild_id,
            "channel_id": None,
            "self_mute": False,
            "self_deaf": True,
            "self_video": False,
        }
        await self._send({"op": DiscordGatewayOPCodes.VOICE_STATE_UPDATE, "d": data})

    async def heartbeat(self, interval: float) -> None:
        """Heartbeat until the socket is gone."""
        self._acked = True
        await asyncio.sleep(interval / 1000 * random.random())
        while not self.ws.closed:
            if not self._acked:
                self.logger.warning("no heartbeat ACK; the connection is a zombie")
                await self._drop_socket(RECONNECT_CLOSE_CODE)
                return
            self._acked = False
            await self.ws.send_json(
                {"op": DiscordGatewayOPCodes.HEARTBEAT, "d": self.sequence}
            )
            self.last_heartbeat_sent = self.loop.time()
            await asyncio.sleep(interval / 1000)

    async def _drop_socket(self, code: int) -> None:
        """Close the socket without waiting on a peer that may be gone."""
        with contextlib.suppress(Exception):
            _ = await asyncio.wait_for(
                self.ws.close(code=code), SOCKET_CLOSE_TIMEOUT_SECONDS
            )

    def _stop_heartbeat(self) -> None:
        if self._heartbeat_task is not None:
            _ = self._heartbeat_task.cancel()
            self._heartbeat_task = None

    async def handle_incoming(self) -> None:
        """Supervisor: read the socket; when it ends, reconnect or give up."""
        try:
            while not self._closing:
                reader = SocketReader(self.ws)
                await self._handle_until_closed(reader)
                self._stop_heartbeat()
                self._connected.clear()
                code = (
                    reader.close_code
                    if reader.close_code is not None
                    else self.ws.close_code
                )
                if self._closing:
                    break
                if code in FATAL_CLOSE_CODES:
                    self.logger.critical(
                        "gateway closed with fatal code {}: the client cannot connect",
                        code,
                    )
                if self._connect is None or code in FATAL_CLOSE_CODES:
                    raise GatewayClosed(code)

                resumable = (
                    self.session_id is not None
                    and not self._fresh_session
                    and code not in SESSION_ENDED_CLOSE_CODES
                )
                if not resumable:
                    self._lose_session()
                self.logger.info(
                    "gateway closed (code {}); {}",
                    code,
                    "resuming" if resumable else "starting a new session",
                )
                await self._reconnect(resume=resumable)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._cancel_waiters(exc)
            if not self._ready_data.done():
                self._ready_data.set_exception(exc)
            raise
        finally:
            self._stop_heartbeat()

    async def _handle_until_closed(self, reader: SocketReader) -> None:
        """Handle each message as it arrives, until the socket ends or fails."""
        try:
            async for message in reader.messages():
                try:
                    await self._handle_message(message)
                except Exception:
                    self.logger.exception("Error handling gateway message")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger.warning("gateway read failed: {!r}", exc)

    def _lose_session(self) -> None:
        """The server no longer has our session: forget it, fail what waits."""
        self.session_id = None
        self.sequence = None
        self._fresh_session = False
        self._cancel_waiters(SessionLost("gateway session lost"))
        if self._ready_data.done():
            self._ready_data = self.loop.create_future()

    async def _reconnect(self, *, resume: bool) -> None:
        if self._closing:
            return
        retrying = AsyncRetrying(
            wait=wait_exponential(multiplier=RECONNECT_DELAY, max=RECONNECT_DELAY_MAX),
            stop=lambda _: self._closing,
            before_sleep=lambda state: self.logger.warning(
                "gateway reconnect failed: {!r}; retrying",
                state.outcome.exception() if state.outcome else None,
            ),
        )
        url = self.resume_url if resume and self.resume_url else self._url
        try:
            async for attempt in retrying:
                with attempt:
                    assert self._connect is not None and url is not None
                    self.ws = await self._connect(url)
        except RetryError:
            return  # closing: nothing to reconnect to
        self.reconnects += 1
        self._resuming = resume

    async def _handle_message(self, message: JsonMessage) -> None:
        data = _parse_event(message.json())

        sequence = data.get("s")
        if sequence is not None:
            self.sequence = sequence

        event_type = data.get("t")
        if event_type and data["op"] == DiscordGatewayOPCodes.DISPATCH:
            self._resolve_waiters(event_type, data)

        match data["op"]:
            case DiscordGatewayOPCodes.HELLO:
                self._stop_heartbeat()
                hello = payload_of(data, HelloData)
                self._heartbeat_task = self.loop.create_task(
                    self.heartbeat(hello["heartbeat_interval"])
                )
                await self._authenticate()

            case DiscordGatewayOPCodes.DISPATCH:
                match event_type:
                    case "READY":
                        ready = payload_of(data, ReadyData)
                        self.session_id = ready.get("session_id")
                        self.resume_url = ready.get("resume_gateway_url")
                        if self._ready_data.done():
                            self._ready_data = self.loop.create_future()
                        self._ready_data.set_result(ready)
                    case "RESUMED":
                        self.logger.info("gateway session resumed at {}", self.sequence)
                    case "VOICE_STATE_UPDATE":
                        self._conn_pool.update_state(
                            VoiceState.model_validate(data["d"])
                        )
                    case "VOICE_SERVER_UPDATE":
                        self._conn_pool.update_connection(
                            VoiceServer.model_validate(data["d"])
                        )
                    case _:
                        pass

            case DiscordGatewayOPCodes.HEARTBEAT_ACK:
                self._acked = True
                self.latency = (self.loop.time() - self.last_heartbeat_sent) * 1000

            case DiscordGatewayOPCodes.HEARTBEAT:
                await self.ws.send_json(
                    {"op": DiscordGatewayOPCodes.HEARTBEAT, "d": self.sequence}
                )

            case DiscordGatewayOPCodes.RECONNECT:
                self.logger.info("gateway asked us to reconnect")
                _ = self.loop.create_task(self._drop_socket(RECONNECT_CLOSE_CODE))

            case DiscordGatewayOPCodes.INVALID_SESSION:
                resumable = bool(data.get("d"))
                self.logger.info("invalid session (resumable: {})", resumable)
                if not resumable:
                    self._fresh_session = True
                    await asyncio.sleep(random.uniform(*INVALID_SESSION_DELAY))
                _ = self.loop.create_task(self._drop_socket(RECONNECT_CLOSE_CODE))

            case _:
                pass

    async def _authenticate(self) -> None:
        """Answer HELLO: resume the session if there is one, else identify."""
        if self._identify is None:
            return
        if self._resuming and self.session_id is not None:
            resume: ResumeData = {
                "token": self._identify["token"],
                "session_id": self.session_id,
                "seq": self.sequence,
            }
            await self.ws.send_json({"op": DiscordGatewayOPCodes.RESUME, "d": resume})
        else:
            await self.ws.send_json(
                {"op": DiscordGatewayOPCodes.IDENTIFY, "d": self._identify}
            )
        self._connected.set()

    async def wait(self) -> None:
        await self.ws_handler_task

    def ended(self) -> "asyncio.Future[None]":
        """Done when the gateway is: a wait on it can be cancelled, leaving the
        gateway (and no task of its own) behind."""
        return asyncio.shield(self.ws_handler_task)

    async def close(self) -> None:
        """Stop reconnecting and close the socket."""
        self._closing = True
        self._stop_heartbeat()
        self._cancel_waiters(GatewayClosed(None))
        with contextlib.suppress(Exception):
            _ = await self.ws.close()
        task = self.ws_handler_task
        if not task.done():
            _ = task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def set_video_enabled(
        self, voice_conn: VoiceConnection, enabled: bool
    ) -> None:
        """Turn the camera on/off for our own voice state."""
        data: VoiceStateUpdateData = {
            "guild_id": voice_conn.state.guild_id,
            "channel_id": voice_conn.state.channel_id,
            "self_mute": False,
            "self_deaf": True,
            "self_video": enabled,
        }
        await self._send({"op": DiscordGatewayOPCodes.VOICE_STATE_UPDATE, "d": data})

    async def create_voice_media(
        self,
        session: aiohttp.ClientSession,
        voice_conn: VoiceConnection,
        video_codec: str = "H264",
        video_extension: bool = True,
        camera: bool = False,
    ) -> VoiceChannelConnection:
        """Connect a voice channel media session, ready to send."""
        return await create_voice_connection(
            session,
            user_id=voice_conn.state.user_id,
            channel_id=voice_conn.state.channel_id,
            session_id=voice_conn.state.session_id,
            guild_id=voice_conn.state.guild_id,
            endpoint=voice_conn.server.endpoint,
            token=voice_conn.server.token,
            video_codec=video_codec,
            video_extension=video_extension,
            camera=camera,
        )

    async def create_stream(
        self,
        session: aiohttp.ClientSession,
        voice_conn: VoiceConnection,
        preferred_region: str | None = None,
        video_codec: str = "H264",
        video_extension: bool = True,
    ) -> StreamConnection:
        """Create a Go Live stream and return it connected and ready."""
        server = await self.request_stream(voice_conn, preferred_region)
        try:
            conn = await create_stream_connection(
                session,
                user_id=voice_conn.state.user_id,
                channel_id=voice_conn.state.channel_id,
                session_id=voice_conn.state.session_id,
                guild_id=voice_conn.state.guild_id,
                stream_key=server.stream_key,
                rtc_server_id=server.rtc_server_id,
                endpoint=server.endpoint,
                token=server.token,
                video_codec=video_codec,
                video_extension=video_extension,
                dave_channel_id=str(int(server.rtc_server_id) - 1),
            )
        except BaseException:
            await self.delete_stream(server.stream_key)
            raise

        conn.on_close = lambda: self.delete_stream(server.stream_key)
        return conn

    async def request_stream(
        self, voice_conn: VoiceConnection, preferred_region: str | None = None
    ) -> StreamServer:
        """Ask Discord for a Go Live stream (STREAM_CREATE, then its server) without
        connecting to it; the caller deletes it when done."""
        is_call = voice_conn.state.guild_id is None

        create_request: StreamCreateRequest = {
            "type": "call" if is_call else "guild",
            "guild_id": voice_conn.state.guild_id,
            "channel_id": voice_conn.state.channel_id,
            "preferred_region": preferred_region or None,
        }

        local_stream_key = ":".join(
            filter(
                None,
                [
                    "call" if is_call else "guild",
                    voice_conn.state.guild_id,
                    voice_conn.state.channel_id,
                    voice_conn.state.user_id,
                ],
            )
        )

        unpause: StreamSetPausedData = {
            "stream_key": local_stream_key,
            "paused": False,
        }
        stream_create_event: GatewayPayload | None = None
        stream_server_update_event: GatewayPayload | None = None
        for attempt in range(1, STREAM_CREATE_ATTEMPTS + 1):
            both = asyncio.gather(
                self.wait_for("STREAM_CREATE"),
                self.wait_for("STREAM_SERVER_UPDATE"),
            )
            try:
                (
                    stream_create_event,
                    stream_server_update_event,
                ) = await asyncio.wait_for(
                    self._request(
                        [
                            {
                                "op": DiscordGatewayOPCodes.STREAM_CREATE,
                                "d": create_request,
                            },
                            {
                                "op": DiscordGatewayOPCodes.STREAM_SET_PAUSED,
                                "d": unpause,
                            },
                        ],
                        both,
                    ),
                    STREAM_CREATE_WAIT_SECONDS,
                )
                break
            except TimeoutError:
                _ = both.cancel()
                both.add_done_callback(_abandoned)
                self.logger.warning(
                    "Discord did not answer the stream request (attempt {} of {})",
                    attempt,
                    STREAM_CREATE_ATTEMPTS,
                )
        if stream_create_event is None or stream_server_update_event is None:
            raise StreamUnavailable(
                "Discord did not start the stream; try again in a moment"
            )

        stream_create = payload_of(stream_create_event, StreamCreateData)
        stream_server_update = payload_of(
            stream_server_update_event, StreamServerUpdateData
        )
        return StreamServer(
            stream_key=stream_create["stream_key"],
            rtc_server_id=stream_create["rtc_server_id"],
            endpoint=stream_server_update["endpoint"],
            token=stream_server_update["token"],
        )

    async def delete_stream(self, stream_key: str) -> None:
        """Remove a Go Live stream. Safe to call more than once."""
        data: StreamKeyData = {"stream_key": stream_key}
        confirmed = self.wait_for("STREAM_DELETE")
        try:
            await self._send({"op": DiscordGatewayOPCodes.STREAM_DELETE, "d": data})
        except BaseException:
            _ = confirmed.cancel()
            raise
        try:
            _ = await asyncio.wait_for(
                asyncio.shield(confirmed), STREAM_DELETE_WAIT_SECONDS
            )
        except TimeoutError:
            _ = confirmed.cancel()
        except ConnectionError as exc:
            self.logger.debug("could not confirm the stream delete: {}", exc)

    async def set_stream_pause(
        self, stream_conn: StreamConnection, paused: bool
    ) -> None:
        data: StreamSetPausedData = {
            "stream_key": stream_conn.stream_key,
            "paused": paused,
        }
        await self._send({"op": DiscordGatewayOPCodes.STREAM_SET_PAUSED, "d": data})


def _parse_event(raw: object) -> GatewayEvent:
    """The one place an inbound frame's JSON is checked against its shape."""
    if not isinstance(raw, dict) or "op" not in raw:
        raise ValueError(f"malformed gateway frame: {raw!r}")
    return cast("GatewayEvent", cast("object", raw))


async def fetch_optimal_voice_region(
    session: aiohttp.ClientSession, api_endpoint: str, token: str
) -> "str | None":
    """The voice region Discord marks optimal for this client."""
    try:
        async with session.get(
            f"{api_endpoint}/voice/regions", headers={"Authorization": token}
        ) as response:
            if response.status != HTTPStatus.OK:
                return None
            regions = cast("list[VoiceRegion]", await response.json())
    except Exception as e:
        get_logger("gateway").warning("voice region lookup failed: %s", e)
        return None

    return _best_region(regions)


def _best_region(regions: list[VoiceRegion]) -> str | None:
    for region in regions:
        if region.get("optimal") and not region.get("deprecated"):
            return region["id"]
    for region in regions:
        if not region.get("deprecated") and not region.get("vip"):
            return region["id"]
    return None


@contextlib.asynccontextmanager
async def create_gateway_connection(
    session: aiohttp.ClientSession, token: str, *, gateway: str | None = None
) -> AsyncGenerator[DiscordGateway]:
    if gateway is None:
        async with session.get(
            f"{DiscordGateway.DISCORD_API_ENDPOINT}/gateway"
        ) as response:
            info = cast("GatewayInfo", await response.json())
            url = info["url"]
    else:
        url = gateway

    if token.startswith(BOT_TOKEN_PREFIX):
        raise ValueError("Invalid token: Bot tokens are not supported.")

    async def connect(target: str) -> WebSocket:
        return await session.ws_connect(
            target,
            params={"v": str(DiscordGateway.GATEWAY_VERSION), "encoding": "json"},
        )

    user_id = user_id_of(token)
    ws = await connect(url)

    identify: IdentifyData = {
        "token": token,
        "capabilities": VOICE_CAPABILITIES,
        "properties": {},
        "compress": False,
    }
    client = DiscordGateway(
        ws,
        user_id,
        identify=identify,
        connect=connect,
        url=url,
    )
    try:
        yield client
    finally:
        await client.close()
