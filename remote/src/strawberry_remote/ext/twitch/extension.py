"""Twitch discovery, listings, channel details and playback (through yt-dlp)."""

import asyncio
from typing import final, override

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.api import (
    ExtensionError,
    ExtensionSettings,
    Host,
    ListedVideo,
    Listing,
    MediaInfo,
    SearchHit,
    SourceExtension,
    SourcePreference,
    Streams,
)
from strawberry_remote.ext.constants import PROXY_ID
from strawberry_remote.ext.streamproxy.service import StreamProxy
from strawberry_remote.ext.twitch import info
from strawberry_remote.ext.twitch.ads import TwitchAds
from strawberry_remote.ext.twitch.client import Client
from strawberry_remote.ext.twitch.constants import (
    BASE_URL,
    CHECK,
    LOGIN,
    PAGE_SIZES,
    PEEK_SECONDS,
    PLAYER_ORIGIN,
    SITE,
    SLUG,
    STALE,
)
from strawberry_remote.ext.twitch.links import Collection, Link, parse
from strawberry_remote.ext.twitch.models import (
    Channel,
    Content,
    Data,
    Game,
    Recording,
    Stream,
    Suggestion,
)
from strawberry_remote.ext.twitch.operations import Recommendations
from strawberry_remote.ext.twitch.settings import TwitchSettings
from strawberry_remote.ext.twitch.variants import pick
from strawberry_remote.ext.yt_dlp.extension import YtDlp


def _category(content: Content, text: str | None) -> SearchHit | None:
    game = content.game or content
    title = text or game.displayName or game.name
    if not title:
        return None
    slug = game.slug or content.slug or "-".join(title.lower().split())
    if not SLUG.fullmatch(slug):
        return None
    viewers = (
        game.viewersCount if game.viewersCount is not None else content.viewersCount
    )
    channels = (
        game.channelsCount if game.channelsCount is not None else content.channelsCount
    )
    detail = None
    if viewers is not None:
        detail = f"{viewers:,} watching"
    elif channels is not None:
        detail = f"{channels:,} channels"
    return SearchHit(
        source="twitch",
        url=f"{SITE}/directory/category/{slug}",
        title=title,
        thumbnail=content.boxArtURL,
        detail=detail,
    )


def _details(game: Game | None, viewers: int | None) -> list[str]:
    parts: list[str] = []
    if game and (name := game.displayName or game.name):
        parts.append(name)
    if viewers is not None:
        parts.append(f"{viewers:,} watching")
    return parts


def _channel_hit(content: Content, text: str | None) -> SearchHit | None:
    login = content.login
    if not login or not LOGIN.fullmatch(login):
        return None
    stream = content.user.stream if content.user else None
    settings = (
        stream.broadcaster.broadcastSettings if stream and stream.broadcaster else None
    )
    detail = "Offline"
    if content.isLive and stream:
        detail = " · ".join(_details(stream.game, stream.viewersCount))
    return SearchHit(
        source="twitch",
        url=f"{SITE}/{login}",
        title=text or login,
        channel=settings.title if settings else None,
        live=content.isLive,
        playable=content.isLive,
        thumbnail=content.profileImageURL,
        detail=detail or None,
    )


def _hit(suggestion: Suggestion) -> SearchHit | None:
    content = suggestion.content
    if not content:
        return None
    if content.kind in ("SearchSuggestionCategory", "SearchSuggestionGame"):
        return _category(content, suggestion.text)
    if content.kind != "SearchSuggestionChannel":
        return None
    return _channel_hit(content, suggestion.text)


def _channel(shell: Channel | None, user: Channel | None) -> MediaInfo | None:
    if not shell and not user:
        return None
    shell = shell or Channel()
    user = user or Channel()
    display = shell.displayName or user.displayName or shell.login
    stream = user.stream or shell.stream
    title = (
        (user.lastBroadcast.title if user.lastBroadcast else None)
        or (stream.title if stream else None)
        or display
    )
    if not title:
        return None
    parts = [title]
    if stream:
        viewers = shell.stream.viewersCount if shell.stream else None
        parts.extend(
            _details(
                stream.game, viewers if viewers is not None else stream.viewersCount
            )
        )
    return MediaInfo(
        title=" · ".join(parts),
        channel=display,
        live=stream is not None,
        thumbnail=shell.profileImageURL or user.profileImageURL,
    )


logger = get_logger("ext.twitch")


