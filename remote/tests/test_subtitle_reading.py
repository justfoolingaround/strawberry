"""Subtitle files are read whole, within limits, and a failure never says its address."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from strawberry_cord import SubtitleFile, SubtitleStream

from strawberry_remote.subtitles import constants
from strawberry_remote.subtitles.reading import SubtitleUnavailable, read
from strawberry_remote.subtitles.tracks import SubtitleTrack

PARTS = [b"1\n00:00:01,000 --> 00:00:02,000\n", b"Hello ", b"there\n\n"]
SECRET = "sid=SECRET"


def track(location: str, source="extension", kind="srt", **fields) -> SubtitleTrack:
    return SubtitleTrack(
        id="t", label="T", format=kind, source=source, location=location, **fields
    )


async def trickle(request: web.Request) -> web.StreamResponse:
    """Serves a file in pieces, as a torrent does, to who asks with the right header."""
    if request.headers.get("Referer") != "https://site.test/":
        raise web.HTTPForbidden
    response = web.StreamResponse()
    await response.prepare(request)
    for part in PARTS:
        await response.write(part)
        await asyncio.sleep(0.05)
    await response.write_eof()
    return response


@pytest.fixture
async def site():
    app = web.Application()
    app.router.add_get("/sub.srt", trickle)
    async with TestServer(app) as server:
        address = str(server.make_url("/sub.srt")) + f"?{SECRET}"
        yield track(address, headers={"Referer": "https://site.test/"})


async def test_a_file_arriving_in_pieces_is_read_to_the_end(site):
    assert await read(site) == SubtitleFile(data=b"".join(PARTS), format="srt")


async def test_a_file_over_the_limit_is_refused_while_arriving(site, monkeypatch):
    monkeypatch.setattr(constants, "MAX_FILE_BYTES", len(PARTS[0]) + 2)
    with pytest.raises(SubtitleUnavailable, match="too large"):
        await read(site)


async def test_a_refused_download_says_how_but_not_where(site):
    with pytest.raises(SubtitleUnavailable, match="403") as refused:
        await read(site.model_copy(update={"headers": {}}))
    with pytest.raises(SubtitleUnavailable) as unreachable:
        await read(track(f"http://127.0.0.1:9/sub.srt?{SECRET}"))
    for failure in (refused, unreachable):
        assert SECRET not in str(failure.value)
        assert "127.0.0.1" not in str(failure.value)


async def test_files_on_disk_and_streams_inside_the_media(tmp_path, monkeypatch):
    path = tmp_path / "private name.ssa"
    path.write_bytes(b"[Script Info]")
    found = await read(track(str(path), "sidecar", "ssa"))
    assert found == SubtitleFile(data=b"[Script Info]", format="ass")
    assert await read(track("stream:4", "embedded")) == SubtitleStream(index=4)
    with pytest.raises(SubtitleUnavailable, match="No such file") as gone:
        await read(track(str(tmp_path / "private.srt"), "sidecar"))
    assert "private" not in str(gone.value)
    with pytest.raises(SubtitleUnavailable, match="cannot show sup"):
        await read(track(str(path), "sidecar", "sup"))
    monkeypatch.setattr(constants, "MAX_FILE_BYTES", 3)
    with pytest.raises(SubtitleUnavailable, match="too large"):
        await read(track(str(path), "sidecar", "ssa"))
