"""A subtitle file served slowly, as a torrent serves it, is read whole."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from strawberry_remote.subtitles import session
from strawberry_remote.subtitles.session import SubtitleUnavailable

PARTS = [b"1\n00:00:01,000 --> 00:00:02,000\n", b"Hello ", b"there\n\n"]


async def trickle(request: web.Request) -> web.StreamResponse:
    response = web.StreamResponse()
    await response.prepare(request)
    for part in PARTS:
        await response.write(part)
        await asyncio.sleep(0.05)
    await response.write_eof()
    return response


async def serving() -> TestServer:
    app = web.Application()
    app.router.add_get("/sub.srt", trickle)
    return TestServer(app)


async def test_a_subtitle_file_arriving_in_pieces_is_read_to_the_end():
    async with await serving() as server:
        data = await session._download(str(server.make_url("/sub.srt")))
    assert data == b"".join(PARTS)


async def test_a_subtitle_file_over_the_limit_is_refused_while_arriving(monkeypatch):
    monkeypatch.setattr(session, "MAX_FILE_BYTES", len(PARTS[0]) + 2)
    async with await serving() as server:
        with pytest.raises(SubtitleUnavailable, match="too large"):
            await session._download(str(server.make_url("/sub.srt")))


async def test_a_failed_download_names_the_failure_not_the_address():
    with pytest.raises(SubtitleUnavailable) as failure:
        await session._download("http://127.0.0.1:9/sub.srt?token=SECRET")
    assert "SECRET" not in str(failure.value) and "127.0.0.1" not in str(failure.value)
