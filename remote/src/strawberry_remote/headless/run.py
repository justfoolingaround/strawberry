"""Join a channel, play one source, leave."""

import asyncio
import contextlib
from importlib import resources

from strawberry_remote.core.facade import Strawberry, open_source
from strawberry_remote.core.media.source import Source, SourceUnavailable
from strawberry_remote.ext.registry import Extensions, load_extensions
from strawberry_remote.headless.request import StreamRequest
from strawberry_remote.log import get_logger
from strawberry_remote.sources import extension_resolver

logger = get_logger("headless")

PREVIEW_ASSET = "preview.png"


class SourceRefused(Exception):
    """The source cannot be played; the message says why."""


def _preview_image() -> bytes:
    package = resources.files("strawberry_remote.headless")
    return package.joinpath(PREVIEW_ASSET).read_bytes()


async def _acquire(request: StreamRequest, extensions: Extensions) -> Source:
    """Open the source off the event loop: a lookup runs on this loop, and the
    opening thread waits for it (opening it here would wait on itself)."""
    resolver = extension_resolver(extensions) if request.resolve else None
    try:
        return await asyncio.to_thread(open_source, request.source, resolver=resolver)
    except SourceUnavailable as exc:
        raise SourceRefused(str(exc)) from exc


async def play_once(token: str, request: StreamRequest) -> None:
    async with contextlib.AsyncExitStack() as cleanup:
        extensions = load_extensions()
        _ = cleanup.push_async_callback(extensions.close)
        source = await _acquire(request, extensions)
        _ = cleanup.push_async_callback(asyncio.to_thread, source.discard)
        await _play(token, request, source)


async def _play(token: str, request: StreamRequest, source: Source) -> None:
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
                dump_rtp=request.dump_rtp,
            )
        elif request.mode == "camera":
            await voice.camera(source, codec=request.codec, rtx=request.rtx)
        else:
            await voice.play(source, codec=request.codec, rtx=request.rtx)
