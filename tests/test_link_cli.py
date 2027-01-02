"""`straw-link`: what it is asked for, and whole runs with the real player binary."""

import asyncio
import contextlib
import os
import shutil
import signal
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from click.testing import CliRunner
from strawberry_link import cli
from strawberry_link.cli import PlayOptions

from .support.decode import decode_opus, decode_video
from .support.fake_discord import FakeDiscord
from .support.link_client import BINARY, NEEDS_PLAYER

CLIP_SECONDS = 3.0
CLIP_FPS = 30
RUN_SECONDS = 40.0
"""How long a whole run may take; far above what one does."""
TOKEN = "not-a-real-token"


# -- what it is asked for ------------------------------------------------------


@dataclass
class Asked:
    options: PlayOptions | None = None
    level: str = ""


@pytest.fixture
def asked(monkeypatch) -> Asked:
    """Keep what `play` was asked to do instead of doing it."""
    kept = Asked()

    async def keep(options: PlayOptions) -> int:
        kept.options = options
        return 0

    monkeypatch.setattr(cli, "play_sources", keep)
    monkeypatch.setattr(
        cli, "configure_logging", lambda level: setattr(kept, "level", level)
    )
    monkeypatch.setenv("STRAW_DISCORD_TOKEN", TOKEN)
    return kept


def invoke(*args: object):
    return CliRunner().invoke(cli.main, [str(a) for a in args])


def test_play_takes_sources_a_channel_and_a_plan(asked, clip, tmp_path):
    token = tmp_path / "token"
    token.write_text("  from-the-file\n")
    link = "https://media.test/v.mp4?sig=1"
    result = invoke(
        *("play", clip, link, "--channel", "2", "--guild", "1", "--go-live"),
        *("--width", 640, "--height", 360, "--fps", 24, "--bitrate", 900_000),
        *("--loop", "--token-file", token, "--player", token),
    )
    assert result.exit_code == 0, result.output
    options = asked.options
    assert options is not None
    assert options.sources == (str(clip), link)
    assert (options.channel, options.guild) == ("2", "1")
    assert options.go_live and options.loop
    plan = options.plan
    assert (plan.width, plan.height, plan.fps, plan.bitrate) == (640, 360, 24, 900_000)
    assert options.player == token
    assert options.token.get_secret_value() == "from-the-file"
    assert "from-the-file" not in repr(options)


def test_play_sends_sound_alone_once_unless_told_more(asked, clip):
    assert invoke("play", clip, "--channel", "2").exit_code == 0
    options = asked.options
    assert options is not None
    assert not options.go_live and not options.loop
    assert options.guild is None and options.player is None
    assert options.token.get_secret_value() == TOKEN
    plan = options.plan
    assert (plan.width, plan.height, plan.fps) == (1280, 720, 30)


@pytest.mark.parametrize(
    ("flags", "level"),
    [((), "INFO"), (("-v",), "DEBUG"), (("-vv",), "TRACE"), (("-q",), "WARNING")],
)
def test_it_says_what_plays_unless_told_to_be_quiet(asked, clip, flags, level):
    assert invoke(*flags, "play", clip, "--channel", "2").exit_code == 0
    assert asked.level == level


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (("--channel", "2"), "SOURCES"),
        (("{clip}",), "--channel"),
        (("/nowhere/a.mp4", "--channel", "2"), "no such file: /nowhere/a.mp4"),
        (("{clip}", "--channel", "2", "--player", "/nowhere/bin"), "does not exist"),
        (("{clip}", "--channel", "2", "--fps", "0"), "--fps"),
    ],
    ids=["no-source", "no-channel", "no-such-file", "no-such-player", "no-rate"],
)
def test_a_request_that_cannot_work_is_refused_before_anything_starts(
    asked, clip, args, why
):
    result = invoke("play", *(arg.format(clip=clip) for arg in args))
    assert result.exit_code == 2
    assert why in result.output
    assert asked.options is None


@pytest.mark.parametrize("empty", [None, "", "  \n"])
def test_without_a_token_it_says_where_to_put_one(asked, clip, monkeypatch, empty):
    if empty is None:
        monkeypatch.delenv("STRAW_DISCORD_TOKEN")
    else:
        monkeypatch.setenv("STRAW_DISCORD_TOKEN", empty)
    result = invoke("play", clip, "--channel", "2")
    assert result.exit_code == 2
    assert "STRAW_DISCORD_TOKEN" in result.output and "--token-file" in result.output
    assert asked.options is None


def test_a_token_of_the_wrong_shape_is_refused_without_being_shown(
    monkeypatch, clip, tmp_path
):
    monkeypatch.setattr(cli, "configure_logging", lambda _level: None)
    monkeypatch.setenv("STRAW_DISCORD_TOKEN", TOKEN)
    result = invoke("play", clip, "--channel", "2", "--player", clip)
    assert result.exit_code == 1
    assert "not a Discord user token" in result.output
    assert TOKEN not in result.output


# -- whole runs ----------------------------------------------------------------

START = """
import sys
from strawberry_link.cli import main
from strawberry_link.gateway import DiscordGateway
DiscordGateway.DISCORD_API_ENDPOINT = sys.argv.pop(1)
main()
"""
"""`straw-link`, pointed at the fake Discord."""

