"""Join a channel, play one source, leave."""

from importlib import resources

from strawberry.app.headless.request import StreamRequest
from strawberry.app.log import get_logger
from strawberry.core.facade import Strawberry, open_source
from strawberry.core.media.source import SourceUnavailable

logger = get_logger("headless")

PREVIEW_ASSET = "preview.png"


class SourceRefused(Exception):
    """The source cannot be played; the message says why."""


def _preview_image() -> bytes:
    package = resources.files("strawberry.app.headless")
    return package.joinpath(PREVIEW_ASSET).read_bytes()


async def play_once(token: str, request: StreamRequest) -> None:
    try:
        source = open_source(request.source, ytdlp=request.ytdlp)
    except SourceUnavailable as exc:
        raise SourceRefused(str(exc)) from exc
    async with Strawberry(token) as client:
        guild_id = request.guild_id or await client.guild_of(request.channel_id)
        voice = await client.join(request.channel_id, guild_id, region=request.region)
        logger.info(
            "channel {} region {} mode {}",
            request.channel_id,
            voice.region or "auto",
            request.mode,
        )
        if request.mode == "stream":
            await voice.go_live(
                source,
                codec=request.codec,
                profile=request.profile,
                rtx=request.rtx,
                preview=_preview_image() if request.preview else None,
                video_extension=request.video_extension,
                ffmpeg_args=request.ffmpeg_args,
                dump_rtp=request.dump_rtp,
            )
        elif request.mode == "camera":
            await voice.camera(source, codec=request.codec, rtx=request.rtx)
        else:
            await voice.play(source, codec=request.codec, rtx=request.rtx)
