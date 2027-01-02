"""Offline Twitch discovery, metadata and standalone playback addresses."""

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from strawberry_remote.errors import CommandError
from strawberry_remote.ext.api import ExtensionError, ListedVideo, MediaInfo, SearchHit
from strawberry_remote.ext.registry import Extensions, discovered
from strawberry_remote.ext.twitch.constants import CLIENT_ID, HASHES, SITE
from strawberry_remote.ext.twitch.extension import TwitchExtension
from strawberry_remote.ext.twitch.info import About, ChannelPanel, ScheduledStream
from strawberry_remote.ext.twitch.info import Link as InfoLink
from strawberry_remote.ext.twitch.links import Link, parse
from strawberry_remote.ext.twitch.operations import Recommendations
from strawberry_remote.search.service import Search

from .support.extensions import found

FIXTURE = Path(__file__).parent / "fixtures" / "twitch" / "suggestions.json"


class Twitch:
    """A stand-in for gql.twitch.tv that records what it is asked."""

    def __init__(self, answer=None, status=200):
        self.answer = json.loads(FIXTURE.read_text()) if answer is None else answer
        self.status = status
        self.by_operation: dict[str, object] = {}
        self.asked: list[tuple[dict, object]] = []

    async def handle(self, request):
        self.asked.append((dict(request.headers), await request.json()))
        body = self.asked[-1][1]
        if self.by_operation:
            return web.json_response(
                [
                    self.by_operation.get(op["operationName"], {"data": None})
                    for op in body
                ],
                status=self.status,
            )
        return web.json_response(
            self.answer() if callable(self.answer) else self.answer, status=self.status
        )

    def operations(self):
        """Every operation asked, in order, as (name, variables)."""
        return [
            (op["operationName"], op["variables"])
            for _, body in self.asked
            for op in (body if isinstance(body, list) else [body])
        ]


@pytest.fixture
async def twitch():
    fake = Twitch()
    app = web.Application()
    app.router.add_post("/gql", fake.handle)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        fake.client = TwitchExtension(fake.url)
        try:
            yield fake
        finally:
            await fake.client.close()
            for headers, body in fake.asked:
                assert headers["Client-Id"] == CLIENT_ID
                assert set(map(str.lower, headers)) <= {
                    "host",
                    "accept",
                    "accept-encoding",
                    "user-agent",
                    "content-length",
                    "content-type",
                    "client-id",
                    "referer",
                    "origin",
                }
                for query in body if isinstance(body, list) else [body]:
                    assert (
                        query["extensions"]["persistedQuery"]["sha256Hash"]
                        == HASHES[query["operationName"]]
                    )


async def test_the_question_is_the_search_boxs_own_persisted_query(twitch):
    await twitch.client.search("fern", limit=5)
    headers, body = twitch.asked[-1]
    assert headers["Client-Id"] == CLIENT_ID
    assert "Client-Integrity" not in headers and "X-Device-Id" not in headers
    (operation,) = body
    assert operation["operationName"] == "SearchTray_SearchSuggestions"
    assert operation["extensions"]["persistedQuery"] == {
        "version": 1,
        "sha256Hash": HASHES["SearchTray_SearchSuggestions"],
    }
    assert operation["variables"]["queryFragment"] == "fern"
    assert operation["variables"]["withOfflineChannelContent"] is True
    assert operation["variables"]["requestID"]


async def test_channels_and_categories_come_back_with_what_a_row_shows(twitch):
    hits = await twitch.client.search("fern", limit=10)
    assert [h.url for h in hits] == [
        "https://www.twitch.tv/fern",
        "https://www.twitch.tv/fern_two",
        "https://www.twitch.tv/directory/category/fern-forest",
    ]
    live, offline, category = hits
    assert category.playable and category.title == "Fern Forest"
    assert twitch.client.multiple(category.url)
    assert live == SearchHit(
        source="twitch",
        url="https://www.twitch.tv/fern",
        title="Fern",
        channel=live.channel,
        live=True,
        thumbnail=live.thumbnail,
        detail=live.detail,
    )
    assert live.channel and live.thumbnail.startswith("https://")
    assert live.detail.startswith("Just Chatting · ") and "watching" in live.detail
    assert offline.live is False and offline.playable is False
    assert offline.detail == "Offline"
    assert live.playable is True
    assert offline.channel is None


