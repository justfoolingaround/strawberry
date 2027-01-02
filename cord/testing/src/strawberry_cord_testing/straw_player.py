"""A fake Straw Player: what Cord speaks of protocol 2, on aiohttp, for one client.

It records every request, answers with a session, and pushes what a test asks."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from aiohttp import WSMsgType, web

TOKEN = "fake-player-token"
NODE = {
    "version": "2",
    "build": "test",
    "ffmpeg": "n/a",
    "codecs": {"encode": ["H264"], "decode": ["H264"]},
    "device": {"model": "fake", "route": None},
}


def state(**changes) -> dict:
    """A SessionState, camelCase, with `changes` applied."""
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
class Call:
    method: str
    path: str
    body: dict | None
    query: dict[str, str]
    headers: dict[str, str]


class FakePlayer:
    """Start with `async with FakePlayer() as player:`; `base_url` is where."""

    def __init__(self, *, port: int = 0, token: str = TOKEN) -> None:
        self.token = token
        self.calls: list[Call] = []
        self.sockets: list[dict[str, str]] = []
        """The query of each connection that was made."""
        self.sessions: dict[str, dict] = {}
        self.whole = False
        """Whether the client missed nothing so far."""
        self.version = "2"
        self._socket: web.WebSocketResponse | None = None
        self._missed: list[dict] = []
        self.preview: bytes | None = None
        self.connected = True
        """Whether new sessions get through to Discord."""
        self.refuse_tracks: bool = False
        self.refuse_sessions: int = 0
        """How many more sessions to refuse, for want of room."""
        self.media: dict | None = {"duration": 60.0, "subtitles": []}
        """What `probe` answers; None: it cannot be read."""
        self.still: bytes | None = None
        self.port = port
        self._runner: web.AppRunner | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def __aenter__(self) -> FakePlayer:
        app = web.Application(middlewares=[self._auth], client_max_size=24 << 20)
        app.router.add_get("/v2/node", self._node)
        app.router.add_get("/v2/stats", self._stats)
        app.router.add_post("/v2/probe", self._probe)
        app.router.add_post("/v2/still", self._still)
        app.router.add_get("/v2/events", self._events)
        app.router.add_get("/v2/sessions", self._list)
        base = "/v2/sessions/{sid}"
        app.router.add_put(base, self._create)
        app.router.add_get(base, self._show)
        app.router.add_patch(base, self._patch)
        app.router.add_delete(base, self._end)
        app.router.add_post(base + "/skip", self._skip)
        app.router.add_post(base + "/refresh", self._refresh)
        app.router.add_get(base + "/preview", self._preview)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc) -> None:
        if self._socket is not None:
            await self._socket.close()
        if self._runner is not None:
            await self._runner.cleanup()

    # -- what a test drives -------------------------------------------------

    @property
    def session(self) -> dict:
        """The one session there is."""
        [session] = self.sessions.values()
        return session

    def patches(self) -> list[dict]:
        """What each session was made with and told since, in order."""
        return [c.body or {} for c in self.calls if c.method in ("PUT", "PATCH")]

    def called(self, method: str, suffix: str = "") -> list[Call]:
        return [c for c in self.calls if c.method == method and c.path.endswith(suffix)]

    async def send(self, message: dict) -> None:
        """Send to the client; while it is away, hold it."""
        if self._socket is not None and not self._socket.closed:
            await self._socket.send_json(message)
        else:
            self._missed.append(message)

    async def event(self, kind: str, **fields) -> None:
        sid = self.session["id"]
        await self.send({"op": "event", "sessionId": sid, "type": kind, **fields})

    async def update(self, **changes) -> None:
        """Send a sessionUpdate; the session's own state becomes it too."""
        session = self.session
        session["state"] = state(**changes)
        await self.send(
            {
                "op": "sessionUpdate",
                "sessionId": session["id"],
                "state": session["state"],
            }
        )

    async def drop_socket(self, code: int = 1001) -> None:
        socket, self._socket = self._socket, None
        if socket is not None:
            await socket.close(code=code)

    async def restart(self) -> None:
        """Forget every session, and the client with them."""
        self.sessions.clear()
        self._missed.clear()
        self.whole = False
        await self.drop_socket()

    async def until(self, predicate, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                raise AssertionError("the fake player never saw it")
            await asyncio.sleep(0.01)

    # -- the protocol ---------------------------------------------------------

    @web.middleware
    async def _auth(self, request: web.Request, handler) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response(
                {"status": 401, "code": "unauthorized"}, status=401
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

    async def _node(self, request: web.Request) -> web.Response:
        return web.json_response(NODE)

    async def _stats(self, request: web.Request) -> web.Response:
        return web.json_response({"sessions": len(self.sessions), "uptimeMs": 5})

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

    async def _events(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(dict(request.query))
        old, self._socket = self._socket, ws
        if old is not None:
            await old.close(code=4000)
        ready = {"op": "ready", "version": self.version, "node": "n"}
        sessions = list(self.sessions.values())
        await ws.send_json(ready | {"resumed": self.whole, "sessions": sessions})
        self.whole = True
        missed, self._missed = self._missed, []
        for message in missed:
            await ws.send_json(message)
        async for message in ws:
            if message.type is WSMsgType.ERROR:
                break
        if self._socket is ws:
            self._socket = None
        return ws

    def _found(self, request: web.Request) -> dict:
        session = self.sessions.get(request.match_info["sid"])
        if session is None:
            raise web.HTTPNotFound(
                text=json.dumps({"status": 404, "code": "not_found", "message": "none"})
            )
        return session

    async def _list(self, request: web.Request) -> web.Response:
        return web.json_response(list(self.sessions.values()))

    async def _show(self, request: web.Request) -> web.Response:
        return web.json_response(self._found(request))

    def _refusal(self, request: web.Request) -> web.Response | None:
        if not (self.refuse_tracks and request["body"].get("track")):
            return None
        refusal = {
            "status": 400,
            "code": "bad_request",
            "message": "cannot open the track",
            "path": request.path,
        }
        return web.json_response(refusal, status=400)

    async def _create(self, request: web.Request) -> web.Response:
        if (refusal := self._refusal(request)) is not None:
            return refusal
        if self.refuse_sessions > 0:
            self.refuse_sessions -= 1
            return web.json_response(
                {"status": 503, "code": "no_capacity", "message": "no room"}, status=503
            )
        sid = request.match_info["sid"]
        self.sessions[sid] = {
            "id": sid,
            "track": None,
            "state": state(connected=self.connected),
            "voice": {"connected": self.connected, "ping": 20},
        }
        return self._apply(self.sessions[sid], request["body"], 201)

    async def _patch(self, request: web.Request) -> web.Response:
        session = self._found(request)
        refusal = self._refusal(request)
        return refusal or self._apply(session, request["body"], 200)

    def _apply(self, player: dict, body: dict, status: int) -> web.Response:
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
        return web.json_response(player, status=status)

    async def _end(self, request: web.Request) -> web.Response:
        _ = self.sessions.pop(request.match_info["sid"], None)
        return web.Response(status=204)

    async def _skip(self, request: web.Request) -> web.Response:
        session = self._found(request)
        position = max(0.0, session["state"]["position"] + request["body"]["seconds"])
        session["state"] |= {"position": position}
        return web.json_response({"position": position})

    async def _refresh(self, request: web.Request) -> web.Response:
        position = self._found(request)["state"]["position"]
        return web.json_response({"position": position})

    async def _preview(self, request: web.Request) -> web.Response:
        if self.preview is None:
            return web.json_response({"status": 404, "message": "none yet"}, status=404)
        return web.Response(body=self.preview, content_type="image/jpeg")
