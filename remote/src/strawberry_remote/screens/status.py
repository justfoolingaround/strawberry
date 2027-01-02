"""What the status screen says, from what is going on."""

from strawberry_remote.common.privacy import shareable
from strawberry_remote.models import Channel, Item
from strawberry_remote.quality.buffering import Buffering
from strawberry_remote.screens.constants import (
    IDLE_HINT,
    SECONDS_PER_HOUR,
    SECONDS_PER_MINUTE,
    TITLES_LISTED,
)
from strawberry_remote.screens.slate_art import Kind as StatusKind
from strawberry_remote.screens.slate_art import Message


def channel_label(channel: Channel | None) -> str:
    if channel is None:
        return ""
    return " / ".join(
        part for part in (channel.guild_name, channel.channel_name) if part
    )


def clock_text(seconds: float) -> str:
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, SECONDS_PER_HOUR)
    minutes, secs = divmod(rest, SECONDS_PER_MINUTE)
    if hours:
        return f"{hours}:{minutes:02}:{secs:02}"
    return f"{minutes}:{secs:02}"


def buffering_message(
    *,
    title: str,
    stream: str,
    position: float,
    duration: float | None,
    reading: Buffering,
    channel: Channel | None,
) -> Message:
    at = clock_text(position)
    where = at if duration is None else f"{at} / {clock_text(duration)}"
    return Message(
        kind="buffering",
        headline="Buffering",
        detail=reading.text,
        facts=(shareable(title), stream, where),
        progress=reading.fraction,
        channel=channel_label(channel),
    )


def status_message(
    kind: StatusKind, detail: str, queue: list[Item], channel: Channel | None
) -> Message:
    if kind == "loading":
        headline = "Loading"
    elif kind == "error":
        headline = "Could not play that"
    elif queue:
        headline = "Up next"
    else:
        headline = "Nothing playing"
    if kind == "idle" and not queue:
        detail = detail or IDLE_HINT
    return Message(
        kind=kind,
        headline=headline,
        detail=shareable(detail),
        upcoming=tuple(shareable(item.title) for item in queue[:TITLES_LISTED]),
        queued=len(queue),
        channel=channel_label(channel),
    )
