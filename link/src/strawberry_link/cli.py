"""`straw-link`: play files or links into a Discord voice channel via Straw Player."""

import asyncio
import itertools
import os
import signal
import sys
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path

import aiohttp
import click
from pydantic import SecretStr

from strawberry_link.base import Frozen
from strawberry_link.client import LinkError
from strawberry_link.constants import (
    BINARY_ENV,
    CLI_VERBOSITY_FLOOR,
    DEFAULT_BITRATE,
    DEFAULT_FPS,
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    EXIT_FAILED,
    TOKEN_ENV,
)
from strawberry_link.discord import Discord
from strawberry_link.facade import LinkVoiceSession, StrawLink
from strawberry_link.gateway import InvalidToken, user_id_of
from strawberry_link.logs import (
    configure_logging,
    get_logger,
    level_for_verbosity,
    loggable,
)
from strawberry_link.models import (
    GuildMessage,
    PlanPatch,
    TrackEndEvent,
    TrackStartEvent,
)
from strawberry_link.playback import RemotePlayback
from strawberry_link.process import PlayerProcess, PlayerUnavailable
from strawberry_link.tracks import Media, is_url, locate, media

logger = get_logger("link.cli")

FAILURES = (PlayerUnavailable, InvalidToken, LinkError, aiohttp.ClientError, OSError)
"""What ends a run with a message rather than a traceback (a gateway that closed, or
a channel or stream Discord would not give, is a `ConnectionError`)."""


class PlayOptions(Frozen):
    """What `straw-link play` was asked to do."""

    sources: tuple[str, ...]
    channel: str
    guild: str | None = None
    go_live: bool = False
    plan: PlanPatch
    loop: bool = False
    player: Path | None = None
    token: SecretStr


def read_token(token_file: Path | None) -> SecretStr:
    """The Discord token: the file's content, else `STRAW_DISCORD_TOKEN`."""
    text = (
        token_file.read_text(encoding="utf-8")
        if token_file is not None
        else os.environ.get(TOKEN_ENV, "")
    ).strip()
    if not text:
        raise click.UsageError(
            f"no Discord token: give --token-file or set {TOKEN_ENV}"
        )
    return SecretStr(text)


def check_sources(
    _ctx: click.Context, _param: click.Parameter, sources: tuple[str, ...]
) -> tuple[str, ...]:
    """Refuse a file that is not there before anything is joined."""
    for source in sources:
        if not is_url(source) and not Path(locate(source)).is_file():
            raise click.BadParameter(f"no such file: {loggable(source)}")
    return sources


def _log_event(message: GuildMessage) -> None:
    match message:
        case TrackStartEvent(track=track):
            logger.info("playing {}", track.title or track.id)
        case TrackEndEvent(track=track, reason=reason):
            logger.info("{} ended: {}", track.title or track.id, reason)
        case _:
            pass


async def _until_done(playback: RemotePlayback, discord: Discord) -> str | None:
    """Wait for the item to end; why the whole run must stop, if it must."""
    finished = asyncio.Event()
    playback.when_finished(finished.set)
    gateway = discord.gateway.ended()
    waits = (
        gateway,
        asyncio.ensure_future(finished.wait()),
        asyncio.ensure_future(playback.lost.wait()),
    )
    try:
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            _ = wait.cancel()
    if gateway in done:
        return f"Discord is gone: {gateway.exception() or 'the gateway closed'}"
    return playback.controls.failure if playback.lost.is_set() else None


async def _play_all(voice: LinkVoiceSession, options: PlayOptions) -> int:
    """Play the sources in order on one stream; the exit code."""
    items = [media(source) for source in options.sources]
    gapless = options.loop and len(items) == 1
    order: Iterator[Media] = itertools.cycle(items) if options.loop else iter(items)
    item = next(order)
    opener = (
        voice.open_go_live(item, plan=options.plan, repeat=gapless)
        if options.go_live
        else voice.open_audio(item, repeat=gapless)
    )
    failed = failed_in_a_row = 0
    async with opener as playback:
        while True:
            stop = await _until_done(playback, voice.discord)
            if stop is not None:
                logger.error("stopping: {}", stop)
                return EXIT_FAILED
            failure = playback.controls.failure
            if failure is None:
                failed_in_a_row = 0
            else:
                logger.warning("could not play {}: {}", item.title, failure)
                failed += 1
                failed_in_a_row += 1
            following = next(order, None)
            if following is None or failed_in_a_row >= len(items):
                break
            item = following
            playback.play(item)
    if failed:
        logger.error("{} of the sources could not be played", failed)
        return EXIT_FAILED
    logger.info("played everything")
    return 0


