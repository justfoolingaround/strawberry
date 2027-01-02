"""The engine switch: `wire.engine` picks who sends the media."""

import asyncio

import pytest
from pydantic import SecretStr, ValidationError
from strawberry_cord_testing.fake_binary import fake_binary
from strawberry_cord_testing.straw_player import PASSWORD, FakePlayer

from strawberry_remote.core.facade import Strawberry, VoiceSession
from strawberry_remote.diagnostics.service import DeviceProfile
from strawberry_remote.diagnostics.store import DeviceStore
from strawberry_remote.engine import Engine
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.models import EnqueueRequest
from strawberry_remote.player.controller import Controller
from strawberry_remote.settings.schema import Configuration, Wire
from strawberry_remote.straw import facade
from strawberry_remote.straw.facade import LinkVoiceSession, StrawLink

from .support.webui import LIGHT, until


@pytest.fixture
def binary(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PLAYER_FULL", "1")
    return fake_binary(tmp_path, monkeypatch)


def test_straw_player_is_the_default_and_others_are_refused():
    assert Configuration().wire.engine == "strawlink"
    assert Configuration(wire=Wire(engine="python")).wire.engine == "python"
    with pytest.raises(ValidationError):
        Wire.model_validate({"engine": "rust"})


async def test_the_python_engine_joins_as_before(fake):
    engine = Engine(Wire(engine="python"))
    async with Strawberry(fake.token) as client:
        voice = await engine.join(client, fake.channel_id, fake.guild_id, region=None)
        assert isinstance(voice, VoiceSession)
    await engine.close()


async def test_strawlink_starts_the_player_once_and_joins_through_it(fake, binary):
    engine = Engine(Wire(engine="strawlink", straw_player=binary))
    try:
        async with Strawberry(fake.token) as client:
            first = await engine.join(
                client, fake.channel_id, fake.guild_id, region=None
            )
            second = await engine.join(
                client, fake.channel_id, fake.guild_id, region=None
            )
            assert isinstance(first, LinkVoiceSession) and isinstance(
                second, LinkVoiceSession
            )
            assert first.link is second.link
        assert len((binary.parent / "launches").read_text().splitlines()) == 1
    finally:
        await engine.close()


async def test_the_player_is_given_this_machine_s_survey(
    fake, binary, tmp_path, monkeypatch
):
    """Without it the player encodes in software, which a Pi cannot keep up with."""
    launched: list[dict[str, str]] = []
    real = asyncio.create_subprocess_exec

    async def launch(*args, env=None, **kwargs):
        launched.append(env)
        return await real(*args, env=env, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.delenv("STRAW_SURVEY", raising=False)
    survey = tmp_path / "device.json"
    survey.write_text("{}")
    controller = Controller(
        lambda: Strawberry(fake.token),
        wire=Wire(engine="strawlink", straw_player=binary),
        device=DeviceProfile(DeviceStore(survey)),
    )
    await controller.start()
    try:
        await controller.wait_ready(10)
        await controller.join(fake.channel_id, fake.guild_id)
    finally:
        await controller.close()
    assert [env.get("STRAW_SURVEY") for env in launched] == [str(survey)]


async def test_the_controller_plays_a_file_through_the_player(
    fake, library, monkeypatch
):
    async with FakePlayer() as player:
        monkeypatch.setattr(
            facade,
            "StrawLink",
            lambda _binary, survey: StrawLink(
                base_url=player.base_url, password=SecretStr(PASSWORD)
            ),
        )
        controller = Controller(
            lambda: Strawberry(fake.token),
            MediaFolder(library),
            wire=Wire(engine="strawlink"),
        )
        controller.settings = LIGHT.model_copy()
        await controller.start()
        try:
            await controller.wait_ready(10)
            await controller.join(fake.channel_id, fake.guild_id)
            await controller.enqueue(EnqueueRequest(file="first.mp4"))

            def media() -> list[dict]:
                patches = player.patches()
                return [
                    p["track"]
                    for p in patches
                    if (p.get("track") or {}).get("kind") == "media"
                ]

            await until(media, "a media track")
            opened = player.patches()[0]
            assert (
                opened["stream"]["mode"] == "go_live"
                and opened["track"]["kind"] == "image"
            )
            assert media()[0]["url"] == str(library / "first.mp4")
            state = controller.state()
            assert state.status == "connecting" and state.seekable and state.duration
            assert (
                fake.voice_sessions == []
            )  # the media went to the player, not from here
            await player.update(
                fake.guild_id, position=1.5, started=True, seekable=True, duration=3.0
            )
            await until(lambda: controller.state().status == "playing", "playing")
            assert controller.state().position >= 1.5
            player_track = media()[0]["id"]
            await player.event(
                fake.guild_id,
                "TrackEndEvent",
                track={"id": player_track},
                reason="finished",
            )
            await until(lambda: controller.state().current is None, "the item to end")
        finally:
            await controller.close()
        assert player.called("DELETE", f"/players/{fake.guild_id}")
