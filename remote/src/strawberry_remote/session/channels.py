"""The servers, channels and chats the account can join, and who is in them."""

from typing import Annotated

from strawberry_remote.core.facade import Strawberry
from strawberry_remote.core.signaling.directory import DirectInfo, GuildInfo
from strawberry_remote.models import ChannelOut, Directory, DirectOut, GuildOut
from strawberry_remote.session.constants import DIRECT_MESSAGE, GROUP_CHAT

JoinableChannel = tuple[str | None, tuple[str | None, str]]


class Channels:
    def __init__(self) -> None:
        self._guilds: list[GuildInfo] = []
        self._direct: list[DirectInfo] = []
        self._occupants: Annotated[
            dict[str, frozenset[str]],
            "who is in each voice channel READY described (missing: cannot tell)",
        ] = {}

    async def load(self, client: Strawberry) -> None:
        self._guilds = await client.guilds()
        self._direct = await client.direct_channels()
        self._occupants = await client.voice_occupants()

    def someone_is_in(self, channel_id: str) -> bool:
        return bool(self._occupants.get(channel_id))

    def find(self, channel_id: str, guild_id: str | None) -> JoinableChannel | None:
        """The channel if it can be joined from here, else None."""
        known = {
            (g.id, c.id): (g.name, c.name) for g in self._guilds for c in g.channels
        }
        if guild_id is None:
            guild_id = next((g for (g, c) in known if c == channel_id), None)
        private = next((d for d in self._direct if d.id == channel_id), None)
        if guild_id is None and private is not None:
            kind = GROUP_CHAT if private.group else DIRECT_MESSAGE
            return None, (kind, private.name)
        if guild_id is not None and (guild_id, channel_id) in known:
            return guild_id, known[(guild_id, channel_id)]
        return None

    def listing(self) -> Directory:
        return Directory(
            direct=[
                DirectOut(
                    id=d.id,
                    name=d.name,
                    group=d.group,
                    members=d.members,
                    icon=d.icon,
                )
                for d in self._direct
            ],
            guilds=[
                GuildOut(
                    id=guild.id,
                    name=guild.name,
                    icon=guild.icon,
                    channels=[
                        ChannelOut(id=c.id, name=c.name, stage=c.stage)
                        for c in guild.channels
                    ],
                )
                for guild in self._guilds
            ],
        )