def _found(item: Content) -> SearchHit | None:
    """A hit from the search results page: a channel, or else a category."""
    if item.login:
        return _channel_hit(item, item.displayName)
    return _category(item, item.displayName)


def _recording(data: Data) -> MediaInfo | None:
    item = data.video or data.clip
    if not item or not item.title:
        return None
    owner = item.owner or item.broadcaster
    return MediaInfo(
        title=item.title,
        duration=item.duration,
        channel=owner.displayName if owner else None,
        thumbnail=item.thumbnail,
    )


def _entry(key: str, kind: Collection, node: Recording | Stream) -> ListedVideo | None:
    if isinstance(node, Stream):
        login = node.broadcaster.login if node.broadcaster else None
        if not login or not LOGIN.fullmatch(login):
            return None
        return ListedVideo(url=f"{SITE}/{login}", title=node.title)
    if kind == "videos":
        if not node.id or not node.id.isascii() or not node.id.isdigit():
            return None
        url = f"{SITE}/videos/{node.id}"
    elif node.url and (link := parse(node.url)) and link.kind == "clip":
        url = node.url
    elif node.slug and SLUG.fullmatch(node.slug):
        url = f"{SITE}/{key}/clip/{node.slug}"
    else:
        return None
    return ListedVideo(url=url, title=node.title, duration=node.duration)


def _page(data: Data, kind: Collection):
    if kind == "category":
        return data.game.streams if data.game else None
    if not data.user:
        return None
    return data.user.videos if kind == "videos" else data.user.clips


class Collected(Frozen):
    """What paging through a collection gathered."""

    rows: tuple[tuple[int, ListedVideo], ...]
    title: str
    more: bool


def _collection(link: Link | None) -> Collection | None:
    match link.kind if link else None:
        case "videos" | "clips" | "category" as kind:
            return kind
        case _:
            return None


def _row(
    link: Link, kind: Collection, node: Recording | Stream
) -> tuple[str, int, ListedVideo] | None:
    item = _entry(link.key, kind, node)
    if item is None:
        return None
    viewers = node.viewersCount if isinstance(node, Stream) else None
    return item.url, viewers or 0, item


def _title_of(data: Data, fallback: str) -> str:
    game = data.game
    return (game.displayName or game.name or fallback) if game else fallback


def _listing_of(kind: Collection, collected: Collected, limit: int) -> Listing:
    rows = list(collected.rows)
    if kind == "category":
        rows.sort(key=lambda row: row[0], reverse=True)
    return Listing(
        title=collected.title,
        videos=tuple(item for _, item in rows[:limit]),
        truncated=collected.more or len(rows) > limit,
    )


