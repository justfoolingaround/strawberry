"""Finding things in the READY payload Discord sends after connecting."""

from strawberry_remote.core.signaling.gateway_types import GuildData, PrivateChannelData


def find_associated_guild(
    channel_id: str, user_guild_states: list[GuildData]
) -> GuildData | None:
    """`user_guild_states` is `.d.guilds[]`."""
    for guild in user_guild_states:
        if any(
            channel.get("id") == channel_id for channel in guild.get("channels", [])
        ):
            return guild
    return None


def is_channel_private(
    channel_id: str, private_channels: list[PrivateChannelData]
) -> bool:
    """`private_channels` is `.d.private_channels[]`."""
    return any(channel.get("id") == channel_id for channel in private_channels)
