"""What a link that holds several videos turns out to hold."""

from typing import Annotated

from pydantic import Field

from strawberry.common.models import Frozen


class ListedVideo(Frozen):
    """One video of a listing: where its page is, and what it is called."""

    url: str
    title: str | None = None
    duration: float | None = None


class Listing(Frozen):
    title: str | None
    videos: tuple[ListedVideo, ...]
    truncated: Annotated[
        bool,
        Field(description="the playlist had more than `limit`; these are the first"),
    ] = False
