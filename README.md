<h1 align="center">Strawberry</h1>
<p align="center">Discord voice and Go Live streaming for user accounts, end-to-end encrypted (DAVE).</p>

<h3 align="center">You will most likely get banned for using this with your user token.</h3>

Three projects, each using only the public interface of the one before it:

| | What | Knows nothing of |
|---|---|---|
| [**Player**](player/README.md) (`player/`, Rust) | The media node: reads files and links, decodes, encodes (H264, H265, VP8, VP9, AV1; in software or on a Raspberry Pi 4, NVENC or Quick Sync), and holds the Discord voice and Go Live connections | accounts, queues, where links come from |
| [**Cord**](cord/README.md) (`cord/`, Python) | A library and a command: logs in to Discord, joins channels, starts streams, and drives a player | the web remote, where links come from |
| [**Remote**](remote/README.md) (`remote/`, Python and TypeScript) | The web remote for a phone or a PC: queue, search, library, seeking, quality, and the extensions that resolve YouTube, Twitch and other links | how Cord talks to Discord or to the player |

Player is to Cord what a Lavalink node is to its client. No media passes through Python.

## Run the remote

Build the player (Rust, and FFmpeg 7.1's development headers: see [`player/README.md`](player/README.md#building)), then start the remote with [uv](https://docs.astral.sh/uv/):

```sh
(cd player && cargo build --release)
export STRAW_PLAYER=$PWD/player/target/release/straw-player
cd remote
cp strawberry.example.yaml strawberry.yaml      # the token, the media folder, the port
uv run strawberry-remote                        # http://127.0.0.1:8080
```

To play something from a terminal instead, use [`cord play`](cord/README.md#from-a-terminal).

## Working on it

Each folder has its own dependencies, lock file, tests and README; nothing is shared between them but the interfaces above. Changes are checked in the folder they are made in.
