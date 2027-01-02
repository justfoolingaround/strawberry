"""Partial views of Twitch replies. Unknown fields are ignored."""

from typing import Annotated

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    FiniteFloat,
    StrictBool,
)

from strawberry_remote.common.tolerant import OptionalCount, OptionalNonBlankText


class Game(BaseModel):
    displayName: OptionalNonBlankText = None
    name: OptionalNonBlankText = None
    slug: OptionalNonBlankText = None
    viewersCount: OptionalCount = None
    channelsCount: OptionalCount = None


class Broadcast(BaseModel):
    title: OptionalNonBlankText = None


class Broadcaster(BaseModel):
    login: OptionalNonBlankText = None
    displayName: OptionalNonBlankText = None
    broadcastSettings: Broadcast | None = None


class Stream(Broadcast):
    game: Game | None = None
    viewersCount: OptionalCount = None
    broadcaster: Broadcaster | None = None


class Channel(Broadcaster):
    profileImageURL: OptionalNonBlankText = None
    stream: Stream | None = None
    lastBroadcast: Broadcast | None = None


class Content(Game):
    kind: OptionalNonBlankText = Field(None, alias="__typename")
    login: OptionalNonBlankText = None
    isLive: StrictBool = False
    profileImageURL: OptionalNonBlankText = None
    user: Channel | None = None
    game: Game | None = None
    boxArtURL: OptionalNonBlankText = None


class Suggestion(BaseModel):
    text: OptionalNonBlankText = None
    content: Content | None = None


class Recording(Broadcast):
    id: OptionalNonBlankText = None
    slug: OptionalNonBlankText = None
    url: OptionalNonBlankText = None
    duration: Annotated[FiniteFloat, Field(strict=True, ge=0)] | None = Field(
        None, validation_alias=AliasChoices("lengthSeconds", "durationSeconds")
    )
    broadcaster: Broadcaster | None = None
    owner: Broadcaster | None = None
    thumbnail: OptionalNonBlankText = Field(
        None, validation_alias=AliasChoices("previewThumbnailURL", "thumbnailURL")
    )


class Edge[T](BaseModel):
    cursor: OptionalNonBlankText = None
    node: T | None = None


class PageInfo(BaseModel):
    hasNextPage: StrictBool = False
    endCursor: OptionalNonBlankText = None


class Page[T](BaseModel):
    edges: list[Edge[T]] = []
    pageInfo: PageInfo = PageInfo()

    @property
    def cursor(self) -> str | None:
        return self.pageInfo.endCursor or (
            self.edges[-1].cursor if self.edges else None
        )


class Followers(BaseModel):
    totalCount: OptionalCount = None


class Roles(BaseModel):
    isPartner: StrictBool = False
    isAffiliate: StrictBool = False


class Social(BaseModel):
    name: OptionalNonBlankText = None
    title: OptionalNonBlankText = None
    url: OptionalNonBlankText = None


class Team(BaseModel):
    name: OptionalNonBlankText = None
    displayName: OptionalNonBlankText = None


class Segment(BaseModel):
    id: OptionalNonBlankText = None
    title: OptionalNonBlankText = None
    startAt: OptionalNonBlankText = None
    endAt: OptionalNonBlankText = None
    isCancelled: StrictBool = False


class Schedule(BaseModel):
    segments: list[Segment] = []


class ChannelDetails(BaseModel):
    socialMedias: list[Social] = []
    schedule: Schedule | None = None


class Panel(BaseModel):
    id: OptionalNonBlankText = None
    type: OptionalNonBlankText = None
    title: OptionalNonBlankText = None
    imageURL: OptionalNonBlankText = None
    linkURL: OptionalNonBlankText = None
    description: OptionalNonBlankText = None
    altText: OptionalNonBlankText = None


class User(Channel):
    id: OptionalNonBlankText = None
    description: OptionalNonBlankText = None
    followers: Followers | None = None
    roles: Roles | None = None
    channel: ChannelDetails | None = None
    primaryTeam: Team | None = None
    panels: list[Panel] | None = None
    clips: Page[Recording] | None = None
    videos: Page[Recording] | None = None


class Directory(Game):
    streams: Page[Stream] | None = None


class Found(BaseModel):
    item: Content | None = None


class FoundGroup(BaseModel):
    edges: list[Found] = []


class SearchFor(BaseModel):
    channels: FoundGroup | None = None
    games: FoundGroup | None = None


class Data(BaseModel):
    searchFor: SearchFor | None = None
    searchSuggestions: Page[Suggestion] | None = None
    userOrError: Channel | None = None
    user: User | None = None
    game: Directory | None = None
    video: Recording | None = None
    clip: Recording | None = None
