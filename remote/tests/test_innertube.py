"""YouTube's quick route: names, lengths and playlists without resolving a stream."""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from strawberry_remote.ext.youtube.constants import PLAYER_CLIENTS
from strawberry_remote.ext.youtube.innertube import (
    API_KEY,
    USER_AGENT,
    WEB_CLIENT,
    InnerTube,
    VideoFacts,
    playlist_id_of,
    video_id_of,
)

FIXTURES = Path(__file__).parent / "fixtures" / "innertube"
VIDEO = "keB27GK61cQ"
PLAYLIST = "PLGjplNEQ1it8-0CmoljS5yeV-GlKSUEt0"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.mark.parametrize(
    ("url", "found"),
    [
        (f"https://www.youtube.com/watch?v={VIDEO}&t=5&list=PL1", VIDEO),
        (f"https://youtu.be/{VIDEO}?si=abc", VIDEO),
        (f"https://m.youtube.com/watch?v={VIDEO}", VIDEO),
        (f"https://www.youtube.com/shorts/{VIDEO}", VIDEO),
        (f"https://www.youtube.com/live/{VIDEO}/", VIDEO),
        (f"https://www.youtube.com/embed/{VIDEO}", VIDEO),
        (f"https://example.com/watch?v={VIDEO}", None),
        ("https://www.youtube.com/watch?v=short", None),
        ("https://www.youtube.com/@channel/videos", None),
        ("https://www.youtube.com/playlist?list=PL1", None),
        (f"https://youtu.be/{VIDEO}/", VIDEO),
        (f"https://www.youtube.com/watch/?v={VIDEO}", VIDEO),
        (f"https://WWW.YouTube.com/watch?v={VIDEO}", VIDEO),
        ("https://youtu.be/ab_-cdefghi", "ab_-cdefghi"),
        (f"https://youtu.be/{VIDEO}/extra", VIDEO),
        ("https://youtu.be/ab!!cdefghi", None),
        ("https://www.youtube.com/watch?v=", None),
        ("https://www.youtube.com/watch", None),
        ("https://youtube.com.evil.example/watch?v=" + VIDEO, None),
        ("not a url", None),
    ],
    ids=lambda value: str(value)[-24:],
)
def test_every_way_of_naming_a_video_finds_its_id_and_anything_else_is_left_to_yt_dlp(
    url, found
):
    assert video_id_of(url) == found


def test_only_playlists_browse_can_list_are_taken():
    assert playlist_id_of(f"https://www.youtube.com/playlist?list={PLAYLIST}")
    assert playlist_id_of(f"https://www.youtube.com/watch?v={VIDEO}&list={PLAYLIST}")
    assert playlist_id_of("https://www.youtube.com/playlist?list=RDabc") is None
    assert playlist_id_of("https://www.youtube.com/playlist") is None
    assert playlist_id_of("https://www.youtube.com/playlist?list=") is None
    assert playlist_id_of(f"https://example.com/?list={PLAYLIST}") is None


def answers(*bodies):
    """A handler that gives each request the next of `bodies` (an int is a status)."""
    pending = list(bodies)
    seen = []
    requests = []

    async def handler(request):
        requests.append(request)
        seen.append(await request.json())
        body = pending.pop(0) if len(pending) > 1 else pending[0]
        if isinstance(body, int):
            return web.Response(status=body)
        return web.json_response(body)

    handler.seen = seen
    handler.requests = requests
    return handler


