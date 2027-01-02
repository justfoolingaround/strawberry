"""Shared fixtures: a fake Discord, a small clip, and what was logged."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, settings

from strawberry_cord.gateway import DiscordGateway
from strawberry_cord_testing.fake_discord import FakeDiscord
from strawberry_cord_testing.logs import capture_logs
from strawberry_cord_testing.media import make_clip


@pytest.fixture(scope="session")
def clip(tmp_path_factory):
    """A 3 s 320x240@30 clip with a moving picture and a tone."""
    return make_clip(tmp_path_factory.mktemp("media") / "clip.mp4")


@pytest.fixture
async def fake(monkeypatch):
    """A running fake Discord; the gateway's REST base is pointed at it."""
    async with FakeDiscord() as server:
        monkeypatch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", server.api_endpoint)
        yield server


@pytest.fixture
def logs():
    """Everything logged during the test, at any level."""
    with capture_logs() as captured:
        yield captured


settings.register_profile(
    "suite",
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=200,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile("suite")
