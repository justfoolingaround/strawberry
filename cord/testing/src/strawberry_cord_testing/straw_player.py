"""A fake Straw Player: the PROTOCOL.md subset Cord speaks, on aiohttp.

It records every request, answers with a `Player`, and pushes what a test asks."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

from aiohttp import WSMsgType, web

PASSWORD = "fake-player-password"
INFO = {
    "version": "1",
    "build": "test",
    "ffmpeg": "n/a",
    "codecs": {"encode": ["H264"], "decode": ["H264"]},
    "device": {"model": "fake", "route": None},
}


def state(**changes) -> dict:
    """A PlayerState, camelCase, with `changes` applied."""
    base = {
        "time": int(time.time() * 1000),
        "position": 0.0,
        "duration": None,
        "paused": False,
        "started": False,
        "seeking": False,
        "seekable": False,
        "stalled": False,
        "bufferedUntil": None,
        "bufferBytes": None,
        "bufferComplete": False,
        "finished": False,
        "connected": True,
        "ping": 20,
        "codec": "H264",
        "route": None,
    }
    return base | changes


@dataclass
class Session:
    id: str
    resuming: bool = False
    timeout: int = 0
    socket: web.WebSocketResponse | None = None
    buffered: list[dict] = field(default_factory=list)


@dataclass
class Call:
    method: str
    path: str
    body: dict | None
    query: dict[str, str]
    headers: dict[str, str]


class FakePlayer:
    """Start with `async with FakePlayer() as player:`; `base_url` is where."""

    def __init__(self, *, port: int = 0, password: str = PASSWORD) -> None:
        self.password = password
        self.calls: list[Call] = []
        self.sockets: list[dict[str, str]] = []
        self.sessions: dict[str, Session] = {}
        self.players: dict[str, dict] = {}
        self.preview: bytes | None = None
        self.refuse_tracks: bool = False
        self.media: dict | None = {"duration": 60.0, "subtitles": []}
        """What `probe` answers; None: it cannot be read."""
        self.still: bytes | None = None
        self.port = port
        self._count = 0
        self._runner: web.AppRunner | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def __aenter__(self) -> FakePlayer:
        app = web.Application(middlewares=[self._auth], client_max_size=24 << 20)
        app.router.add_get("/v1/info", self._info)
        app.router.add_get("/v1/stats", self._stats)
        app.router.add_post("/v1/probe", self._probe)
        app.router.add_post("/v1/still", self._still)
        app.router.add_get("/v1/websocket", self._websocket)
        app.router.add_patch("/v1/sessions/{sid}", self._session)
        base = "/v1/sessions/{sid}/players"
        app.router.add_get(base, self._players)
        app.router.add_get(base + "/{gid}", self._player)
        app.router.add_patch(base + "/{gid}", self._patch)
        app.router.add_delete(base + "/{gid}", self._delete)
        app.router.add_post(base + "/{gid}/skip", self._skip)
        app.router.add_post(base + "/{gid}/refresh", self._refresh)
        app.router.add_get(base + "/{gid}/preview", self._preview)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc) -> None:
        for session in self.sessions.values():
            if session.socket is not None:
                await session.socket.close()
        if self._runner is not None:
            await self._runner.cleanup()

    # -- what a test drives -------------------------------------------------

    def patches(self, guild: str | None = None) -> list[dict]:
        return [
            c.body or {}
            for c in self.calls
            if c.method == "PATCH"
            and "/players/" in c.path
            and (guild is None or c.path.endswith(f"/{guild}"))
        ]

    def called(self, method: str, suffix: str) -> list[Call]:
        return [c for c in self.calls if c.method == method and c.path.endswith(suffix)]

    async def send(self, message: dict) -> None:
        """Send to every session's socket; a detached resuming session buffers it."""
        for session in self.sessions.values():
            if session.socket is not None and not session.socket.closed:
                await session.socket.send_json(message)
            elif session.resuming:
                session.buffered.append(message)

    async def event(self, guild: str, kind: str, **fields) -> None:
        await self.send({"op": "event", "guildId": guild, "type": kind, **fields})

    async def update(self, guild: str, **changes) -> None:
        """Send a playerUpdate; the player's own state becomes it too."""
        now = state(**changes)
        if guild in self.players:
            self.players[guild]["state"] = now
        await self.send({"op": "playerUpdate", "guildId": guild, "state": now})

    async def drop_sockets(self) -> None:
        for session in self.sessions.values():
            socket, session.socket = session.socket, None
            if socket is not None:
                await socket.close()

    async def expire_sessions(self) -> None:
        """Forget every session (as after a restart) and close their sockets."""
        sockets = [s.socket for s in self.sessions.values() if s.socket is not None]
        self.sessions.clear()
        for socket in sockets:
            await socket.close()

    async def until(self, predicate, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                raise AssertionError("the fake player never saw it")
            await asyncio.sleep(0.01)

    # -- the protocol ---------------------------------------------------------

    @web.middleware
    async def _auth(self, request: web.Request, handler) -> web.StreamResponse:
        if request.headers.get("Authorization") != self.password:
            return web.json_response(
                {"status": 401, "error": "Unauthorized"}, status=401
            )
        body = None
        if request.can_read_body:
            body = json.loads(await request.read() or b"null")
        self.calls.append(
            Call(
                request.method,
                request.path,
                body,
                dict(request.query),
                dict(request.headers),
            )
        )
        request["body"] = body
        return await handler(request)

    async def _info(self, request: web.Request) -> web.Response:
        return web.json_response(INFO)

    async def _stats(self, request: web.Request) -> web.Response:
        return web.json_response({"players": len(self.players), "uptimeMs": 5})

    async def _probe(self, request: web.Request) -> web.Response:
        if self.media is None:
            return web.json_response(
                {"status": 422, "message": "Cannot read media"}, status=422
            )
        return web.json_response(self.media)

    async def _still(self, request: web.Request) -> web.Response:
        if self.still is None:
            return web.json_response(
                {"status": 404, "message": "No picture"}, status=404
            )
        return web.Response(body=self.still, content_type="image/jpeg")

    async def _websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(dict(request.headers))
        wanted = request.headers.get("Session-Id")
        session = self.sessions.get(wanted or "")
        resumed = session is not None
        if session is None:
            self._count += 1
            session = Session(id=f"session-{self._count}")
            self.sessions[session.id] = session
        session.socket = ws
        await ws.send_json(
            {"op": "ready", "resumed": resumed, "sessionId": session.id, "version": "1"}
        )
        buffered, session.buffered = session.buffered, []
        for message in buffered:
            await ws.send_json(message)
        async for message in ws:
            if message.type is WSMsgType.ERROR:
                break
        if session.socket is ws:
            session.socket = None
        return ws

    async def _session(self, request: web.Request) -> web.Response:
        session = self.sessions.get(request.match_info["sid"])
        if session is None:
            return web.json_response(
                {"status": 404, "message": "no session"}, status=404
            )
        body = request["body"]
        session.resuming, session.timeout = body["resuming"], body["timeout"]
        return web.json_response(body)

    def _known(self, request: web.Request) -> bool:
        return request.match_info["sid"] in self.sessions

    async def _players(self, request: web.Request) -> web.Response:
        return web.json_response(list(self.players.values()))

    async def _player(self, request: web.Request) -> web.Response:
        player = self.players.get(request.match_info["gid"])
        if player is None:
            return web.json_response({"status": 404, "message": "none"}, status=404)
        return web.json_response(player)

    async def _patch(self, request: web.Request) -> web.Response:
        if not self._known(request):
            return web.json_response(
                {"status": 404, "message": "no session"}, status=404
            )
        gid = request.match_info["gid"]
        body = request["body"]
        if self.refuse_tracks and body.get("track"):
            return web.json_response(
                {
                    "timestamp": 0,
                    "status": 400,
                    "error": "Bad Request",
                    "message": "cannot open the track",
                    "path": request.path,
                },
                status=400,
            )
        player = self.players.setdefault(
            gid,
            {
                "guildId": gid,
                "track": None,
                "state": state(),
                "voice": {"connected": True, "ping": 20},
            },
        )
        current = dict(player["state"])
        track = body.get("track")
        if track:
            player["track"] = {
                "id": track["id"],
                "title": track.get("title"),
                "live": track.get("live", False),
                "duration": None,
            }
            current |= {
                "position": track.get("start", 0.0),
                "started": False,
                "finished": False,
            }
        if "position" in body:
            current |= {"position": body["position"], "seeking": True}
        if "paused" in body:
            current["paused"] = body["paused"]
        if "stall" in body:
            current["stalled"] = body["stall"] is not None
        if body.get("stream"):
            player["stream"] = {"connected": True}
        if body.get("plan"):
            player["plan"] = body["plan"]
        current["time"] = int(time.time() * 1000)
        player["state"] = current
        return web.json_response(player)

    async def _delete(self, request: web.Request) -> web.Response:
        if self.players.pop(request.match_info["gid"], None) is None:
            return web.json_response({"status": 404, "message": "none"}, status=404)
        return web.Response(status=204)

    async def _skip(self, request: web.Request) -> web.Response:
        player = self.players[request.match_info["gid"]]
        position = max(0.0, player["state"]["position"] + request["body"]["seconds"])
        player["state"] = player["state"] | {"position": position}
        return web.json_response({"position": position})

    async def _refresh(self, request: web.Request) -> web.Response:
        player = self.players[request.match_info["gid"]]
        return web.json_response({"position": player["state"]["position"]})

    async def _preview(self, request: web.Request) -> web.Response:
        if self.preview is None:
            return web.json_response({"status": 404, "message": "none yet"}, status=404)
        return web.Response(body=self.preview, content_type="image/jpeg")