async def test_no_more_than_the_limit_come_back(twitch):
    assert len(await twitch.client.search("fern", limit=1)) == 1


@pytest.mark.parametrize(
    "answer",
    [
        [{"data": None}],
        [{"data": {"searchSuggestions": None}}],
        [{"data": {"searchSuggestions": {"edges": []}}}],
        [{"data": {"searchSuggestions": {"edges": [{"node": None}]}}}],
    ],
)
async def test_an_answer_with_no_channels_is_no_hits(twitch, answer):
    twitch.answer = answer
    assert await twitch.client.search("x", limit=3) == []


@pytest.mark.parametrize("answer", [[], {"data": None}, "text"])
async def test_an_answer_that_is_not_a_list_of_answers_is_unavailable(twitch, answer):
    twitch.answer = answer
    with pytest.raises(ExtensionError):
        await twitch.client.search("x", limit=3)


async def test_a_channel_without_a_login_is_skipped(twitch):
    twitch.answer = [
        {
            "data": {
                "searchSuggestions": {
                    "edges": [
                        {
                            "node": {
                                "text": "Nameless",
                                "content": {"__typename": "SearchSuggestionChannel"},
                            }
                        }
                    ]
                }
            }
        }
    ]
    assert await twitch.client.search("x", limit=3) == []


async def test_twitch_refusing_is_unavailable(twitch):
    twitch.status = 500
    with pytest.raises(ExtensionError):
        await twitch.client.search("x", limit=3)


async def test_the_search_service_asks_twitch_and_answers_a_bad_gateway_when_it_cannot(
    twitch,
):
    yt_dlp = [
        f
        for f in discovered()
        if f.manifest and f.manifest.id in {"yt-dlp", "stream-proxy"}
    ]
    search = Search(
        Extensions(
            [
                *yt_dlp,
                found(
                    "twitch",
                    lambda: TwitchExtension(twitch.url),
                    requires=("yt-dlp", "stream-proxy"),
                    capabilities=[
                        "metadata",
                        "peek",
                        "listing",
                        "streams",
                        "search",
                        "ytdlp",
                    ],
                    hint="Search Twitch channels",
                    hosts=("twitch.tv",),
                ),
            ]
        )
    )
    try:
        hits = await search.find("twitch", "  fern ", 5)
        assert [h.source for h in hits] == ["twitch", "twitch", "twitch"]
        assert [n for n, _ in twitch.operations()] == [
            "SearchResultsPage_SearchResults",
            "SearchTray_SearchSuggestions",
        ]
        assert twitch.asked[1][1][0]["variables"]["queryFragment"] == "fern"
        twitch.status = 503
        with pytest.raises(CommandError) as caught:
            await search.find("twitch", "fern")
        assert caught.value.status == 502
    finally:
        await search.close()


def fixture(name):
    return json.loads(FIXTURE.with_name(name + ".json").read_text())


@pytest.mark.parametrize(
    ("path", "link", "multiple"),
    [
        ("Fern", Link(kind="channel", key="fern"), False),
        ("videos/101?t=3", Link(kind="video", key="101"), False),
        ("fern/clip/Green-1", Link(kind="clip", key="Green-1"), False),
        ("fern/videos/?filter=archives", Link(kind="videos", key="fern"), True),
        ("fern/clips#top", Link(kind="clips", key="fern"), True),
        (
            "directory/category/fern-forest",
            Link(kind="category", key="fern-forest"),
            True,
        ),
        (
            "directory/game/Fern%20Forest",
            Link(kind="category", key="fern-forest"),
            True,
        ),
        ("directory/category", None, False),
        ("fern/clips/other", None, False),
    ],
)
async def test_addresses(twitch, path, link, multiple):
    url = f"{SITE}/{path}"
    assert parse(url) == link
    assert twitch.client.multiple(url) is multiple
    if not multiple:
        assert await twitch.client.listing(url, limit=2) is None
        assert twitch.client.ytdlp_url(url) == url
    assert twitch.asked == []


