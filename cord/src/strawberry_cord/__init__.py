"""Cord: Discord voice and Go Live, with a Straw Player doing the media.

    async with Cord() as cord, Discord(token) as discord:
        voice = await cord.join(discord, channel_id)
        async with voice.open_go_live("film.mkv") as playback:
            ...  # it plays until the block ends; `playback` pauses, seeks, switches

What is named here is the whole interface; the modules below it may change."""

from strawberry_cord.client import NotConnected, PlayerError
from strawberry_cord.constants import CODECS, SOFTWARE
from strawberry_cord.directory import ChannelInfo, DirectInfo, GuildInfo
from strawberry_cord.discord import Discord
from strawberry_cord.facade import Cord, VoiceSession
from strawberry_cord.gateway import (
    GatewayClosed,
    InvalidToken,
    StreamUnavailable,
    VoiceUnavailable,
    user_id_of,
)
from strawberry_cord.models import (
    AudioInfo,
    CodecName,
    MediaInfo,
    StreamStats,
    SubtitleFormat,
    SubtitleInfo,
    VideoInfo,
)
from strawberry_cord.models import PlanPatch as Plan
from strawberry_cord.playback import Playback, Preview
from strawberry_cord.process import PlayerUnavailable
from strawberry_cord.survey import (
    Bitrate,
    PlanPoint,
    ProbeJob,
    ProbeResult,
    Qualified,
    Recommendation,
    Survey,
    SurveyFailed,
)
from strawberry_cord.tracks import (
    Media,
    Picture,
    Playable,
    Still,
    SubtitleFile,
    Subtitles,
    SubtitleStream,
    media,
)

__all__ = [
    "CODECS",
    "SOFTWARE",
    "AudioInfo",
    "Bitrate",
    "ChannelInfo",
    "CodecName",
    "Cord",
    "DirectInfo",
    "Discord",
    "GatewayClosed",
    "GuildInfo",
    "InvalidToken",
    "Media",
    "MediaInfo",
    "NotConnected",
    "Picture",
    "Plan",
    "PlanPoint",
    "Playable",
    "Playback",
    "PlayerError",
    "PlayerUnavailable",
    "Preview",
    "ProbeJob",
    "ProbeResult",
    "Qualified",
    "Recommendation",
    "Still",
    "StreamStats",
    "StreamUnavailable",
    "SubtitleFile",
    "SubtitleFormat",
    "SubtitleInfo",
    "SubtitleStream",
    "Subtitles",
    "Survey",
    "SurveyFailed",
    "VideoInfo",
    "VoiceSession",
    "VoiceUnavailable",
    "media",
    "user_id_of",
]
