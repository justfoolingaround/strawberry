"""Constants of strawberry_remote.core.signaling."""

CDN = "https://cdn.discordapp.com"

ICON_SIZE = 64

VOICE_CHANNEL_TYPES = frozenset({2, 13})

MAX_DIRECT_CHANNELS = 60

FATAL_CLOSE_CODES = frozenset({4004, 4010, 4011, 4012, 4013, 4014})

SESSION_ENDED_CLOSE_CODES = frozenset({4007, 4009})

RECONNECT_DELAY = 1.0

RECONNECT_DELAY_MAX = 30.0

SEND_WAIT_SECONDS = 30.0

STREAM_CREATE_WAIT_SECONDS = 8.0

STREAM_CREATE_ATTEMPTS = 2

STREAM_DELETE_WAIT_SECONDS = 3.0

INVALID_SESSION_DELAY = (1.0, 5.0)

RESPONSE_POLL_SECONDS = 0.25

RECONNECT_CLOSE_CODE = 4000

SOCKET_CLOSE_TIMEOUT_SECONDS = 5

BOT_TOKEN_PREFIX = "Bot "

VOICE_CAPABILITIES = 1 << 7

DM_TYPE = 1

GROUP_DM_TYPE = 3

STAGE_CHANNEL_TYPE = 13

CLOSE_CODE_MEANINGS: dict[int, str] = {
    4004: "Discord rejected the token; check that it is a current user token",
    4010: "Discord refused the connection as an invalid shard",
    4011: "Discord requires sharding for this account",
    4012: "Discord does not support this gateway version",
    4013: "Discord rejected the requested intents",
    4014: "Discord rejected intents this account may not use",
}
