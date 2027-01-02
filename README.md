<h1 align="center">Strawberry</h1>
<p align="center">Discord voice and Go Live streaming for user accounts, end-to-end encrypted (DAVE).</p>

<h3 align="center">You will most likely get banned for using this with your user token.</h3>

A media node and its client, split as Lavalink splits them, and a web UI on top:

- **Straw Player** ([`player/`](player/README.md)) is a Rust binary. It holds the Discord voice and Go Live connections and the whole media pipeline: reading files and links, decoding, scaling, encoding (H264, H265, VP8, VP9, AV1; in software or on a Raspberry Pi 4, NVENC or Quick Sync), RTP and DAVE.
- **Straw Link** (`link/`) is its Python client, with a command line. It talks to Discord's main gateway (log in, join a channel, start and stop a Go Live), starts the player and tells it what to play. No media passes through Python.
- **The web UI** ([`webui/`](webui/README.md)) is a remote for a phone or a PC: a queue, search, seeking, quality, YouTube and Twitch links. It plays through Straw Player; its app is in `src/`.

They speak a small REST + WebSocket protocol on loopback, described in [`player/README.md`](player/README.md#protocol-v1), so another client can drive the player too.

## Build and run

Build the player (it needs a Rust toolchain and FFmpeg 7.1's development headers; see [`player/README.md`](player/README.md#building)), then install the client with [uv](https://docs.astral.sh/uv/):

```sh
(cd player && cargo build --release)
uv sync
export STRAW_PLAYER=$PWD/player/target/release/straw-player
export STRAW_DISCORD_TOKEN=...          # or --token-file PATH

uv run straw-link play film.mkv --channel 123 --go-live
uv run straw-link play one.mp3 two.mp3 --channel 123 --loop
uv run straw-link info                  # what the player is and can do
```

`straw-link play SOURCE [SOURCE...] --channel ID` plays local files and direct http(s) links in order, then leaves. Ctrl-C leaves at once.

| Option | What |
|---|---|
| `--channel ID` | The voice channel (or a private call's channel) |
| `--guild ID` | Its guild; looked up when left out |
| `--go-live` | Go Live with picture and sound; without it, only the sound goes to the channel |
| `--width`, `--height`, `--fps`, `--bitrate` | The Go Live picture: 1280, 720, 30 and 4000000 bits/s unless given |
| `--loop` | Start over after the last source |
| `--token-file PATH` | Read the Discord token from a file instead of `STRAW_DISCORD_TOKEN` |
| `--player PATH` | The player binary; else `STRAW_PLAYER`, else `straw-player` on `PATH` |

`straw-link -v` (before the command) logs more, `-q` only warnings and errors. Logs never carry the token, and links lose their credentials and query strings. It exits with 1 if something could not be played or a connection was lost.

To use the machine's hardware encoder, survey it once and point the player at the result:

```sh
$STRAW_PLAYER diag survey --out device.json
export STRAW_SURVEY=$PWD/device.json
```

## The web UI

```sh
cp strawberry.example.yaml strawberry.yaml      # the token, the media folder, the port
uv run strawberry-webui                         # http://127.0.0.1:8080
```

It finds the player as `straw-link` does (`STRAW_PLAYER`, or `wire.straw_player`), and hands it the survey made under Settings > Hardware. Straw Player cannot draw subtitles yet, so the web UI offers them only with the older engine in Python (`wire.engine: python`). More in [`webui/README.md`](webui/README.md).

## As a library

```python
import asyncio

from strawberry_link.discord import Discord
from strawberry_link.facade import StrawLink


async def main(token: str, channel_id: str) -> None:
    async with Discord(token) as discord, StrawLink() as link:
        await link.start(discord.user_id)
        voice = await link.join(discord, channel_id)
        async with voice.open_go_live("film.mkv", repeat=False) as playback:
            finished = asyncio.Event()
            playback.when_finished(finished.set)
            await finished.wait()
        await voice.leave()
```

`open_go_live`, `open_camera` and `open_audio` yield a `RemotePlayback`: `play` (switch to another item), `pause`, `resume`, `seek`, `skip`, `retune`, `preview`, `stats`, and `lost`, an event set when a connection is gone for good. [`link/NOTES.md`](link/NOTES.md) says how it behaves in detail.

## Tests

```sh
uv run pytest                                            # Straw Link, the web UI, and all of it end to end
(cd player && cargo test --workspace)
```

The end-to-end tests need the debug binary (`cargo build -p straw-player`) and are skipped without it. No test needs the network or a Discord account. See [`tests/README.md`](tests/README.md).