@pytest.mark.parametrize("live", [True, False])
async def test_channel(twitch, live):
    twitch.answer = fixture("channel")
    if not live:
        twitch.answer[0]["data"]["userOrError"]["stream"] = None
        twitch.answer[1]["data"]["user"]["stream"] = None
    expected = MediaInfo(
        title="Garden tour · Fern Forest · 1,200 watching" if live else "Garden tour",
        channel="Fern",
        live=live,
    )
    assert await twitch.client.peek(SITE + "/fern") == expected
    assert await twitch.client.metadata(SITE + "/fern") == expected
    shell, metadata = twitch.asked[0][1]
    assert shell["operationName"] == "ChannelShell" and shell["variables"] == {
        "login": "fern"
    }
    assert metadata["operationName"] == "StreamMetadata" and metadata["variables"] == {
        "channelLogin": "fern",
        "includeIsDJ": True,
    }


@pytest.mark.parametrize(
    ("name", "path", "operation", "entries"),
    [
        (
            "videos",
            "fern/videos",
            "FilterableVideoTower_Videos",
            (
                ListedVideo(url=SITE + "/videos/101", title="Day one", duration=3600),
                ListedVideo(url=SITE + "/videos/102", title="Day two", duration=4000),
            ),
        ),
        (
            "clips",
            "fern/clips",
            "ClipsCards__User",
            (
                ListedVideo(
                    url=SITE + "/fern/clip/Green-1", title="Green", duration=12.5
                ),
                ListedVideo(
                    url="https://clips.twitch.tv/Leaf", title="Leaf", duration=17
                ),
            ),
        ),
        (
            "category",
            "directory/game/Fern%20Forest",
            "DirectoryPage_Game",
            (
                ListedVideo(url=SITE + "/fern", title="Garden tour"),
                ListedVideo(url=SITE + "/moss", title="Quiet"),
            ),
        ),
    ],
)
@pytest.mark.parametrize("limit", [0, 1, 2, 5])
async def test_listing(twitch, name, path, operation, entries, limit):
    twitch.answer = fixture(name)
    result = await twitch.client.listing(f"{SITE}/{path}", limit=limit)
    assert result.videos == entries[:limit]
    assert result.truncated is (limit < 2)
    assert all(not twitch.client.multiple(row.url) for row in result.videos)
    (query,) = twitch.asked[0][1]
    assert query["operationName"] == operation
    variables = query["variables"]
    if name == "category":
        assert variables["slug"] == "fern-forest"
        assert variables["options"]["sort"] == "VIEWER_COUNT"
    elif name == "videos":
        assert variables["channelOwnerLogin"] == "fern"
        assert variables["broadcastType"] == "ARCHIVE"
    else:
        assert variables["login"] == "fern"


async def test_cursor(twitch):
    first = fixture("videos")
    page = first[0]["data"]["user"]["videos"]
    page["pageInfo"]["hasNextPage"] = True
    page["edges"].pop()
    replies = iter([first, fixture("videos")])
    twitch.answer = replies.__next__
    result = await twitch.client.listing(SITE + "/fern/videos", limit=2)
    assert [row.title for row in result.videos] == ["Day one", "Day two"]
    assert not result.truncated
    assert twitch.asked[1][1][0]["variables"]["cursor"] == "first"