async def play_sources(options: PlayOptions) -> int:
    """Start the player, join the channel, play every source in order, and leave."""
    user_id = user_id_of(options.token.get_secret_value())
    async with StrawLink(options.player) as link:
        await link.start(user_id)
        async with Discord(options.token) as discord:
            voice = await link.join(discord, options.channel, options.guild)
            unsubscribe = link.client.subscribe(voice.player_id, _log_event)
            try:
                return await _play_all(voice, options)
            finally:
                unsubscribe()
                await voice.leave()


async def show_info(player: Path | None) -> str:
    """Start the player and return what `/v1/info` says, as JSON."""
    process = PlayerProcess(player)
    try:
        info = await process.start()
    finally:
        await process.stop()
    return info.model_dump_json(by_alias=True, indent=2)


def run[T](work: Callable[[], Coroutine[object, object, T]]) -> T:
    """Run `work`, stopping it (and letting it clean up) when told to end."""

    async def main() -> T:
        task = asyncio.ensure_future(work())
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(number, task.cancel)
        return await task

    try:
        return asyncio.run(main())
    except asyncio.CancelledError:
        logger.info("stopped")
        raise SystemExit(0) from None
    except FAILURES as exc:
        raise click.ClickException(loggable(str(exc) or type(exc).__name__)) from exc


player_option = click.option(
    "--player",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help=f"The straw-player binary (default: ${BINARY_ENV}, then PATH).",
)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-v", "--verbose", count=True, help="More detail: -v debug, -vv trace.")
@click.option("-q", "--quiet", is_flag=True, help="Only warnings and errors.")
def main(verbose: int, quiet: bool) -> None:
    """Drive Straw Player: it sends the media, Straw Link talks to Discord."""
    steps = 0 if quiet else CLI_VERBOSITY_FLOOR + verbose
    configure_logging(level_for_verbosity(steps))


@main.command(context_settings={"show_default": True})
@click.argument("sources", nargs=-1, required=True, callback=check_sources)
@click.option("--channel", required=True, metavar="ID", help="The voice channel.")
@click.option("--guild", metavar="ID", help="Its guild (looked up when left out).")
@click.option("--go-live", is_flag=True, help="Go Live, with picture and sound.")
@click.option(
    "--width",
    type=click.IntRange(min=16),
    default=DEFAULT_WIDTH,
    help="Go Live's width.",
)
@click.option(
    "--height",
    type=click.IntRange(min=16),
    default=DEFAULT_HEIGHT,
    help="Go Live's height.",
)
@click.option(
    "--fps", type=click.IntRange(min=1), default=DEFAULT_FPS, help="Go Live's rate."
)
@click.option(
    "--bitrate",
    type=click.IntRange(min=1),
    default=DEFAULT_BITRATE,
    help="Go Live's video bitrate, in bits per second.",
)
@click.option("--loop", is_flag=True, help="Start over after the last source.")
@click.option(
    "--token-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help=f"A file holding the Discord token (default: ${TOKEN_ENV}).",
)
@player_option
def play(
    sources: tuple[str, ...],
    channel: str,
    guild: str | None,
    go_live: bool,
    width: int,
    height: int,
    fps: int,
    bitrate: int,
    loop: bool,
    token_file: Path | None,
    player: Path | None,
) -> None:
    """Play SOURCES (files or direct http(s) links) in order, then leave.

    The player picks its encoder from the device survey in $STRAW_SURVEY, if set.
    """
    options = PlayOptions(
        sources=sources,
        channel=channel,
        guild=guild,
        go_live=go_live,
        plan=PlanPatch(width=width, height=height, fps=fps, bitrate=bitrate),
        loop=loop,
        player=player,
        token=read_token(token_file),
    )
    sys.exit(run(lambda: play_sources(options)))


@main.command()
@player_option
def info(player: Path | None) -> None:
    """Start the player and print what it says about itself."""
    click.echo(run(lambda: show_info(player)))
