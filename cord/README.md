# Cord

Discord voice and Go Live for a user account, sent by a [Straw Player](../player/README.md).

Cord is the client of a media node, as Lavalink clients are. It talks to Discord's main gateway (log in, join a channel, start and stop a stream), starts the player or connects to one, and tells it what to play. No media passes through Python. It does not know where a link came from or who asked for it.

## From a terminal

```sh
(cd ../player && cargo build --release)
export STRAW_PLAYER=$PWD/../player/target/release/straw-player
export STRAW_DISCORD_TOKEN=...          # or --token-file PATH

uv run cord play film.mkv --channel 123 --go-live
uv run cord play one.mp3 two.mp3 --channel 123 --loop
uv run cord info                        # what the player is and can do
```

`cord play SOURCE [SOURCE...] --channel ID` plays local files and direct http(s) links in order, then leaves. Ctrl-C leaves at once.

| Option | What |
|---|---|
| `--channel ID` | The voice channel (or a private call's channel) |
| `--guild ID` | Its guild; looked up when left out |
| `--go-live` | Go Live with picture and sound; without it, only the sound goes to the channel |
| `--width`, `--height`, `--fps`, `--bitrate` | The Go Live picture: 1280, 720, 30 and 4000000 bits/s unless given |
| `--loop` | Start over after the last source |
| `--token-file PATH` | Read the Discord token from a file instead of `STRAW_DISCORD_TOKEN` |
| `--player PATH` | The player binary; else `STRAW_PLAYER`, else `straw-player` on `PATH` |

`cord -v` (before the command) logs more, `-q` only warnings and errors. Logs never carry the token, and links lose their credentials and query strings. It exits with 1 if something could not be played or a connection was lost.

To use the machine's hardware encoder, survey it once and point the player at the result:

```sh
$STRAW_PLAYER diag survey --out device.json
export STRAW_SURVEY=$PWD/device.json
```

## As a library

```python
import asyncio

from strawberry_cord import Cord, Discord


async def main(token: str, channel_id: str) -> None:
    async with Discord(token) as discord, Cord() as cord:
        voice = await cord.join(discord, channel_id)
        async with voice.open_go_live("film.mkv", repeat=False) as playback:
            finished = asyncio.Event()
            playback.when_finished(finished.set)
            await finished.wait()
        await voice.leave()
```

What `strawberry_cord` itself exports is the interface; its modules are not.

- `Cord` starts a player, or uses one on another machine (`base_url` and `token`, with `certificate` if no public authority vouches for its TLS), and also answers `probe` (what a file or link holds), `still` (one picture from it) and `survey` (what the machine's hardware can do).
- `open_go_live`, `open_camera` and `open_audio` yield a `Playback`: `play` (switch to another item), `pause`, `resume`, `seek`, `skip`, `retune`, `stall`, `preview`, `stats`, and `lost`, an event set when a connection is gone for good.
- If the player is restarted or dies, a playback goes on by itself where it was, joining Discord again if it must; only when that fails is it `lost`.
- A source is a path, a link, or a `Media` with its headers, separate sound and start; a `Picture` is a screen you draw yourself.

[`NOTES.md`](NOTES.md) says how it behaves in detail.

## Tests

```sh
(cd ../player && cargo build -p straw-player)   # for the tests that run the real player
uv run pytest
```

See [`tests/README.md`](tests/README.md). `testing/` is a package of its own, with the fake Discord, the generated media and the viewer that other projects' tests use too.