async def test_more_without_cursor(twitch):
    twitch.answer = fixture("clips")
    twitch.answer[0]["data"]["user"]["clips"]["pageInfo"]["hasNextPage"] = True
    assert (await twitch.client.listing(SITE + "/fern/clips", limit=5)).truncated
    assert len(twitch.asked) == 1


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (200, {"message": "IntegrityCheckFailed"}),
        (200, {"extensions": {"code": "UNAUTHENTICATED"}}),
        (401, {}),
        (403, {}),
    ],
)
async def test_browser_check(twitch, status, error):
    twitch.status = status
    twitch.answer = [{"errors": [error]}]
    with pytest.raises(
        ExtensionError,
        match="Twitch asked for a browser check, so this cannot be listed from here",
    ):
        await twitch.client.listing(SITE + "/fern/videos", limit=2)
    assert len(twitch.asked) == 1


async def test_changed_shapes(twitch):
    twitch.answer = [{"data": {"user": {"videos": {"edges": "changed"}}}}]
    with pytest.raises(ExtensionError, match="unexpected answer"):
        await twitch.client.listing(SITE + "/fern/videos", limit=2)
    twitch.answer = [{"data": None}, {"data": {"user": None}}]
    assert await twitch.client.peek(SITE + "/fern") is None
    twitch.answer = fixture("suggestions")
    content = twitch.answer[0]["data"]["searchSuggestions"]["edges"][2]["node"][
        "content"
    ]
    content["game"]["viewersCount"] = 300
    assert (await twitch.client.search("fern", limit=3))[-1].detail == "300 watching"


@pytest.mark.parametrize(
    ("path", "field", "operation", "duration"),
    [
        ("videos/101", "video", "VideoMetadata", "lengthSeconds"),
        ("fern/clip/Green-1", "clip", "ClipFeedLandedClip", "durationSeconds"),
    ],
)
async def test_recording(twitch, path, field, operation, duration):
    twitch.answer = [{"data": {field: {"title": "Replay", duration: 42}}}]
    assert await twitch.client.metadata(f"{SITE}/{path}") == MediaInfo(
        title="Replay", duration=42
    )
    assert twitch.asked[0][1][0]["operationName"] == operation


async def test_unbatched_authorization_failure(twitch):
    twitch.answer = {"errors": [{"message": "Unauthorized"}]}
    with pytest.raises(ExtensionError, match="browser check"):
        await twitch.client.search("fern", limit=1)
    assert [n for n, _ in twitch.operations()] == [
        "SearchResultsPage_SearchResults",
        "SearchTray_SearchSuggestions",
    ]


async def test_category_slug_from_twitch_takes_precedence_over_localized_text(twitch):
    node = twitch.answer[0]["data"]["searchSuggestions"]["edges"][2]["node"]
    node["text"] = "The Woods"
    node["content"]["channelsCount"] = 1200
    hit = (await twitch.client.search("fern", limit=3))[-1]
    assert hit.url == SITE + "/directory/category/fern-forest"
    assert hit.detail == "1,200 channels"
    twitch.answer = fixture("category")
    listing = await twitch.client.listing(hit.url, limit=1)
    assert listing.videos[0].url == SITE + "/fern"
    assert listing.truncated


async def test_manifest_matches_implementation(twitch):
    from strawberry_remote.ext.registry import implemented

    manifest = next(
        f.manifest for f in discovered() if f.manifest and f.manifest.id == "twitch"
    )
    assert manifest.capabilities == implemented(twitch.client)
    assert manifest.hosts == ("twitch.tv",)


