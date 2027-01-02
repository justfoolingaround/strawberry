"""The persisted queries: one function per operation, each building its variables.

Names, variable shapes and the hash-per-operation convention follow yt-dlp's
`TwitchBaseIE._download_gql` and streamlink's `TwitchAPI._gql_persisted_query`;
the digests and where each came from are in `constants.DIGESTS`.
"""

from typing import Literal
from uuid import uuid4

from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.twitch.constants import (
    CLIP_PERIODS,
    CLIPS_PAGE,
    DEFAULT_PERIOD,
    DIRECTORY_IMAGE_WIDTH,
    HASHES,
    RECOMMENDATIONS_PLATFORM,
)

type Operation = dict[str, object]
type Sort = Literal["VIEWER_COUNT", "RELEVANCE"]
type Weekday = Literal[
    "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"
]


def persisted(name: str, **variables: object) -> Operation:
    """`name` as a persisted-query request, as both projects build it."""
    return {
        "operationName": name,
        "variables": variables,
        "extensions": {"persistedQuery": {"version": 1, "sha256Hash": HASHES[name]}},
    }


class Recommendations(Frozen):
    """Everything `DirectoryPage_Game` is told about who is asking and what for."""

    sort: Sort = "VIEWER_COUNT"
    languages: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    freeform_tags: tuple[str, ...] | None = None
    system_filters: tuple[str, ...] = ()
    platform: str = RECOMMENDATIONS_PLATFORM

    def options(self, request_id: str) -> dict[str, object]:
        return {
            "sort": self.sort,
            "recommendationsContext": {"platform": self.platform},
            "requestID": request_id,
            "freeformTags": None
            if self.freeform_tags is None
            else list(self.freeform_tags),
            "tags": list(self.tags),
            "broadcasterLanguages": list(self.languages),
            "systemFilters": list(self.system_filters),
        }


def suggestions(query: str) -> Operation:
    return persisted(
        "SearchTray_SearchSuggestions",
        requestID=str(uuid4()),
        queryFragment=query,
        withOfflineChannelContent=True,
    )


def search_results(query: str) -> Operation:
    return persisted(
        "SearchResultsPage_SearchResults",
        platform="web",
        query=query,
        options={"targets": None, "shouldSkipDiscoveryControl": False},
        requestID=str(uuid4()),
    )


def channel_shell(login: str) -> Operation:
    return persisted("ChannelShell", login=login)


def stream_metadata(login: str) -> Operation:
    return persisted("StreamMetadata", channelLogin=login, includeIsDJ=True)


def video_metadata(video_id: str) -> Operation:
    return persisted("VideoMetadata", videoID=video_id, channelLogin="")


def clip_metadata(slug: str) -> Operation:
    return persisted("ClipFeedLandedClip", slug=slug)


def videos_page(login: str, limit: int, cursor: str | None) -> Operation:
    return persisted(
        "FilterableVideoTower_Videos",
        channelOwnerLogin=login,
        broadcastType="ARCHIVE",
        videoSort="TIME",
        includePreviewBlur=False,
        limit=limit,
        cursor=cursor,
    )


def clips_page(login: str, period: str | None, cursor: str | None) -> Operation:
    """A channel's top clips of `period` (`24hr`, `7d`, `30d` or `all`)."""
    return persisted(
        "ClipsCards__User",
        login=login,
        criteria={
            "filter": CLIP_PERIODS.get(period or "", CLIP_PERIODS[DEFAULT_PERIOD])
        },
        limit=CLIPS_PAGE,
        cursor=cursor,
    )


def category_page(
    slug: str, recommendations: Recommendations, limit: int, cursor: str | None
) -> Operation:
    """The live channels of a category, asked for as the website asks."""
    return persisted(
        "DirectoryPage_Game",
        slug=slug,
        imageWidth=DIRECTORY_IMAGE_WIDTH,
        options=recommendations.options(str(uuid4())),
        sortTypeIsRecency=False,
        includeCostreaming=True,
        limit=limit,
        cursor=cursor,
    )


def about(login: str) -> Operation:
    return persisted("ChannelRoot_AboutPanel", channelLogin=login, skipSchedule=False)


def panels(channel_id: str) -> Operation:
    return persisted("ChannelPanels", id=channel_id)


def schedule(
    login: str,
    *,
    start: str,
    end: str,
    first_weekday: Weekday = "MONDAY",
    utc_offset_minutes: int = 0,
) -> Operation:
    """A channel's schedule between two ISO-8601 instants."""
    return persisted(
        "StreamSchedule",
        login=login,
        startingWeekday=first_weekday,
        utcOffsetMinutes=utc_offset_minutes,
        startAt=start,
        endAt=end,
    )
