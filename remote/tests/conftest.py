"""Shared fixtures for the end-to-end suite."""

from __future__ import annotations

import shutil

import httpx
import pytest
from hypothesis import HealthCheck, settings
from strawberry_cord.gateway import DiscordGateway as LinkGateway
from strawberry_cord_testing.fake_discord import FakeDiscord
from strawberry_cord_testing.logs import capture_logs
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.facade import Strawberry
from strawberry_remote.core.signaling.gateway import DiscordGateway
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.clock import SCALED_MODULES, scaled
from .support.webui import LIGHT, PASSWORD


@pytest.fixture(scope="session")
def clip(tmp_path_factory):
    """A 3 s 320x240@30 clip with a moving picture and a tone."""
    return make_clip(tmp_path_factory.mktemp("media") / "clip.mp4")


@pytest.fixture
async def fake(monkeypatch):
    """A running fake Discord; the client's REST base is pointed at it."""
    async with FakeDiscord() as server:
        for gateway in (DiscordGateway, LinkGateway):
            monkeypatch.setattr(gateway, "DISCORD_API_ENDPOINT", server.api_endpoint)
        yield server


@pytest.fixture
def logs():
    """Everything logged during the test, at any level."""
    with capture_logs() as captured:
        yield captured


@pytest.fixture(scope="module")
def library(tmp_path_factory, clip):
    root = tmp_path_factory.mktemp("library")
    (root / "shows").mkdir()
    shutil.copy(clip, root / "first.mp4")
    shutil.copy(clip, root / "shows" / "second.mp4")
    make_clip(root / "long.mp4", seconds=8.0)
    return root


@pytest.fixture
async def web(fake, library):
    controller = Controller(lambda: Strawberry(fake.token), MediaFolder(library))
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        reply = await http.post("/api/login", json={"password": PASSWORD})
        assert reply.status_code == 204
        yield http, controller
    await controller.close()


MEDIA_TIME_SCALE = 4.0


@pytest.fixture
def fast_time(request, monkeypatch):
    """Media time runs `MEDIA_TIME_SCALE` times faster than the wall clock,
    unless the test is marked `real_time`: it depends on how long reconnecting
    or retrying really takes."""
    if request.node.get_closest_marker("real_time"):
        return 1.0
    for module, shim in scaled(SCALED_MODULES, MEDIA_TIME_SCALE).items():
        monkeypatch.setattr(module, "time", shim)
    from strawberry_remote.player import schedule

    monkeypatch.setattr(
        schedule, "REVIEW_WATCHDOG_SECONDS", schedule.REVIEW_WATCHDOG_SECONDS / 4
    )
    return MEDIA_TIME_SCALE


class _NoQuickRoute:
    """YouTube's quick route, silent: tests must never reach the network."""

    def __init__(self, session):
        pass

    async def video(self, video_id):
        return None

    async def playlist(self, playlist_id, *, limit=0):
        return None


@pytest.fixture(autouse=True)
def _offline_quick_route(monkeypatch):
    monkeypatch.setattr(
        "strawberry_remote.ext.youtube.extension.InnerTube", _NoQuickRoute
    )


settings.register_profile(
    "suite",
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=200,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile("suite")