async def test_playback_uses_the_attached_service(twitch):
    from unittest.mock import Mock

    from strawberry_remote.ext.api import Streams
    from strawberry_remote.ext.streamproxy.service import StreamProxy
    from strawberry_remote.ext.twitch.ads import TwitchAds
    from strawberry_remote.ext.yt_dlp.extension import YtDlp

    playback = Mock()
    playback.streams.return_value = Streams(video="https://example.org/live")
    proxy = Mock()
    proxy.wrap.side_effect = lambda found, segments, follow=False: found.model_copy(
        update={"video": "http://127.0.0.1:1/local"}
    )
    host = Mock()
    host.service.side_effect = lambda extension, kind: {
        "yt-dlp": playback,
        "stream-proxy": proxy,
    }[extension]
    twitch.client.attach(host)
    assert [c.args for c in host.service.call_args_list] == [
        ("yt-dlp", YtDlp),
        ("stream-proxy", StreamProxy),
    ]
    for path in ("fern", "videos/101", "fern/clip/Green-1"):
        url = f"{SITE}/{path}"
        found = await twitch.client.streams(url, max_height=720)
        assert found is not None and found.video == "http://127.0.0.1:1/local", (
            "what yt-dlp found is served through the proxy"
        )
        playback.streams.assert_called_with(url, max_height=720)
        assert isinstance(proxy.wrap.call_args.args[1], TwitchAds), (
            "with Twitch's own ad rules"
        )
    assert [n for n, _ in twitch.operations()] == ["PlaybackAccessToken"], (
        "only the channel asked Twitch (for its live token); recordings and clips"
        " go straight to yt-dlp"
    )


# -- more of the channel: clips by period, categories, about, panels, schedule ---------


def operation(twitch, name):
    """The variables of the last `name` operation asked."""
    return next(v for n, v in reversed(twitch.operations()) if n == name)


@pytest.mark.parametrize(
    ("url", "kind", "key", "period"),
    [
        ("fern/clips", "clips", "fern", None),
        ("fern/clips?range=24hr", "clips", "fern", "24hr"),
        ("fern/clips?filter=clips&range=all", "clips", "fern", "all"),
        ("fern/videos?filter=clips&range=30d", "clips", "fern", "30d"),
        ("fern/videos/?filter=clips", "clips", "fern", None),
        ("fern/clips?range=forever", "clips", "fern", None),
        ("fern/videos?filter=all&range=7d", "videos", "fern", None),
    ],
)
def test_a_clips_address_carries_its_period(url, kind, key, period):
    assert parse("https://www.twitch.tv/" + url) == Link(
        kind=kind, key=key, period=period
    )


@pytest.mark.parametrize(
    ("url", "sent"),
    [
        ("fern/clips", "LAST_WEEK"),
        ("fern/clips?range=24hr", "LAST_DAY"),
        ("fern/clips?range=7d", "LAST_WEEK"),
        ("fern/clips?range=30d", "LAST_MONTH"),
        ("fern/videos?filter=clips&range=all", "ALL_TIME"),
    ],
)
async def test_a_channels_top_clips_are_asked_for_by_the_period_in_the_address(
    twitch, url, sent
):
    twitch.answer = fixture("clips")
    listing = await twitch.client.listing(SITE + "/" + url, limit=1)
    variables = operation(twitch, "ClipsCards__User")
    assert variables["criteria"] == {"filter": sent}
    assert variables["login"] == "fern" and variables["limit"] == 20
    assert [v.title for v in listing.videos] == ["Green"]


async def test_clips_are_paged_twenty_at_a_time_however_few_are_wanted(twitch):
    twitch.answer = fixture("clips")
    await twitch.client.listing(SITE + "/fern/clips", limit=2)
    assert operation(twitch, "ClipsCards__User")["limit"] == 20


async def test_a_category_is_listed_with_the_full_recommendation_context(twitch):
    twitch.answer = fixture("category")
    await twitch.client.listing(SITE + "/directory/category/fern-forest", limit=5)
    variables = operation(twitch, "DirectoryPage_Game")
    assert variables["slug"] == "fern-forest"
    options = variables["options"]
    assert options["sort"] == "VIEWER_COUNT"
    assert options["recommendationsContext"] == {"platform": "web"}
    assert options["tags"] == [] and options["broadcasterLanguages"] == []
    assert options["systemFilters"] == [] and options["freeformTags"] is None
    assert options["requestID"]


