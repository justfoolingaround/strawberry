"""`Discord`: one logged-in user, against the fake Discord."""

import base64

from strawberry_cord.discord import Discord


async def test_a_channel_s_guild_is_looked_up_in_ready(fake):
    async with Discord(fake.token) as discord:
        assert await discord.guild_of(fake.channel_id) == fake.guild_id
        assert await discord.guild_of("900000000000000001") is None  # a private call
        assert await discord.guild_of("1") is None  # nowhere we know of


async def test_joining_without_guild_or_region_looks_both_up(fake):
    async with Discord(fake.token) as discord:
        joined = await discord.join(fake.channel_id)
    assert joined.region == "fake-region"
    assert joined.voice.state.guild_id == fake.guild_id
    assert joined.voice.server.endpoint == fake.voice_endpoint
    [update] = fake.voice_state_updates
    assert update["preferred_region"] == "fake-region"
    assert update["guild_id"] == fake.guild_id


async def test_the_user_is_the_token_s_and_the_token_stays_out_of_reprs(fake):
    async with Discord(fake.token) as discord:
        assert discord.user_id == str(fake.user_id)
        assert fake.token not in repr(discord.token)


async def test_a_stream_preview_is_sent_as_a_data_url(fake):
    async with Discord(fake.token) as discord:
        assert await discord.upload_preview("guild:1:2:3", b"\x89PNG")
    [sent] = fake.previews
    assert sent == b"data:image/png;base64," + base64.b64encode(b"\x89PNG")
