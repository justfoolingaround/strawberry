"""`strawberry-cli SOURCE`: stream one source into a voice channel."""

import asyncio
import contextlib
import faulthandler
import io
import shlex
from pathlib import Path

import click
import uvloop

from strawberry.app.headless import SourceRefused, StreamRequest, play_once
from strawberry.app.log import get_logger
from strawberry.app.log_options import start_logging
from strawberry.app.settings import ConfigError, Configuration, load_configuration
from strawberry.app.settings.loader import require_token
from strawberry.app.settings.schema import Wire
from strawberry.app.wire import UnknownCodec, apply_wire
from strawberry_cli import __version__
from strawberry_cli.constants import TRACE_VERBOSITY
from strawberry_cli.options import command_options

logger = get_logger("cli")


def split_ffmpeg_args(values: tuple[str, ...]) -> tuple[str, ...]:
    """Each --ffmpeg-arg is quoted on the command line (it starts with a dash),
    so unpack it here rather than making callers repeat the option."""
    return tuple(piece for value in values for piece in shlex.split(value))


def parse_payload_types(overrides: tuple[str, ...]) -> dict[str, int]:
    found: dict[str, int] = {}
    for override in overrides:
        name, _, value = override.partition("=")
        try:
            found[name] = int(value)
        except ValueError:
            raise click.BadParameter(f"--pt {override!r}: not name=number") from None
    return found


def effective_wire(
    configured: Wire,
    *,
    rtx: bool | None,
    video_extension: bool | None,
    region: str | None,
    ffmpeg_args: tuple[str, ...],
    payload_types: tuple[str, ...],
    no_rich_extension: bool,
) -> Wire:
    """The `wire` section with the command line over it."""
    chosen = {
        "rtx": rtx,
        "video_extension": video_extension,
        "region": region,
        "rich_extension": False if no_rich_extension else None,
        "ffmpeg_args": split_ffmpeg_args(ffmpeg_args) or None,
    }
    update: dict[str, object] = {k: v for k, v in chosen.items() if v is not None}
    if payload_types:
        update["payload_types"] = {
            **configured.payload_types,
            **parse_payload_types(payload_types),
        }
    return configured.model_copy(update=update)


def build_request(
    configuration: Configuration,
    wire: Wire,
    *,
    source: str,
    mode: str | None,
    use_ytdlp: bool,
    codec: str | None,
    profile: str | None,
    preview: bool,
    dump_rtp: bool,
    channel_id: str | None,
    guild_id: str | None,
) -> StreamRequest:
    channel = channel_id or configuration.voice.channel_id
    if not channel:
        raise click.UsageError(
            "no voice channel: give --channel-id or set voice.channel_id"
        )
    return StreamRequest.model_validate(
        {
            "source": source,
            "mode": mode or "stream",
            "codec": (codec or configuration.stream.codec).upper(),
            "profile": (profile or configuration.stream.profile).lower(),
            "ytdlp": use_ytdlp,
            "rtx": wire.rtx,
            "video_extension": wire.video_extension,
            "ffmpeg_args": wire.ffmpeg_args,
            "preview": preview,
            "dump_rtp": dump_rtp,
            "channel_id": channel,
            "guild_id": guild_id or configuration.voice.guild_id,
            "region": wire.region,
        }
    )


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@command_options
@click.version_option(__version__)
def main(
    source: str,
    config_path: Path | None,
    mode: str | None,
    use_ytdlp: bool,
    rtx: bool | None,
    channel_id: str | None,
    guild_id: str | None,
    region: str | None,
    encoder: str | None,
    profile: str | None,
    codec: str | None,
    video_extension: bool | None,
    ffmpeg_args: tuple[str, ...],
    preview: bool,
    dump_rtp: bool,
    payload_types: tuple[str, ...],
    no_rich_rtp_extension: bool,
    verbose: int,
    log_file: Path | None,
    log_json: bool,
    log_addresses: bool,
) -> None:
    """Stream SOURCE into Discord, encrypted with DAVE."""
    with contextlib.suppress(io.UnsupportedOperation):
        faulthandler.enable()
    try:
        configuration, _ = load_configuration(config_path)
        token = require_token(configuration)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    _ = start_logging(
        configuration.logging,
        verbose=max(verbose, TRACE_VERBOSITY) if dump_rtp else verbose,
        log_file=log_file,
        log_json=log_json,
        log_addresses=log_addresses,
    )
    if encoder:
        logger.warning("--encoder {} is ignored: it never selected anything", encoder)
    wire = effective_wire(
        configuration.wire,
        rtx=rtx,
        video_extension=video_extension,
        region=region,
        ffmpeg_args=ffmpeg_args,
        payload_types=payload_types,
        no_rich_extension=no_rich_rtp_extension,
    )
    try:
        apply_wire(wire)
    except UnknownCodec as exc:
        raise click.BadParameter(str(exc)) from exc
    request = build_request(
        configuration,
        wire,
        source=source,
        mode=mode,
        use_ytdlp=use_ytdlp,
        codec=codec,
        profile=profile,
        preview=preview,
        dump_rtp=dump_rtp,
        channel_id=channel_id,
        guild_id=guild_id,
    )
    try:
        asyncio.run(play_once(token, request), loop_factory=uvloop.new_event_loop)
    except SourceRefused as exc:
        raise click.ClickException(str(exc)) from exc
