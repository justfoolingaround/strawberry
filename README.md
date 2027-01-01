<h1 align="center">Strawberry</h1>
<p align="center">A Discord video and audio streaming client for user-bots (aka self-bots), with a web remote.</p>

<h3 align="center">You will most likely get banned for using this with your user token.</h3>

## What it does

- **Streams video and audio** into a voice channel or a DM call as a Go Live stream, a camera, or audio only. End-to-end encrypted (DAVE), at any quality, no Nitro needed.
- **Plays almost anything**: local files, direct links, and whatever yt-dlp understands. H264, H265, VP8, VP9 and AV1.
- **Subtitles** from files beside the video, inside it, or in a torrent, drawn into the picture. English is picked on its own, as in VLC or mpv; the remote switches between tracks while it plays.
- **Web remote** (installable on a phone): queue, skip, pause, seek, pick the channel, change quality while playing, and resume where you left off after a restart. An optional **Statistics** screen (Settings > Developer tools) shows latency, frame rates, NACK/PLI, drops and buffer.
- **Hardware encoding and decoding** where the machine has it: a Raspberry Pi 4's media block (720p60 or 1080p30 on under a core), NVIDIA NVENC and NVDEC, Intel Quick Sync. A built-in survey (Settings > Hardware, or `strawberry-webui diagnose`) times what works, says why the rest does not and what would fix it, and keeps "auto" quality to what the machine keeps up with.
- **Command line** for one-off streams, and a **Python library** if you want to build on it.
- Logs that explain themselves, with tokens and IP addresses masked.

## Run it with Docker

No Python needed.

```sh
cp .env.example .env                        # put your token in STRAWBERRY_TOKEN
cp strawberry.example.yaml strawberry.yaml  # optional: tune the stream, folders, logging
docker compose up
```

Open http://localhost:8080 (the remote listens on 127.0.0.1 only; the container shares the host network, so this is Linux. To expose it, put a reverse proxy in front, or set `web.host`). The password is generated on first start. A container's output is kept, so it is not printed there: it is left in `/data/login-password.txt` in the data volume (`docker compose exec strawberry cat /data/login-password.txt`; delete it once noted). Only its hash is kept, so restarts neither change it nor log you out.

The image has no Node, webtorrent or ffmpeg binary, so torrents are unavailable in it and the device survey offers only PyAV's own encoders (not `ffmpeg:h264_nvenc`). On a Raspberry Pi, hardware encoding and decoding need the media devices passed in: uncomment the `devices:` and `group_add:` lines in `compose.yaml`, then run `docker compose exec strawberry strawberry-webui diagnose` once. For torrents or the system ffmpeg's NVENC, run it yourself (below).

## Run it yourself

Install [uv](https://docs.astral.sh/uv/) and `ffmpeg`, then:

```sh
uv sync
export STRAWBERRY_TOKEN=...
uv run strawberry-webui --media-dir ~/Videos     # the web remote
uv run strawberry-cli "movie.mp4" --stream       # or stream straight from the terminal
```

Torrents (magnet links and `.torrent` URLs) are optional and need Node plus the webtorrent library: `bun add -g webtorrent-cli` (or `npm i -g webtorrent-cli`). Set `STRAWBERRY_WEBTORRENT_MODULE` to the library's `index.js` if it lives somewhere unusual.

`uv run strawberry-cli --help` lists every option. Settings live in `strawberry.yaml`; each is documented in [`strawberry.example.yaml`](strawberry.example.yaml) and can be overridden with `STRAWBERRY_<SECTION>__<KEY>`.

## As a library

```python
import asyncio
from strawberry import Strawberry


async def main():
    async with Strawberry(token) as client:
        voice = await client.join(channel_id)
        await voice.go_live("movie.mp4", codec="H264", duration=60)


asyncio.run(main())
```

`go_live`, `camera` and `play` run until cancelled or until `duration` seconds have passed.

## Web remote

Flags, password handling and the HTTP/WebSocket API: [`webui/README.md`](webui/README.md) and [`webui/API.md`](webui/API.md).