async def ask(route, handler, method, *args, **kwargs):
    """Put the question to `method`, with YouTube's `route` stood in for by a
    local server that answers through `handler`."""
    app = web.Application()
    app.router.add_post(f"/youtubei/v1/{route}", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            tube = InnerTube(session, str(server.make_url("")).rstrip("/"))
            return await getattr(tube, method)(*args, **kwargs)
    finally:
        await server.close()


async def test_a_video_is_named_with_its_length_and_channel():
    handler = answers(fixture("player.json"))
    facts = await ask("player", handler, "video", VIDEO)
    assert facts is not None
    assert facts.title == "never invite a trapper to your minecraft server"
    assert (facts.duration, facts.channel) == (14399.0, "JudeLow")
    assert handler.seen[0]["videoId"] == VIDEO


async def test_a_client_that_is_refused_is_followed_by_the_next():
    handler = answers(
        {"playabilityStatus": {"status": "LOGIN_REQUIRED"}}, fixture("player.json")
    )
    facts = await ask("player", handler, "video", VIDEO)
    assert facts is not None and facts.duration == 14399.0
    clients = [seen["context"]["client"]["clientName"] for seen in handler.seen]
    assert clients == ["IOS", "ANDROID"]


@pytest.mark.parametrize("broken", [500, {"unexpected": True}, {"videoDetails": {}}])
async def test_no_usable_answer_is_none_and_never_an_error(broken):
    assert await ask("player", answers(broken), "video", VIDEO) is None


async def test_a_playlist_is_listed_with_titles_and_lengths():
    listing = await ask("browse", answers(fixture("browse.json")), "playlist", PLAYLIST)
    assert listing is not None and listing.title == "Python Language Full Course (2026)"
    assert [v.url.rsplit("=", 1)[-1] for v in listing.videos] == [
        "t2_Q2BRzeEE",
        "lIId8IDP6TU",
        "qVyvmzFxF_o",
    ]
    assert listing.videos[0].duration == 4939.0 and not listing.truncated


async def test_a_long_playlist_is_followed_page_by_page_and_cut():
    page = fixture("browse.json")
    first = {
        **page,
        "contents": [
            *page["contents"],
            {
                "continuationItemRenderer": {
                    "continuationEndpoint": {"continuationCommand": {"token": "more"}}
                }
            },
        ],
    }
    handler = answers(first, page)
    listing = await ask("browse", handler, "playlist", PLAYLIST, limit=4)
    assert listing is not None and len(listing.videos) == 4 and listing.truncated
    assert handler.seen[1]["continuation"] == "more"


@pytest.mark.parametrize("broken", [500, {"contents": []}])
async def test_a_playlist_it_cannot_read_is_none(broken):
    assert await ask("browse", answers(broken), "playlist", PLAYLIST) is None


async def test_requests_say_who_is_asking_and_what_for():
    player = answers(fixture("player.json"))
    await ask("player", player, "video", VIDEO)
    (request,) = player.requests
    assert dict(request.query) == {"key": API_KEY, "prettyPrint": "false"}
    assert request.headers["User-Agent"] == USER_AGENT
    assert player.seen[0] == {
        "context": {"client": player.seen[0]["context"]["client"]},
        "videoId": VIDEO,
    }
    assert player.seen[0]["context"]["client"]["clientName"] == "IOS"

    page = fixture("browse.json")
    more = {
        **page,
        "contents": [
            *page["contents"],
            {
                "continuationItemRenderer": {
                    "continuationEndpoint": {"continuationCommand": {"token": "t"}}
                }
            },
        ],
    }
    browse = answers(more, page)
    await ask("browse", browse, "playlist", PLAYLIST, limit=100)
    first, second = browse.seen
    assert first == {"context": {"client": WEB_CLIENT}, "browseId": f"VL{PLAYLIST}"}
    assert second == {"context": {"client": WEB_CLIENT}, "continuation": "t"}
    for request in browse.requests:
        assert dict(request.query) == {"key": API_KEY, "prettyPrint": "false"}
        assert request.headers["User-Agent"] == USER_AGENT


@pytest.mark.parametrize(
    ("details", "duration"),
    [
        ({"title": "t", "lengthSeconds": "125"}, 125.0),
        ({"title": "t", "lengthSeconds": 125}, 125.0),
        ({"title": "t", "lengthSeconds": "0"}, None),
        ({"title": "t", "lengthSeconds": "abc"}, None),
        ({"title": "t", "lengthSeconds": 1.5}, None),
        ({"title": "t"}, None),
    ],
    ids=["text", "number", "zero", "junk", "fraction", "absent"],
)
async def test_a_length_is_only_taken_when_it_is_a_whole_number_of_seconds(
    details, duration
):
    facts = await ask("player", answers({"videoDetails": details}), "video", VIDEO)
    assert facts is not None
    assert (facts.title, facts.duration, facts.channel) == ("t", duration, None)


def lockup(video_id, title=None, badge=None, kind="LOCKUP_CONTENT_TYPE_VIDEO"):
    view = {"contentType": kind}
    if video_id is not None:
        view["contentId"] = video_id
    if title is not None:
        view["metadata"] = {"lockupMetadataViewModel": {"content": title}}
    if badge is not None:
        view["contentImage"] = {"thumbnailBadgeViewModel": {"text": badge}}
    return {"lockupViewModel": view}


def browse_page(*lockups, title="A list", token=None):
    page = {"contents": list(lockups)}
    if title is not None:
        page["metadata"] = {"playlistMetadataRenderer": {"title": title}}
    if token is not None:
        page["more"] = {"continuationCommand": {"token": token}}
    return page


async def test_entries_that_are_not_videos_are_skipped_without_ending_the_list():
    page = browse_page(
        lockup("aaaaaaaaaaa", "A", "1:05"),
        lockup("pppppppppp1", "a playlist", kind="LOCKUP_CONTENT_TYPE_PLAYLIST"),
        lockup(None, "no id"),
        lockup("bbbbbbbbbbb", None, None),
        lockup("ccccccccccc", "C", "1:02:03"),
    )
    listing = await ask("browse", answers(page), "playlist", PLAYLIST)
    assert listing is not None and listing.title == "A list"
    assert [(v.url[-11:], v.title, v.duration) for v in listing.videos] == [
        ("aaaaaaaaaaa", "A", 65.0),
        ("bbbbbbbbbbb", None, None),
        ("ccccccccccc", "C", 3723.0),
    ]


async def test_a_playlist_without_a_name_has_none_and_a_bad_length_is_unknown():
    page = browse_page(lockup("aaaaaaaaaaa", "A", "live"), title=None)
    listing = await ask("browse", answers(page), "playlist", PLAYLIST)
    assert listing is not None
    assert listing.title is None
    assert listing.videos[0].duration is None


@pytest.mark.parametrize(
    ("count", "limit", "truncated"),
    [(3, 3, False), (4, 3, True), (2, 3, False)],
)
async def test_a_playlist_is_cut_at_the_limit_and_says_so_only_if_more_remain(
    count, limit, truncated
):
    page = browse_page(*[lockup(f"{i:011d}", f"v{i}") for i in range(count)])
    listing = await ask("browse", answers(page), "playlist", PLAYLIST, limit=limit)
    assert listing is not None
    assert len(listing.videos) == min(count, limit)
    assert listing.truncated is truncated


async def test_paging_stops_once_one_more_than_the_limit_is_known():
    first = browse_page(*[lockup(f"{i:011d}") for i in range(2)], token="next")
    second = browse_page(*[lockup(f"{i + 2:011d}") for i in range(2)], token="more")
    handler = answers(first, second, browse_page(lockup("zzzzzzzzzzz")))
    listing = await ask("browse", handler, "playlist", PLAYLIST, limit=2)
    assert listing is not None and listing.truncated and len(listing.videos) == 2
    assert len(handler.seen) == 2, "a third page would only be wasted time"


async def test_a_client_that_errors_is_followed_by_the_next_too():
    handler = answers(500, fixture("player.json"))
    facts = await ask("player", handler, "video", VIDEO)
    assert facts is not None and facts.channel == "JudeLow"
    assert len(handler.seen) == 2


async def test_a_title_or_id_that_is_not_text_is_not_taken():
    page = browse_page(
        lockup("aaaaaaaaaaa", 7, "1:05"),
        lockup(1234, "numeric id"),
        title=None,
    )
    page["metadata"] = {"playlistMetadataRenderer": {"title": 5}}
    listing = await ask("browse", answers(page), "playlist", PLAYLIST)
    assert listing is not None and listing.title is None
    assert [(v.url[-11:], v.title) for v in listing.videos] == [("aaaaaaaaaaa", None)]


async def test_the_video_youtube_offers_up_next_is_found_with_its_title():
    handler = answers(fixture("next.json"))
    found = await ask("next", handler, "up_next", VIDEO)
    assert found is not None
    assert found.url == "https://www.youtube.com/watch?v=aBcDeFgHiJk"
    assert found.title == "The follow-up video"
    assert handler.seen[0]["videoId"] == VIDEO
    assert handler.seen[0]["context"]["client"] == WEB_CLIENT


@pytest.mark.parametrize(
    "answer",
    [
        500,
        {"unexpected": True},
        {"contents": {"autoplay": {"sets": [{"autoplayVideo": {}}]}}},
        {"x": {"autoplayVideo": {"watchEndpoint": {"videoId": "bad id!"}}}},
        {"x": {"autoplayVideo": {"watchEndpoint": {"videoId": VIDEO}}}},
    ],
    ids=["refused", "unrelated", "no-video", "not-an-id", "offers-itself"],
)
async def test_no_usable_up_next_is_none_and_never_an_error(answer):
    assert await ask("next", answers(answer), "up_next", VIDEO) is None


@pytest.mark.parametrize(
    "marker",
    [
        {"isLive": True},
        {"isLiveContent": True},
        {"isShort": True},
        {"isShorts": True},
        {"reelWatchEndpoint": {}},
        {"shortsLockupViewModel": {}},
        {"style": "LIVE"},
        {"style": "BADGE_STYLE_TYPE_LIVE_NOW"},
        {"webPageType": "WEB_PAGE_TYPE_SHORTS"},
        {"style": "SHORTS"},
        {"url": "/shorts/aBcDeFgHiJk"},
        {"url": "/live/aBcDeFgHiJk"},
    ],
)
@pytest.mark.parametrize("location", ["autoplayVideo", "playerOverlayAutoplayRenderer"])
async def test_autoplay_skips_live_and_short_recommendations(marker, location):
    answer = {"autoplayVideo": {"watchEndpoint": {"videoId": "aBcDeFgHiJk"}}}
    answer.setdefault(location, {}).update(marker)
    assert await ask("next", answers(answer), "up_next", VIDEO) is None


async def test_playlist_video_does_not_start_unrelated_recommendations():
    from unittest.mock import AsyncMock

    from strawberry_remote.ext.youtube.extension import YouTubeExtension

    tube = AsyncMock()
    extension = YouTubeExtension(tube)
    assert await extension.following(f"https://youtu.be/{VIDEO}?list=RD123") is None
    tube.up_next.assert_not_awaited()
    tube.up_next.return_value = None
    assert await extension.following(f"https://youtu.be/{VIDEO}") is None
    tube.up_next.assert_awaited_once_with(VIDEO)


async def test_repeated_playlist_token_cannot_loop():
    handler = answers({"continuationCommand": {"token": "same"}})
    assert await ask("browse", handler, "playlist", PLAYLIST) is None
    assert len(handler.seen) == 2


def details(**flags):
    return {"videoDetails": {"title": "T", "lengthSeconds": "60", **flags}}


@pytest.mark.parametrize(
    ("flags", "live"),
    [
        ({}, False),
        ({"isLive": True}, True),
        ({"isUpcoming": True}, True),
        ({"isLiveContent": True}, False),
    ],
    ids=["a video", "on the air", "scheduled", "a finished broadcast"],
)
async def test_a_video_says_whether_it_is_live(flags, live):
    facts = await ask("player", answers(details(**flags)), "video", VIDEO)
    assert facts is not None and facts.live is live


async def asked_twice(handler, first, second):
    app = web.Application()
    app.router.add_post("/youtubei/v1/player", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            tube = InnerTube(session, str(server.make_url("")).rstrip("/"))
            return await tube.video(first), await tube.video(second)
    finally:
        await server.close()


async def test_a_videos_facts_are_kept_so_playing_it_after_queueing_asks_nothing():
    handler = answers(details())
    one, again = await asked_twice(handler, VIDEO, VIDEO)
    assert one == again and len(handler.requests) == 1


async def test_another_video_and_a_failed_answer_are_asked_again():
    handler = answers(details())
    _ = await asked_twice(handler, VIDEO, "otherVideo1")
    assert len(handler.requests) == 2
    refused = answers(500)
    nothing, still = await asked_twice(refused, VIDEO, VIDEO)
    assert nothing is None and still is None
    assert len(refused.requests) > len(PLAYER_CLIENTS), "a failure is not kept"


class Looker:
    """Stands in for the yt-dlp service: records each lookup, fails a quick one
    when told to."""

    def __init__(self, *, quick_fails: bool = False) -> None:
        self.quick_fails = quick_fails
        self.asked: list[bool] = []

    def streams(self, url, *, max_height, finished=False):
        from strawberry_remote.ext.api import ExtensionError, Streams

        self.asked.append(finished)
        if finished and self.quick_fails:
            raise ExtensionError("No video formats found")
        return Streams(video="https://v.example/video")


def youtube(facts, looker):
    from unittest.mock import AsyncMock

    from strawberry_remote.ext.youtube.extension import YouTubeExtension

    tube = AsyncMock()
    if isinstance(facts, BaseException):
        tube.video.side_effect = facts
    else:
        tube.video.return_value = facts
    extension = YouTubeExtension(tube)
    extension._yt_dlp = looker
    return extension


@pytest.mark.parametrize(
    ("facts", "quick"),
    [
        (VideoFacts(title="T"), True),
        (VideoFacts(title="T", live=True), False),
        (None, False),
        (TimeoutError(), False),
    ],
    ids=["finished", "live", "nobody says", "no answer"],
)
async def test_only_a_video_known_not_to_be_live_is_looked_up_quickly(facts, quick):
    looker = Looker()
    found = await youtube(facts, looker).streams(
        f"https://youtu.be/{VIDEO}", max_height=1080
    )
    assert found is not None and looker.asked == [quick]


async def test_a_link_without_a_video_is_looked_up_in_full():
    looker = Looker()
    _ = await youtube(VideoFacts(title="T"), looker).streams(
        "https://www.youtube.com/@channel/live", max_height=1080
    )
    assert looker.asked == [False]


async def test_a_quick_lookup_that_fails_is_done_again_in_full():
    looker = Looker(quick_fails=True)
    found = await youtube(VideoFacts(title="T"), looker).streams(
        f"https://youtu.be/{VIDEO}", max_height=1080
    )
    assert found is not None and looker.asked == [True, False], (
        "YouTube said finished but went live: the full lookup still plays it"
    )


async def test_with_the_quick_lookup_off_every_video_is_looked_up_in_full():
    from strawberry_remote.ext.youtube.settings import YouTubeSettings

    looker = Looker()
    extension = youtube(VideoFacts(title="T"), looker)
    extension.configure(YouTubeSettings(quick_lookup=False))
    _ = await extension.streams(f"https://youtu.be/{VIDEO}", max_height=1080)
    assert looker.asked == [False]
