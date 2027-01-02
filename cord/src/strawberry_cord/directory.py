"""What the account can join: guilds' voice channels, direct messages and groups.

Read out of the READY payload the gateway already holds, so listing costs no
request. Discord's shape for this has changed over time (a guild's name has
lived at the top level and under `properties`), so both are read.
"""

from typing import Annotated

from strawberry_cord.base import Frozen
from strawberry_cord.constants import (
    CDN,
    DM_TYPE,
    GROUP_DM_TYPE,
    ICON_SIZE,
    MAX_DIRECT_CHANNELS,
    STAGE_CHANNEL_TYPE,
    VOICE_CHANNEL_TYPES,
)
from strawberry_cord.gateway_types import (
    GuildData,
    PrivateChannelData,
    ReadyData,
    UserData,
)


class ChannelInfo(Frozen):
    id: str
    name: str
    stage: bool = False


class DirectInfo(Frozen):
    """A one-to-one conversation or a group chat, joined as a call."""

    id: str
    name: str
    group: bool
    members: Annotated[int, "how many people other than the account"]
    icon: Annotated[
        str | None, "the other person's picture, or the group's; None if it has none"
    ] = None


class GuildInfo(Frozen):
    id: str
    name: str
    channels: tuple[ChannelInfo, ...]
    icon: Annotated[str | None, "the server's icon, or None"] = None


def text_or_none(value: object) -> str | None:
    """A non-empty string, else None: an odd field is "no answer", not an error."""
    return value if isinstance(value, str) and value else None


def snowflake_as_int(value: object) -> int:
    """A Discord id as a number (ids sort by time), 0 when it is not one."""
    try:
        return int(str(value))
    except ValueError:
        return 0


def _picture(kind: str, owner: str | None, image: object) -> str | None:
    """The address of a server icon (`icons`), an avatar (`avatars`) or a group
    chat's icon (`channel-icons`), from the hash Discord sends."""
    name = text_or_none(image)
    if owner is None or name is None:
        return None
    return f"{CDN}/{kind}/{owner}/{name}.png?size={ICON_SIZE}"


def voice_channels(ready: ReadyData) -> list[GuildInfo]:
    """Guilds that have at least one voice channel, with those channels."""
    guilds: list[GuildInfo] = []
    for raw in ready.get("guilds", []):
        guild_id = text_or_none(raw.get("id"))
        if guild_id is None:
            continue
        properties = raw.get("properties") or {}
        name = text_or_none(raw.get("name")) or text_or_none(properties.get("name"))
        icon = _picture("icons", guild_id, raw.get("icon") or properties.get("icon"))
        channels = _voice_channels_of(raw)
        if channels:
            guilds.append(
                GuildInfo(
                    id=guild_id,
                    name=name or guild_id,
                    channels=tuple(channels),
                    icon=icon,
                )
            )
    return guilds


def _voice_channels_of(raw: GuildData) -> list[ChannelInfo]:
    channels: list[ChannelInfo] = []
    for channel in raw.get("channels", []):
        channel_id = text_or_none(channel.get("id"))
        kind = channel.get("type")
        if channel_id is None:
            continue
        if kind is not None and kind not in VOICE_CHANNEL_TYPES:
            continue
        channels.append(
            ChannelInfo(
                id=channel_id,
                name=text_or_none(channel.get("name")) or channel_id,
                stage=kind == STAGE_CHANNEL_TYPE,
            )
        )
    return channels


def _people_by_channel(raw: GuildData, me: str | None) -> dict[str, set[str]]:
    here: dict[str, set[str]] = {}
    for state in raw.get("voice_states") or []:
        channel, who = (
            text_or_none(state.get("channel_id")),
            text_or_none(state.get("user_id")),
        )
        if channel is not None and who is not None and who != me:
            here.setdefault(channel, set()).add(who)
    return here


def voice_occupants(ready: ReadyData) -> dict[str, frozenset[str]]:
    """Who is in each voice channel, other than the account itself."""
    me = text_or_none(ready.get("user", {}).get("id"))
    found: dict[str, frozenset[str]] = {}
    for raw in ready.get("guilds", []):
        states = raw.get("voice_states")
        if states is None:
            continue
        here = _people_by_channel(raw, me)
        for channel in raw.get("channels", []):
            channel_id = text_or_none(channel.get("id"))
            if channel_id is not None and channel.get("type") in (
                None,
                *VOICE_CHANNEL_TYPES,
            ):
                found[channel_id] = frozenset(here.get(channel_id, ()))
    return found


def _person(user: UserData) -> str | None:
    """A person's display name, from a user object."""
    return text_or_none(user.get("global_name")) or text_or_none(user.get("username"))


def direct_channels(ready: ReadyData) -> list[DirectInfo]:
    """Direct messages and group chats, most recently active first."""
    known, faces = _people_named_in(ready)
    found: list[tuple[int, DirectInfo]] = []
    for raw in ready.get("private_channels", []):
        chat = _direct_channel(raw, known, faces)
        if chat is not None:
            found.append(chat)
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [info for _, info in found[:MAX_DIRECT_CHANNELS]]


def _people_named_in(ready: ReadyData) -> tuple[dict[str, str], dict[str, str]]:
    """The names and avatar addresses of the users READY lists, by user id."""
    known: dict[str, str] = {}
    faces: dict[str, str] = {}
    for user in ready.get("users", []):
        who, name = text_or_none(user.get("id")), _person(user)
        if who is not None and name is not None:
            known[who] = name
        if (face := _picture("avatars", who, user.get("avatar"))) and who:
            faces[who] = face
    return known, faces


def _first_recipient_face(people: list[UserData]) -> str | None:
    if not people:
        return None
    first = people[0]
    return _picture("avatars", text_or_none(first.get("id")), first.get("avatar"))


def _direct_channel(
    raw: PrivateChannelData, known: dict[str, str], faces: dict[str, str]
) -> tuple[int, DirectInfo] | None:
    """One chat as (when it was last active, what to show), or None if it is
    not a chat."""
    channel_id, kind = text_or_none(raw.get("id")), raw.get("type")
    if channel_id is None or kind not in (DM_TYPE, GROUP_DM_TYPE):
        return None
    names: list[str] = []
    face: str | None = None
    recipients = raw.get("recipients")
    if recipients is not None:
        names = [n for n in map(_person, recipients) if n is not None]
        face = _first_recipient_face(recipients)
    ids = raw.get("recipient_ids")
    if not names and ids is not None:
        names = [known[i] for i in ids if i in known]
    if face is None and ids:
        face = faces.get(ids[0])
    group = kind == GROUP_DM_TYPE
    count = max(len(names), len(ids or ()), 1)
    title = text_or_none(raw.get("name")) if group else None
    label = title or ", ".join(names) or channel_id
    activity = snowflake_as_int(raw.get("last_message_id")) or snowflake_as_int(
        channel_id
    )
    icon = _picture("channel-icons", channel_id, raw.get("icon")) if group else face
    chat = DirectInfo(id=channel_id, name=label, group=group, members=count, icon=icon)
    return activity, chat
