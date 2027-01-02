"""The persisted queries: their digests, their names and the variables they carry."""

import re

import pytest

from strawberry_remote.ext.twitch import operations as ops
from strawberry_remote.ext.twitch.constants import (
    CLIP_PERIODS,
    CLIPS_PAGE,
    DIGESTS,
    HASHES,
    RECORDED,
    STREAMLINK,
    YT_DLP,
)


def test_every_digest_is_a_sha256_and_says_where_it_came_from():
    assert DIGESTS and set(HASHES) == set(DIGESTS)
    for name, digest in DIGESTS.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest.value), name
        assert digest.origin, name
        assert HASHES[name] == digest.value


@pytest.mark.parametrize(
    ("name", "value", "origin"),
    [
        (
            "ClipsCards__User",
            "1cd671bfa12cec480499c087319f26d21925e9695d1f80225aae6a4354f23088",
            YT_DLP,
        ),
        (
            "StreamMetadata",
            "ad022ca32220d5523d03a23cbcb5beaa1e0999889c1f8f78f9f2520dafb5cae6",
            YT_DLP,
        ),
        (
            "FilterableVideoTower_Videos",
            "67004f7881e65c297936f32c75246470629557a393788fb5a69d6d9a25a8fd5f",
            YT_DLP,
        ),
        (
            "ChannelShell",
            "fea4573a7bf2644f5b3f2cbbdcbee0d17312e48d2e55f080589d053aad353f11",
            STREAMLINK,
        ),
    ],
)
def test_where_the_projects_know_an_operation_their_digest_is_the_one_used(
    name, value, origin
):
    assert HASHES[name] == value and DIGESTS[name].origin == origin


def test_a_digest_both_projects_agree_on_says_so():
    video = DIGESTS["VideoMetadata"]
    assert video.value.startswith("45111672") and "streamlink agrees" in video.origin


def test_digests_that_neither_project_has_are_marked_as_recorded():
    recorded = {n for n, d in DIGESTS.items() if d.origin == RECORDED}
    assert recorded == {
        "ClipFeedLandedClip",
        "DirectoryPage_Game",
        "SearchTray_SearchSuggestions",
        "SearchResultsPage_SearchResults",
        "ChannelRoot_AboutPanel",
        "ChannelPanels",
        "StreamSchedule",
    }


def test_a_persisted_query_is_name_variables_and_a_versioned_digest_only():
    assert ops.persisted("ChannelShell", login="fern") == {
        "operationName": "ChannelShell",
        "variables": {"login": "fern"},
        "extensions": {
            "persistedQuery": {"version": 1, "sha256Hash": HASHES["ChannelShell"]}
        },
    }


def test_an_operation_nobody_has_a_digest_for_cannot_be_built():
    with pytest.raises(KeyError):
        ops.persisted("ClipsCards__Game", slug="x")


def test_what_a_channel_is_asked_for_matches_both_projects():
    assert ops.stream_metadata("fern")["variables"] == {
        "channelLogin": "fern",
        "includeIsDJ": True,
    }
    assert ops.video_metadata("101")["variables"] == {
        "videoID": "101",
        "channelLogin": "",
    }
    assert ops.channel_shell("fern")["variables"] == {"login": "fern"}
    assert ops.clip_metadata("Leaf")["variables"] == {"slug": "Leaf"}


@pytest.mark.parametrize(
    ("period", "filter_"),
    [*CLIP_PERIODS.items(), (None, "LAST_WEEK"), ("1y", "LAST_WEEK")],
)
def test_top_clips_are_asked_for_by_period_and_default_to_the_last_week(
    period, filter_
):
    variables = ops.clips_page("fern", period, "abc")["variables"]
    assert variables == {
        "login": "fern",
        "criteria": {"filter": filter_},
        "limit": CLIPS_PAGE,
        "cursor": "abc",
    }


def test_the_periods_are_yt_dlps():
    assert CLIP_PERIODS == {
        "24hr": "LAST_DAY",
        "7d": "LAST_WEEK",
        "30d": "LAST_MONTH",
        "all": "ALL_TIME",
    }
    assert CLIPS_PAGE == 20


def test_a_category_is_asked_for_with_the_whole_recommendation_context():
    first = ops.category_page("fern-forest", ops.Recommendations(), 30, None)[
        "variables"
    ]
    assert first["slug"] == "fern-forest" and first["limit"] == 30
    assert first["cursor"] is None and first["includeCostreaming"] is True
    assert first["sortTypeIsRecency"] is False and first["imageWidth"] == 50
    options = first["options"]
    assert {k: v for k, v in options.items() if k != "requestID"} == {
        "sort": "VIEWER_COUNT",
        "recommendationsContext": {"platform": "web"},
        "freeformTags": None,
        "tags": [],
        "broadcasterLanguages": [],
        "systemFilters": [],
    }
    again = ops.category_page("fern-forest", ops.Recommendations(), 30, None)
    assert again["variables"]["options"]["requestID"] != options["requestID"]


def test_a_category_can_be_narrowed_by_language_tag_and_order():
    chosen = ops.Recommendations(
        sort="RELEVANCE", languages=("en", "ru"), tags=("t1",), freeform_tags=("cozy",)
    )
    options = ops.category_page("x", chosen, 10, "c")["variables"]["options"]
    assert options["sort"] == "RELEVANCE"
    assert options["broadcasterLanguages"] == ["en", "ru"]
    assert options["tags"] == ["t1"] and options["freeformTags"] == ["cozy"]


def test_channel_pages_are_asked_for_by_login_or_id():
    assert ops.about("fern")["variables"] == {
        "channelLogin": "fern",
        "skipSchedule": False,
    }
    assert ops.panels("7001")["variables"] == {"id": "7001"}


def test_a_schedule_is_asked_for_between_two_instants():
    variables = ops.schedule(
        "fern",
        start="2026-12-21T00:00:00.000Z",
        end="2026-12-28T00:00:00.000Z",
        utc_offset_minutes=345,
    )["variables"]
    assert variables == {
        "login": "fern",
        "startingWeekday": "MONDAY",
        "utcOffsetMinutes": 345,
        "startAt": "2026-12-21T00:00:00.000Z",
        "endAt": "2026-12-28T00:00:00.000Z",
    }


def test_the_search_results_page_is_asked_for_as_the_website_does():
    variables = ops.search_results("fern")["variables"]
    assert variables["platform"] == "web" and variables["query"] == "fern"
    assert variables["options"] == {
        "targets": None,
        "shouldSkipDiscoveryControl": False,
    }
    assert variables["requestID"]
    assert (
        variables["requestID"] != ops.search_results("fern")["variables"]["requestID"]
    )
