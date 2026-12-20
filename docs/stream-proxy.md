# Stream proxy

`strawberry.ext.streamproxy` (extension id `stream-proxy`) serves a stream to the player from this machine. The player (ffmpeg through PyAV) is given a plain `http://127.0.0.1:<port>/…` address; the proxy fetches the real one in Python.

**What it does today**
- Sends the headers the source asked for (yt-dlp's per-format `http_headers`, a site's own `Origin`/`Referer`) on every playlist and segment request.
- Reads HLS with Python's certificate store, so hosts ffmpeg's bundled TLS cannot verify (Twitch segment hosts) work.
- Passes signed addresses through byte for byte (YouTube's signed segment URLs break if they are re-encoded).
- Gives local addresses a media extension (ffmpeg's HLS reader refuses addresses without one) and signs them, so only addresses it handed out are fetched.
- Applies a source's own `SegmentFilter` to media playlists. Twitch's lives in `ext/twitch/ads.py` and drops stitched-in ad segments (date ranges of class `twitch-stitched-ad`, segments titled "Amazon"); the proxy knows nothing about Twitch.
- Passes `Range` requests on. Logs hosts and statuses, never full addresses.

**Following a live stream** (`wrap(..., follow=True)`): the player gets one continuous MPEG-TS address (`/follow/…`) instead of a playlist. The proxy reloads the playlist on a steady clock (once a new segment's length has passed, or half the target duration when nothing was new), starts two segments from the newest listed one, and sends each segment as it arrives, including segments the source announces before they are finished (Twitch's `#EXT-X-TWITCH-PREFETCH`; a filter's `ahead()`). Segments are told apart by their media sequence number, not their address: Twitch renames a fragmented MP4 segment once it is finished. Fragmented MP4 (Twitch's Enhanced Broadcasting, `#EXT-X-MAP`) goes out as one MP4 stream: the init section first, and again whenever it changes. This is how streamlink reads Twitch. ffmpeg's own HLS reader reloads only after finishing a segment and waits a whole segment from there, so it fell behind about 0.3 s per segment and ran dry. A break where every listed segment is cut is waited out for up to a minute, after which the playlist goes through whole. Twenty seconds with nothing new ends the stream.

**How far behind live**: each followed stream keeps which seconds it sent and when the broadcaster captured them (`#EXT-X-PROGRAM-DATE-TIME`, carried forward to announced segments). `captured_at(address, seconds)` answers for the player's position; the web UI shows it as "Live · N s behind", and clicking that reopens the item at the newest moment (`POST /api/player/live`).

**How a source uses it**: declare `requires = ["stream-proxy"]`, get `host.service("stream-proxy", StreamProxy)`, and return `proxy.wrap(streams, segments=<filter or None>, follow=<live?>)`. Streams from any source that carry `headers`, or are HLS, are wrapped by the registry without the source doing anything.

**Not done yet**: retries with backoff, a cookie jar per stream, handshakes (POST/token before the media address), refreshing an expired address mid-stream, DASH, subtitle/thumbnail downloads sharing the stream's headers. Thumbnails that insist on a referer are a separate, smaller route (`/api/picture`, declared by `pictures`/`referer` in a manifest).

**Twitch live channels** are not taken from yt-dlp: `ext/twitch` asks for the playlist as streamlink does (persisted `PlaybackAccessToken` with `playerType=embed`, usher URL, Referer/Origin `player.twitch.tv`) and opens one muxed variant, so there is no separate audio stream. A refusal is reported or falls back to yt-dlp; no browser/integrity check is answered.