GO_LIVE = ("--go-live", "--width", "320", "--height", "240", "--fps", str(CLIP_FPS))


@dataclass
class Run:
    process: asyncio.subprocess.Process

    async def finish(self) -> tuple[int | None, str]:
        """The exit code and everything it said, once it ended by itself."""
        out, _ = await asyncio.wait_for(self.process.communicate(), RUN_SECONDS)
        return self.process.returncode, out.decode()


@contextlib.asynccontextmanager
async def straw_link(fake: FakeDiscord, *args: object) -> AsyncIterator[Run]:
    """`straw-link play ... --channel <the fake's>`, in a process group of its own as a
    shell gives a command."""
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-c", START, fake.api_endpoint, "play"),
        *(str(arg) for arg in args),
        *("--channel", fake.channel_id),
        env={
            **os.environ,
            "STRAW_DISCORD_TOKEN": fake.token,
            "STRAW_PLAYER": str(BINARY),
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        yield Run(process)
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()


async def left(fake: FakeDiscord) -> None:
    """Everything it opened is closed: the channel, the stream, the connections."""
    await fake.wait_for(
        lambda: fake.voice_state_updates[-1]["channel_id"] is None, what="a leave"
    )
    for session in fake.voice_sessions:
        await asyncio.wait_for(session.closed.wait(), 5)
    assert not fake.streams


def order(said: str, *parts: str) -> bool:
    """Whether `said` holds `parts`, each after the one before."""
    at = 0
    for part in parts:
        at = said.find(part, at)
        if at < 0:
            return False
        at += len(part)
    return True


@NEEDS_PLAYER
async def test_going_live_plays_a_file_to_its_end_and_leaves(fake, clip):
    async with straw_link(fake, clip, *GO_LIVE) as run:
        code, said = await run.finish()
    assert code == 0, said
    assert order(said, "playing clip.mp4", "clip.mp4 ended: finished"), said
    session = await fake.wait_for_session("stream")
    pictures = decode_video("H264", session.video_frames())
    assert len(pictures) >= 0.9 * CLIP_SECONDS * CLIP_FPS
    assert (pictures[0].width, pictures[0].height) == (320, 240)
    assert session.audio_frames()
    assert fake.voice_state_updates[0]["guild_id"] == fake.guild_id  # looked up
    await left(fake)
    assert fake.token not in said


@NEEDS_PLAYER
async def test_files_are_heard_in_order_in_the_voice_channel(fake, clip, tmp_path):
    second = Path(shutil.copy(clip, tmp_path / "second.mp4"))
    async with straw_link(fake, clip, second) as run:
        code, said = await run.finish()
    assert code == 0, said
    assert order(
        said,
        "playing clip.mp4",
        "clip.mp4 ended: finished",
        "playing second.mp4",
        "second.mp4 ended: finished",
        "played everything",
    ), said
    session = await fake.wait_for_session("voice")
    seconds = sum(
        sound.samples / sound.sample_rate
        for sound in decode_opus(session.audio_frames())
    )
    assert seconds >= 0.9 * 2 * CLIP_SECONDS
    assert not session.video_frames() and not fake.stream_events
    await left(fake)


@NEEDS_PLAYER
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
async def test_it_loops_until_told_to_stop_and_then_leaves_cleanly(fake, clip, number):
    async with straw_link(fake, clip, *GO_LIVE, "--loop") as run:
        session = await fake.wait_for_session("stream")
        await fake.wait_for(
            lambda: len(session.video_frames()) > (CLIP_SECONDS + 0.5) * CLIP_FPS,
            what="more pictures than the clip has",
        )
        # as a terminal's Ctrl-C: the whole group hears it
        os.killpg(run.process.pid, number)
        asked_at = time.monotonic()
        code, said = await run.finish()
    assert code == 0, said
    assert time.monotonic() - asked_at < 8
    assert "stopped" in said
    assert "ERROR" not in said and "WARNING" not in said, said
    await left(fake)


@NEEDS_PLAYER
async def test_a_file_that_cannot_play_is_passed_over_and_told(fake, clip, tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"this is not a video")
    async with straw_link(fake, broken, clip, *GO_LIVE) as run:
        code, said = await run.finish()
    assert code == 1, said
    assert order(said, "could not play broken.mp4", "clip.mp4 ended: finished"), said
    assert "1 of the sources could not be played" in said
    await left(fake)


@NEEDS_PLAYER
async def test_a_gateway_closed_for_good_ends_the_run_at_once(fake, clip):
    async with straw_link(fake, clip, *GO_LIVE, "--loop") as run:
        session = await fake.wait_for_session("stream")
        await fake.wait_for(lambda: session.video_frames(), what="a picture")
        await fake.gateways[0].drop(4004)
        code, said = await run.finish()
    assert code == 1, said
    assert "Discord refused the token" in said
    assert "Traceback" not in said, said


@NEEDS_PLAYER
async def test_a_voice_connection_that_cannot_work_ends_the_run(clip):
    async with FakeDiscord(modes=("xsalsa20_poly1305",)) as fake:
        async with straw_link(fake, clip, clip, clip) as run:
            code, said = await run.finish()
        assert code == 1, said
        assert "stopping: the voice connection is gone" in said
        assert said.count("playing clip.mp4") <= 1
        await left(fake)