@final
class TwitchExtension(SourceExtension):
    """Discover Twitch media and delegate playback to yt-dlp."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        recommendations: Recommendations | None = None,
    ) -> None:
        self._client: Client = Client(base_url)
        self._preference: SourcePreference = SourcePreference()
        self._recommendations: Recommendations = recommendations or Recommendations()
        self._yt_dlp: YtDlp | None = None
        self._proxy: StreamProxy | None = None
        self._results_refused: bool = False
        self._settings: TwitchSettings = TwitchSettings()

    @override
    def configure(self, settings: ExtensionSettings) -> None:
        if isinstance(settings, TwitchSettings):
            self._settings = settings

    @override
    def attach(self, host: Host) -> None:
        self._yt_dlp = host.service("yt-dlp", YtDlp)
        self._proxy = host.service(PROXY_ID, StreamProxy)

    @override
    async def close(self) -> None:
        await self._client.close()

    @override
    def prefer(self, preference: SourcePreference) -> None:
        self._preference = preference

    @override
    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        if not self._yt_dlp:
            raise ExtensionError("Twitch was used before it was attached")
        found = await self._live(url, max_height) or await asyncio.to_thread(
            self._yt_dlp.streams, url, max_height=max_height
        )
        if found is None or self._proxy is None:
            return found
        link = parse(url)
        live = link is not None and link.kind == "channel"
        return self._proxy.wrap(
            found, TwitchAds(cut=self._settings.cut_ads), follow=live
        )

    async def _live(self, url: str, max_height: int) -> Streams | None:
        """A channel's live stream as streamlink asks for it: one muxed variant of the
        embedded player's playlist. Anything else is left to yt-dlp."""
        link = parse(url)
        if link is None or link.kind != "channel":
            return None
        try:
            master = await self._client.playlist(link.key)
        except ExtensionError as exc:
            logger.info("no live playlist from Twitch ({}); asking yt-dlp", exc)
            return None
        chosen = pick(master, max_height, self._preference.points)
        if chosen is None:
            return None
        return Streams(
            video=chosen,
            headers={"Referer": PLAYER_ORIGIN, "Origin": PLAYER_ORIGIN},
            hls=True,
        )

    @override
    def ytdlp_url(self, url: str) -> str:
        return url

    @override
    async def search(self, query: str, *, limit: int) -> list[SearchHit]:
        hits = await self._results(query) or await self._suggested(query)
        return hits[: max(limit, 0)]

    async def _results(self, query: str) -> list[SearchHit]:
        """The search results page. Twitch asks signed-out clients for a browser
        check there, so after one refusal it is not asked again."""
        if self._results_refused:
            return []
        try:
            data = await self._client.search_results(query)
        except ExtensionError as exc:
            self._results_refused = str(exc) in (CHECK, STALE)
            logger.info("search results unavailable ({}); using suggestions", exc)
            return []
        found = data.searchFor
        groups = [g for g in (found.channels, found.games) if g] if found else []
        return [
            hit
            for group in groups
            for edge in group.edges
            if edge.item and (hit := _found(edge.item))
        ]

    async def _suggested(self, query: str) -> list[SearchHit]:
        page = (await self._client.suggestions(query)).searchSuggestions
        if not page:
            return []
        return [hit for edge in page.edges if edge.node and (hit := _hit(edge.node))]

    @override
    async def peek(self, url: str) -> MediaInfo | None:
        try:
            async with asyncio.timeout(PEEK_SECONDS):
                return await self.metadata(url)
        except TimeoutError:
            logger.debug("Twitch did not name a link within {}s", PEEK_SECONDS)
            return None

    @override
    async def metadata(self, url: str) -> MediaInfo | None:
        link = parse(url)
        if not link:
            return None
        if link.kind == "channel":
            shell, metadata = await self._client.channel(link.key)
            return _channel(shell.userOrError, metadata.user)
        if link.kind in ("video", "clip"):
            data = await self._client.recording(link.kind, link.key)
            return _recording(data)
        return None

    @override
    def multiple(self, url: str) -> bool:
        return _collection(parse(url)) is not None

    @override
    async def listing(self, url: str, *, limit: int) -> Listing | None:
        link = parse(url)
        kind = _collection(link)
        if link is None or kind is None:
            return None
        limit = max(0, limit)
        collected = await self._collect(link, kind, limit)
        return None if collected is None else _listing_of(kind, collected, limit)

    async def _collect(
        self, link: Link, kind: Collection, limit: int
    ) -> Collected | None:
        """Page through a collection until `limit` and one more are held."""
        rows: dict[str, tuple[int, ListedVideo]] = {}
        seen: set[str] = set()
        cursor: str | None = None
        title = link.key
        more = False
        while True:
            data = await self._client.page(
                kind,
                link.key,
                PAGE_SIZES[kind],
                cursor,
                period=link.period,
                recommendations=self._recommendations,
            )
            page = _page(data, kind)
            if not page:
                return None
            title = _title_of(data, title)
            before = len(rows)
            for edge in page.edges:
                row = _row(link, kind, edge.node) if edge.node else None
                if row:
                    rows[row[0]] = (row[1], row[2])
            more, cursor = page.pageInfo.hasNextPage, page.cursor
            if (
                len(rows) > limit
                or not more
                or cursor is None
                or cursor in seen
                or len(rows) == before
            ):
                break
            seen.add(cursor)
        return Collected(rows=tuple(rows.values()), title=title, more=more)

    async def about(self, login: str) -> info.About | None:
        """A channel's bio, follower count, links and team."""
        user = (await self._client.about(login.lower())).user
        return info.about_of(login.lower(), user) if user else None

    async def panels(self, login: str) -> tuple[info.ChannelPanel, ...]:
        """The panels under a channel's stream."""
        about = await self.about(login)
        if about is None or not about.id:
            return ()
        user = (await self._client.panels(about.id)).user
        return tuple(info.panel_of(p) for p in (user.panels or [])) if user else ()

    async def schedule(
        self, login: str, *, start: str, end: str, utc_offset_minutes: int = 0
    ) -> tuple[info.ScheduledStream, ...]:
        """What a channel has scheduled between two ISO-8601 instants."""
        data = await self._client.schedule(
            login.lower(), start=start, end=end, utc_offset_minutes=utc_offset_minutes
        )
        details = data.user.channel if data.user else None
        return info.schedule_of(details.schedule if details else None)
