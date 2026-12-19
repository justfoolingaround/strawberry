"""The command line, as a list of options."""

from collections.abc import Callable

import click

from strawberry.app.log_options import log_options
from strawberry.app.quality.plan import codec_names
from strawberry_cli.constants import (
    CODEC_CHOICES_AUTO,
    ENCODER_CHOICES,
    PROFILE_CHOICES,
)

_OPTIONS = (
    click.argument("source", type=str),
    click.option(
        "--config",
        "-c",
        "config_path",
        type=click.Path(path_type=None, dir_okay=False),
        default=None,
        help="The YAML configuration (default: ./strawberry.yaml, or "
        + "$STRAWBERRY_CONFIG).",
    ),
    click.option(
        "--stream",
        "mode",
        flag_value="stream",
        help="Go Live stream: a separate media session (default).",
    ),
    click.option(
        "--camera",
        "mode",
        flag_value="camera",
        help="Publish SOURCE as video in the voice channel, as if a camera were on.",
    ),
    click.option(
        "--audio-only", "mode", flag_value="audio", help="Audio only in the channel."
    ),
    click.option(
        "--yt-dlp",
        "use_ytdlp",
        is_flag=True,
        help="Resolve SOURCE with yt-dlp (accepts ytsearch:... queries).",
    ),
    click.option(
        "--rtx/--no-rtx",
        default=None,
        help="Resend video packets a viewer reports lost (default: wire.rtx).",
    ),
    click.option("--channel-id", default=None, help="Override voice.channel_id."),
    click.option("--guild-id", default=None, help="Override voice.guild_id."),
    click.option("--region", default=None, help="Override wire.region."),
    click.option(
        "--encoder",
        type=click.Choice(ENCODER_CHOICES, case_sensitive=False),
        default=None,
        hidden=True,
        help="Accepted and ignored; kept so old command lines keep working.",
    ),
    click.option(
        "--profile",
        type=click.Choice(PROFILE_CHOICES, case_sensitive=False),
        default=None,
        help="Speed/quality ladder (default: stream.profile).",
    ),
    click.option(
        "--codec",
        type=click.Choice([CODEC_CHOICES_AUTO, *codec_names()], case_sensitive=False),
        default=None,
        help="Video codec (default: stream.codec). H264 is the only one Go Live "
        + "accepts over UDP.",
    ),
    click.option(
        "--video-ext/--no-video-ext",
        "video_extension",
        default=None,
        help="Send the RTP header extension with video (default: "
        + "wire.video_extension).",
    ),
    click.option(
        "--ffmpeg-arg",
        "ffmpeg_args",
        multiple=True,
        help="Extra encoder argument, repeatable. Quote each: "
        + '--ffmpeg-arg "-profile:v 2".',
    ),
    click.option(
        "--preview/--no-preview",
        default=True,
        help="Upload the stream preview image (Go Live only).",
    ),
    click.option(
        "--dump-rtp", is_flag=True, help="Log every RTP packet (implies -vvv)."
    ),
    click.option(
        "--pt",
        "payload_types",
        multiple=True,
        help="Override a video payload type, e.g. --pt av1=96.",
    ),
    click.option(
        "--no-rich-rtp-extension",
        is_flag=True,
        help="Send only the playout-delay extension element, not the full block.",
    ),
)


def command_options[Command: Callable[..., object]](command: Command) -> Command:
    command = log_options(command)
    for option in reversed(_OPTIONS):
        command = option(command)
    return command
