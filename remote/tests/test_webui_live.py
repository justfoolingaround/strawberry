"""A live item in the web UI: how far behind its broadcaster it is, and catching up."""

from __future__ import annotations

import contextlib
import http.server
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from strawberry_cord import Cord, Discord
from strawberry_cord_testing.binary import BINARY
from strawberry_cord_testing.fake_discord import FakeDiscord
from strawberry_cord_testing.media import make_clip, remux_to_ts

from strawberry_remote.ext.api import SourceExtension, Streams
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.extensions import of
from .support.webui import LIGHT, PASSWORD, join, until


@contextlib.contextmanager
def broadcasting(body: bytes) -> Iterator[str]:
    """`body` over HTTP with no length, the way a live stream arrives: it cannot
    be measured, so it cannot be sought in."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/live.ts"
    finally:
        server.shutdown()


class Channel(SourceExtension):
    """A live channel: every lookup gives the broadcast's address."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.lookups = 0

    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        self.lookups += 1
        return Streams(video=self.address)


@pytest.fixture(scope="module")
def broadcast(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("live")
    clip = remux_to_ts(make_clip(folder / "live.mp4", seconds=30), folder / "live.ts")
    with broadcasting(clip.read_bytes()) as address:
        yield address


@contextlib.asynccontextmanager
async def tuned_in(
    fake: FakeDiscord, library: Path, channel: Channel
) -> AsyncIterator[tuple[httpx.AsyncClient, Controller]]:
    extensions = Extensions([of(channel, "channel", hosts=(), schemes=("tv",))])
    controller = Controller(
        lambda: Discord(fake.token),
        Cord(BINARY),
        MediaFolder(library),
        extensions=extensions,
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (
            await client.post("/api/login", json={"password": PASSWORD})
        ).status_code == 204
        await join(client, fake)
        yield client, controller
    await controller.close()


async def test_a_live_item_says_how_far_behind_its_broadcaster_it_is(
    fake, library, broadcast, monkeypatch: pytest.MonkeyPatch
):
    channel = Channel(broadcast)
    asked: list[str] = []

    def seven_seconds_ago(address: str, seconds: float) -> float:
        asked.append(address)
        return time.time() - 7.0

    async with tuned_in(fake, library, channel) as (client, controller):
        monkeypatch.setattr(controller.extensions, "captured_at", seven_seconds_ago)
        await client.post("/api/queue", json={"url": "tv://news"})
        await until(lambda: controller.state().behind_live is not None, "a reading")
        state = controller.state()
        assert not state.seekable
        assert state.behind_live is not None and 6.5 < state.behind_live < 8.0
        assert asked[-1] == broadcast, "asked about the address being played"


async def test_rejoining_live_opens_the_channel_again_at_its_newest_moment(
    fake, library, broadcast
):
    channel = Channel(broadcast)
    async with tuned_in(fake, library, channel) as (client, controller):
        await client.post("/api/queue", json={"url": "tv://news"})
        await until(lambda: controller.state().status == "playing", "playing")
        reply = await client.post("/api/player/live")
        assert reply.status_code == 200
        await until(lambda: channel.lookups == 2, "the channel looked up again")
        await until(lambda: controller.state().status == "playing", "playing again")
        assert controller.state().current is not None
        assert controller.playlist.items() == [], "the same item, not a new one"


async def test_a_file_has_no_live_edge_to_rejoin(
    fake, library, broadcast, monkeypatch: pytest.MonkeyPatch
):
    async with tuned_in(fake, library, Channel(broadcast)) as (client, controller):
        monkeypatch.setattr(
            controller.extensions, "captured_at", lambda _a, _s: time.time() - 7.0
        )
        await client.post("/api/queue", json={"file": "long.mp4"})
        await until(lambda: controller.state().status == "playing", "playing")
        reply = await client.post("/api/player/live")
        assert reply.status_code == 409
        assert controller.state().behind_live is None
