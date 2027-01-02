"""Constants of strawberry_remote.ext.streamproxy."""

HOST = "127.0.0.1"
"""The proxy listens on this machine only."""

SESSION_LIMIT = 64
"""How many streams are remembered at once; the oldest is forgotten first."""

PREROLL_WAIT_SECONDS = 60.0
"""How long an emptied playlist is waited on before it is answered whole."""

MAX_PREROLL_WAIT_SECONDS = 300.0
"""The longest an ad break may be waited out."""

POLL_SECONDS = 2.0
"""How often an emptied playlist is asked for again."""

CONNECT_SECONDS = 15.0
"""How long to wait to reach the real server."""

READ_SECONDS = 30.0
"""How long the real server may be silent mid-answer."""

CHUNK_BYTES = 64 * 1024
"""How much of a segment is passed on at a time."""

PLAYLIST_MARK = b"#EXTM3U"
"""Every HLS playlist starts with this."""

PASSED_HEADERS = ("Content-Type", "Accept-Ranges", "Content-Range", "Content-Length")
"""What of the real answer is passed on with a segment."""

SIGNATURE_BYTES = 12
"""How much of the HMAC tags a local address."""

PLAYLIST_SUFFIX = ".m3u8"
"""ffmpeg refuses addresses without a media extension; playlists get this."""

SEGMENT_SUFFIX = ".ts"
"""Segments whose real address has no extension get this."""

INIT_SUFFIX = ".mp4"
"""Initialisation sections get this when their real address has no extension."""

FOLLOW_PATH = "follow"
"""Local addresses under this serve a live playlist's segments as one stream."""

LIVE_EDGE_SEGMENTS = 2
"""Where a followed stream starts, counted back from the newest listed segment
(announced ones included). Measured on Twitch: 2 sits 2-6 s behind live with
about 2 s in hand; 3 adds 2.5 s of delay; 1 leaves under a second in hand."""

MAX_LIVE_EDGE_SEGMENTS = 4
"""The furthest behind the live edge a followed stream may be set to start."""

STREAM_TYPE = "video/mp2t"
"""What a followed stream is served as: its segments, one after another."""

MP4_TYPE = "video/mp4"
"""What a followed stream of fragmented MP4 is served as."""

QUEUED_SEGMENTS = 8
"""How many segments may wait to be sent before the reloader waits too."""

STALL_SECONDS = 20.0
"""How long a followed playlist may offer nothing new (outside an ad break) before
the stream is ended, so the player fails instead of waiting for ever."""

SHUTDOWN_SECONDS = 1.0
"""How long open answers may run on once the proxy stops; then they are cut, so a
player reading a live stream sees it end instead of waiting for ever."""

TIMELINE_SEGMENTS = 64
"""How many sent segments a followed stream remembers the capture time of."""