async def test_a_category_can_be_listed_in_one_language(twitch):
    twitch.client._recommendations = Recommendations(languages=("en",))
    twitch.answer = fixture("category")
    await twitch.client.listing(SITE + "/directory/category/fern-forest", limit=5)
    assert operation(twitch, "DirectoryPage_Game")["options"][
        "broadcasterLanguages"
    ] == ["en"]


async def test_about_a_channel_gives_its_bio_followers_links_and_team(twitch):
    twitch.answer = fixture("about")
    about = await twitch.client.about("FERN")
    assert operation(twitch, "ChannelRoot_AboutPanel") == {
        "channelLogin": "fern",
        "skipSchedule": False,
    }
    assert about == About(
        id="7001",
        login="fern",
        display_name="Fern",
        description="Gardening, slowly.",
        followers=12345,
        partner=True,
        affiliate=False,
        links=(
            InfoLink(title="Fern on YouTube", url="https://youtube.example/fern"),
            InfoLink(title="twitter", url="https://x.example/fern"),
        ),
        team="Leafy Folk",
    )


async def test_a_channel_that_does_not_exist_has_no_about(twitch):
    twitch.answer = [{"data": {"user": None}}]
    assert await twitch.client.about("nobody") is None


async def test_the_panels_are_found_through_the_channels_id(twitch):
    twitch.by_operation = {
        "ChannelRoot_AboutPanel": fixture("about")[0],
        "ChannelPanels": fixture("panels")[0],
    }
    panels = await twitch.client.panels("fern")
    assert [n for n, _ in twitch.operations()] == [
        "ChannelRoot_AboutPanel",
        "ChannelPanels",
    ]
    assert operation(twitch, "ChannelPanels") == {"id": "7001"}
    assert panels == (
        ChannelPanel(
            id="p1",
            kind="DEFAULT",
            title="Rules",
            description="Be kind",
            link="https://example.org/rules",
            image="https://static.example/rules.png",
        ),
        ChannelPanel(
            id="p2", kind="DEFAULT", title=None, description=None, link=None, image=None
        ),
    )


async def test_no_panels_for_a_channel_that_is_not_there(twitch):
    twitch.answer = [{"data": {"user": None}}]
    assert await twitch.client.panels("nobody") == ()
    assert [n for n, _ in twitch.operations()] == ["ChannelRoot_AboutPanel"]


async def test_a_schedule_is_the_streams_planned_between_two_instants(twitch):
    twitch.answer = fixture("schedule")
    planned = await twitch.client.schedule(
        "Fern",
        start="2026-12-21T00:00:00Z",
        end="2026-12-28T00:00:00Z",
        utc_offset_minutes=60,
    )
    assert operation(twitch, "StreamSchedule") == {
        "login": "fern",
        "startingWeekday": "MONDAY",
        "utcOffsetMinutes": 60,
        "startAt": "2026-12-21T00:00:00Z",
        "endAt": "2026-12-28T00:00:00Z",
    }
    assert planned == (
        ScheduledStream(
            title="Garden tour",
            start="2026-12-21T18:00:00Z",
            end="2026-12-21T20:00:00Z",
            cancelled=False,
        ),
        ScheduledStream(
            title="Pruning", start="2026-12-22T18:00:00Z", end=None, cancelled=True
        ),
    )


@pytest.mark.parametrize(
    "answer", [fixture("schedule_empty"), [{"data": {"user": None}}]]
)
async def test_a_channel_with_nothing_scheduled_has_an_empty_schedule(twitch, answer):
    twitch.answer = answer
    planned = await twitch.client.schedule("fern", start="a", end="b")
    assert planned == ()


