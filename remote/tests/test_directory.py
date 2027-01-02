"""What the account can join, read out of READY."""

import pytest

from strawberry_remote.core.signaling import directory
from strawberry_remote.core.signaling.directory import (
    direct_channels,
    voice_channels,
    voice_occupants,
)
from strawberry_remote.core.signaling.voice import VoiceState

CDN = "https://cdn.discordapp.com"


def test_names_come_from_whichever_shape_ready_used():
    ready = {
        "private_channels": [
            {"id": "1", "type": 1, "recipients": [{"id": "9", "username": "al"}]},
            {"id": "2", "type": 3, "recipient_ids": ["8"]},
            {"id": "3", "type": 3, "recipient_ids": ["404"]},
        ],
        "users": [{"id": "8", "username": "bo", "global_name": "Bo"}],
    }
    names = {d.id: d.name for d in direct_channels(ready)}
    assert names == {"1": "al", "2": "Bo", "3": "3"}


def test_only_dms_and_groups_and_never_more_than_the_cap(monkeypatch):
    monkeypatch.setattr(directory, "MAX_DIRECT_CHANNELS", 2)
    ready = {
        "private_channels": [
            {"id": str(i), "type": 1, "last_message_id": str(i)} for i in range(1, 6)
        ]
        + [{"id": "99", "type": 0}]
    }
    assert [d.id for d in direct_channels(ready)] == ["5", "4"]


@pytest.mark.parametrize("listing", [direct_channels, voice_channels])
def test_a_ready_without_the_list_gives_an_empty_one(listing):
    assert listing({}) == []


def test_a_calls_voice_state_has_no_member_and_still_validates():
    """What Discord sends for a DM call, from a real log: user, channel, session."""
    state = VoiceState.model_validate(
        {
            "user_id": "1324027416060",
            "channel_id": "1327305798254333992",
            "session_id": "abc",
            "self_video": False,
            "self_mute": False,
            "self_deaf": True,
        }
    )
    assert state.guild_id is None and state.member == {}


def test_a_server_shows_its_icon_wherever_ready_keeps_the_hash():
    voice = [{"id": "c", "type": 2, "name": "General"}]
    ready = {
        "guilds": [
            {"id": "1", "name": "Top", "icon": "aaa", "channels": voice},
            {
                "id": "2",
                "properties": {"name": "Nested", "icon": "bbb"},
                "channels": voice,
            },
            {"id": "3", "name": "Plain", "icon": None, "channels": voice},
        ]
    }
    icons = {g.id: g.icon for g in voice_channels(ready)}
    assert icons == {
        "1": f"{CDN}/icons/1/aaa.png?size=64",
        "2": f"{CDN}/icons/2/bbb.png?size=64",
        "3": None,
    }


def test_a_chat_shows_the_other_persons_picture_and_a_group_its_own():
    ready = {
        "private_channels": [
            {
                "id": "1",
                "type": 1,
                "recipients": [{"id": "9", "username": "al", "avatar": "xx"}],
            },
            {
                "id": "2",
                "type": 1,
                "recipient_ids": ["8"],
            },
            {
                "id": "3",
                "type": 3,
                "icon": "gg",
                "recipients": [{"id": "7", "username": "cy", "avatar": "zz"}],
            },
            {"id": "4", "type": 3, "recipient_ids": ["404"]},
            {"id": "5", "type": 1, "recipients": [{"id": "6", "username": "no"}]},
        ],
        "users": [{"id": "8", "username": "bo", "avatar": "yy"}],
    }
    icons = {d.id: d.icon for d in direct_channels(ready)}
    assert icons == {
        "1": f"{CDN}/avatars/9/xx.png?size=64",
        "2": f"{CDN}/avatars/8/yy.png?size=64",
        "3": f"{CDN}/channel-icons/3/gg.png?size=64",
        "4": None,
        "5": None,
    }


def test_who_is_in_a_voice_channel_and_when_that_cannot_be_told():
    voice = [{"id": "a", "type": 2}, {"id": "b", "type": 2}, {"id": "t", "type": 0}]
    ready = {
        "user": {"id": "me"},
        "guilds": [
            {
                "id": "1",
                "channels": voice,
                "voice_states": [
                    {"channel_id": "a", "user_id": "me"},
                    {"channel_id": "a", "user_id": "x"},
                    {"channel_id": "a", "user_id": "y"},
                ],
            },
            {"id": "2", "channels": [{"id": "c", "type": 2}]},
        ],
    }
    found = voice_occupants(ready)
    assert found["a"] == {"x", "y"}
    assert found["b"] == frozenset()
    assert "c" not in found
    assert "t" not in found