async def test_search_results_come_first_with_channels_then_categories(twitch):
    twitch.by_operation = {
        "SearchResultsPage_SearchResults": fixture("search_results")[0]
    }
    hits = await twitch.client.search("fern", limit=10)
    assert [n for n, _ in twitch.operations()] == ["SearchResultsPage_SearchResults"]
    assert operation(twitch, "SearchResultsPage_SearchResults")["query"] == "fern"
    assert [(h.title, h.url) for h in hits] == [
        ("Fern", SITE + "/fern"),
        ("Fern Two", SITE + "/fern_two"),
        ("Fern Forest", SITE + "/directory/category/fern-forest"),
    ]
    assert hits[0].live and hits[0].detail == "Fern Forest · 1,200 watching"
    assert not hits[1].live and hits[2].detail == "4,500 watching"
    assert len(await twitch.client.search("fern", limit=2)) == 2


@pytest.mark.parametrize("refusal", ["challenge", "stale"])
async def test_when_the_results_page_is_refused_suggestions_answer_and_it_is_not_asked_again(
    twitch, refusal
):
    twitch.by_operation = {
        "SearchResultsPage_SearchResults": fixture(refusal)[0],
        "SearchTray_SearchSuggestions": fixture("suggestions")[0],
    }
    first = await twitch.client.search("fern", limit=5)
    second = await twitch.client.search("fern", limit=5)
    assert len(first) == 3 and first == second
    assert [n for n, _ in twitch.operations()] == [
        "SearchResultsPage_SearchResults",
        "SearchTray_SearchSuggestions",
        "SearchTray_SearchSuggestions",
    ]


async def test_a_results_page_that_fails_some_other_way_is_asked_again_next_time(
    twitch,
):
    twitch.by_operation = {
        "SearchResultsPage_SearchResults": {"errors": [{"message": "boom"}]},
        "SearchTray_SearchSuggestions": fixture("suggestions")[0],
    }
    _ = await twitch.client.search("fern", limit=5)
    _ = await twitch.client.search("fern", limit=5)
    names = [n for n, _ in twitch.operations()]
    assert names.count("SearchResultsPage_SearchResults") == 2


async def test_a_results_page_with_nothing_in_it_falls_back_to_suggestions(twitch):
    twitch.by_operation = {
        "SearchResultsPage_SearchResults": {"data": {"searchFor": {"channels": None}}},
        "SearchTray_SearchSuggestions": fixture("suggestions")[0],
    }
    assert len(await twitch.client.search("fern", limit=5)) == 3


@pytest.mark.parametrize("fixture_name", ["challenge", "stale"])
async def test_a_listing_refused_or_gone_stale_says_so_in_words(twitch, fixture_name):
    twitch.answer = fixture(fixture_name)
    expected = {
        "challenge": "browser check",
        "stale": "Twitch changed its web interface",
    }[fixture_name]
    with pytest.raises(ExtensionError, match=expected):
        await twitch.client.listing(SITE + "/directory/category/fern-forest", limit=5)


async def test_a_sign_in_wall_on_about_is_a_browser_check(twitch):
    twitch.status = 403
    with pytest.raises(ExtensionError, match="browser check"):
        await twitch.client.about("fern")


async def test_what_cannot_be_read_never_escapes_as_a_traceback(twitch):
    twitch.answer = [{"data": {"user": {"followers": "many", "panels": 7}}}]
    with pytest.raises(ExtensionError, match="unexpected answer"):
        await twitch.client.about("fern")


async def test_a_browser_check_is_recognised_by_its_challenge_alone(twitch):
    twitch.answer = fixture("challenge_only")
    with pytest.raises(ExtensionError, match="browser check"):
        await twitch.client.listing(SITE + "/directory/category/fern-forest", limit=5)


async def test_a_channel_whose_about_has_no_id_has_no_panels_to_ask_for(twitch):
    twitch.answer = [{"data": {"user": {"displayName": "Fern"}}}]
    assert await twitch.client.panels("fern") == ()
    assert [n for n, _ in twitch.operations()] == ["ChannelRoot_AboutPanel"]
