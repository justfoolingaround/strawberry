# strawberry-remote HTTP API

Everything is under `/api`, JSON in and out. The frontend is served at `/`.
Errors are `{"detail": "human readable message"}` with a 4xx/5xx status.
Auth is a cookie (`sb_session`, HttpOnly, SameSite=Strict) set by `/api/login`;
every other `/api` route and the WebSocket answer `401` without it. On `401`
the UI shows the login screen.

Types are defined in `src/strawberry_remote/models.py`; this is the same thing
as TypeScript.

```ts
type Mode = "go_live" | "camera" | "audio";
type Status = "idle" | "connecting" | "playing" | "paused" | "error";
interface Item { id: string; title: string; kind: "file" | "url"; detail: string;
               duration: number | null;    // seconds: files when queued, links once looked up
               auto: boolean;              // queued by autoplay; it gives way to anything a person adds
               channel: string | null;     // who made it, once looked up
               site: string | null;        // the place it is from, like "YouTube"
               adult: boolean }            // from an adult source (see Adult sources)
interface Channel { guild_id: string | null; channel_id: string;
                    guild_name: string | null; channel_name: string | null }
interface Settings { mode: Mode; codec: string; profile: "high" | "balanced" | "fast";
                     resolution: string; fps: string; keep_open: boolean; adult: "off" | "blur" | "show"; incognito: boolean; autoplay: boolean;
                     subtitles: "auto" | "off";   // the default for each item
                     subtitle_languages: string[] } // shown automatically, best first, e.g. ["en"]
interface SubtitleTrack { id: string; label: string; language: string | null; // ISO, e.g. "en", "pt-br"
                          forced: boolean; default: boolean }
interface Subtitles { tracks: SubtitleTrack[];
                      selected: string | null;  // id of the track on screen
                      mode: string;             // "auto", "off" or the id asked for
                      loading: boolean }        // the chosen track is still being read
interface State {
  status: Status;
  phase: string | null;      // while "connecting": what is happening (spinner caption)
  ready: boolean;            // Discord gateway is connected
  channel: Channel | null;   // joined voice channel, if any
  settings: Settings;
  current: Item | null;
  position: number;          // seconds into the media
  position_at: number;       // server unix time (seconds) when `position` was true
  duration: number | null;   // null = unknown (live)
  seekable: boolean;
  queue: Item[];             // upcoming items, not including `current`
  error: string | null;
  up_next_ready: boolean | null;  // the next item is already opened; null with nothing queued
  health: "smooth" | "catching_up" | "poor" | null;  // how the stream is holding up; null when not streaming
  behind_live: number | null;  // seconds between when the broadcaster captured what is being sent and now; null unless a live stream says
  subtitles: Subtitles | null;  // the item playing's tracks; null when nothing is playing
}
interface Directory { guilds: { id: string; name: string;
                      channels: { id: string; name: string; stage: boolean }[] }[] }
interface Listing { path: string; parent: string | null;
                    entries: { name: string; kind: "dir" | "file"; size: number | null }[] }
interface Info { codecs: string[]; modes: Mode[]; profiles: string[];
                 media_browsing: boolean; developer_tools: boolean; version: string;
                 search: SearchSource[] }
interface Glyph { path: string; viewbox: string }   // SVG path data only; paint it in your own colour
interface SearchSource { id: string; label: string; hint: string; icon: Glyph | null }
interface SearchHit { source: string; url: string; title: string; channel: string | null;
                      duration: number | null; live: boolean; playable: boolean;
                      thumbnail: string | null; detail: string | null }
interface ExtensionReport { id: string; name: string; kind: "source" | "dependency";
                            version: string; description: string; icon: Glyph | null;
                            requires: string[];
                            capabilities: number;   // flags: 1 metadata, 2 streams, 4 listing,
                                                    // 8 search, 16 peek, 32 yt-dlp
                            offers: string[];       // the same, by name
                            state: "dormant" | "ready" | "failed"; problem: string | null }
```

## Search and extensions

Where media comes from is up to *extensions* (see `docs/extensions.md`): YouTube,
Twitch and yt-dlp ship with Strawberry; others install into the `strawberry.ext`
namespace and are found at start-up.

- `GET /api/search?q=<text>&source=<id>&limit=<1..25>` returns `SearchHit[]`,
  best first (`source` defaults to `youtube`; `q` is 1 to 200 characters). `404`
  for a source that cannot be searched, `502` with the source's reason when it
  did not answer. Queue a hit with `POST /api/queue` and its `url` (and `title`,
  so the queue does not look it up again). `playable: false` is an offline channel.
- `GET /api/listing?url=<link>` says what a link holds, for choosing before anything is
  queued: `{ multiple: boolean, title: string | null, entries: {url, title, duration}[],
  truncated: boolean }`. `multiple: false` means the link is one thing (add it as it is; no
  entries are listed). Each entry's `url` stands alone. A playlist, a torrent and a Twitch
  category are all answered the same way. Reading a torrent's file list can take up to 45 s.
- `POST /api/queue/many` `{ items: {url, title?, duration?}[1..500], play_next?, title? }`
  queues the picked entries in the order given, as one notice. `422` if any is a link
  nothing plays (and nothing is queued). ("Play all" is this with every entry.)
- `info.search` lists the sources that can be searched, in the order to offer
  them, each with the icon its extension brought.
- `GET /api/extensions` returns an `ExtensionReport[]`: every extension found,
  whether it is `dormant` (found, not needed yet), `ready` or `failed`, and if failed why. A broken extension never stops the server.
  `settings: true` when it has settings to change.
- `GET /api/extensions/{id}/settings` returns a `SettingsForm`: `schema` (the
  settings' JSON Schema; a number may carry a `unit`), `values` (every value but the
  secrets) and `secrets` (`{name: is it set}`; a secret's value is never sent). `404`
  for an extension that is unknown or has no settings.
- `PUT /api/extensions/{id}/settings` `{ values: {name: value} }` changes only the
  names given (`null` clears a secret) and returns the new `SettingsForm`. They are
  kept, and a running extension takes them at once. `422` with
  `{detail: {problems: {name: why}}}` when a value does not fit; nothing is changed.

## Loading

`status: "connecting"` covers everything between asking for an item and frames
flowing: `phase` says which step (`"Resolving the link with yt-dlp..."`,
`"Opening the file..."`, `"Connecting to Discord..."`,
`"Starting the stream..."`, and `"Seeking..."` after a seek). `phase` is null
in every other status. Show a spinner and the phase text; disable play/pause.

## Time

While `status === "playing"` the current position is
`state.position + (Date.now()/1000 - state.position_at)` **only if the browser
clock agrees with the server clock, which it may not** (a phone can be minutes
off). So do not use `position_at` against the local clock. Instead, when a state
arrives, record `receivedAt = performance.now()` and show
`state.position + (performance.now() - receivedAt)/1000` while playing, and
`state.position` while paused. (`position_at` is informational.) Clamp to
`duration` when known. The server pushes a fresh state about once a second
while playing, so drift is corrected continuously.

## Routes

| Method & path | Body | Result |
|---|---|---|
| `POST /api/login` | `{password}` | `204` + cookie; `401` wrong; `429` too many tries |
| `POST /api/logout` | | `204` |
| `GET /api/info` | | `Info` |
| `GET /api/state` | | `State` |
| `GET /api/stats` | | `Stats`: latencies (gateway, media heartbeat), video/audio rates, NACK/PLI/FIR/RTX, drops, buffer, process (`cpu_percent` is per core, so 193 is about two cores; `cores` is the whole machine; `busiest_threads` is what adds up to `cpu_percent`) |
| `GET /api/health` | | `{ok: true}`, no login needed (container health check) |
| `GET /api/diagnostics` | | `DiagnosticsStatus`: `{state: idle\|running\|done\|failed\|cancelled, results, survey, error, run, stopping, can_start, blocked}`; `results` grows while running, `survey` is the kept one (with `made_at`, seconds since 1970), `run` counts surveys started, `stopping` says a stop was asked and the probe in hand is finishing, `can_start`/`blocked` say whether a survey may start now and why not |
| `POST /api/diagnostics` | | `DiagnosticsStatus` (starts the device survey; `409` with `blocked` as the reason while playing or while one runs; an idle open stream is closed for the survey and reopened after) |
| `DELETE /api/diagnostics` | | `DiagnosticsStatus` (stops it after the probe in hand; `409` when none runs) |
| `GET /api/directory` | | `Directory` (guilds with voice channels) |
| `POST /api/voice/join` | `{channel_id, guild_id?}` | `State` |
| `POST /api/voice/leave` | | `State` |
| `POST /api/settings` | `{mode?, codec?, profile?}` | `State` (applies from the next item) |
| `POST /api/queue` | `{url?` or `file?, title?, play_next?}` | `State` (exactly one of url/file; starts playing if idle and a channel is joined). Answers at once: a link is queued under its address and takes its real title and length in a later `state` push once yt-dlp has read the page |
| `DELETE /api/queue/{id}` | | `State` |
| `POST /api/queue/{id}/move` | `{to}` (index in `queue`) | `State` |
| `POST /api/queue/clear` | | `State` |
| `POST /api/player/play` | | `State` (start the queue if idle) |
| `POST /api/player/pause` | | `State` |
| `POST /api/player/resume` | | `State` |
| `POST /api/player/stop` | | `State` (ends the current item; the queue is kept) |
| `POST /api/player/skip` | | `State` (next item) |
| `POST /api/player/live` | | `State`; a live stream is reopened at its newest moment (409 when nothing live is playing) |
| `POST /api/player/seek` | `{position}` or `{delta}` | `State`; `409` if not `seekable` |
| `POST /api/subtitles` | `{track}`: `"auto"`, `"off"` or a track id | `State`; `409` when nothing is playing or the item has no such track |
| `GET /api/files?path=` | | `Listing` (media folder, relative path; `404` if disabled) |

`file` in a queue request is a path relative to the media folder, as returned by
`/api/files` (e.g. `"movies/a.mp4"`).

## WebSocket `GET /api/ws`

Server → client only (client messages are ignored; commands go over HTTP).
First message is the current state, then one after every change and about once
a second while playing.

```ts
{ type: "state"; state: State }
{ type: "notice"; level: "info" | "warning" | "error"; message: string }   // show as a toast
```
The socket closes with code 4401 if unauthenticated. Reconnect with
exponential backoff (0.5s up to 10s) and re-fetch `/api/state` on reconnect.

## Stream, notices, playlists, resolution, tune-in

- **One stream.** The Go Live / camera stream opens on the first item and stays
  open between items and when idle (`State.live`), showing a status screen
  (what is loading, what is next, errors). `Settings.keep_open = false` closes it
  when the queue empties. Audio mode still opens per item.
- **Adult sources.** `Settings.adult` (`"off"` default, `"blur"`, `"show"`;
  `POST /api/settings {adult}`). A source marked `adult = true` in its manifest takes no part
  while it is `off`: it is not in `GET /api/info`'s `search`, cannot be searched
  (404), is left out of the extension report, and a link of its own is refused with 403 when
  queued. With `blur`, `Item.adult` and `SearchHit.adult` tell a client which thumbnails to
  hide; the web remote blurs them. Changing it needs `GET /api/info` again (the sources
  change). Nothing but the remote's settings turns it on.
- **Incognito.** `Settings.incognito` (default `false`; `POST /api/settings {incognito}`): nothing
  watched is kept on this machine. No row is added to the history (`GET /api/history` keeps
  what was there before), the saved session holds no queue or current item, and titles, links and
  command arguments are logged as `(private)`. It is saved with the other settings, so it stays on
  across a restart. It hides nothing from Discord, the torrent swarm or the source site, and a
  library's own debug output (yt-dlp, the torrent engine) is not filtered.
- **Autoplay.** `Settings.autoplay` (default `false`; `POST /api/settings {autoplay}`):
  when an item starts and nothing is queued, the item's source is asked what follows
  (the next episode of a torrent, YouTube's up next). The answer joins the queue as one
  item with `auto: true`. It is shown, can be removed or skipped like any item, and is
  replaced by whatever a person adds. Sources with nothing to offer queue nothing.
- **Subtitles.** Text subtitles are drawn into the picture, so every viewer sees them.
  An item's tracks come from three places: files next to a local file (`Film.en.srt`,
  or a `Subs/` folder), subtitle streams inside the media (`.mkv`), and files that go
  with a link (a torrent's, a site's captions). ASS and YouTube's own captions keep
  their colours, places and word timing; the rest get one plain style. Captions made by
  speech recognition are listed as "(automatic)", and machine translations as
  "(translated)", only into `Settings.subtitle_languages`; neither is ever picked by
  `"auto"`. `Subtitles.tracks` lists them for the item playing, and
  `Settings.subtitles = "auto"` (the default) shows the first track in
  `Settings.subtitle_languages` (default `["en"]`) that exists, as VLC and mpv do;
  nothing is shown if none matches. `POST /api/subtitles {track}` switches while
  playing (what was read ahead is made again, a short hiccup): a track id applies to the item playing (and stays through
  a stream reopening), `"off"` and `"auto"` also become `Settings.subtitles` for the
  items after it. While a file is still being fetched `loading` is true; the item
  plays meanwhile. One that cannot be fetched or read leaves the list, with a notice.
  Bitmap subtitles (DVD, Blu-ray) are not shown. Fonts are the player machine's, and
  those that came with an `.mkv`.
- **Settings** gained `resolution` (`1080p`..`240p`, default `720p`), `fps`
  (`60|30|15`) and `keep_open`. Changing mode, codec, profile, resolution or fps
  reopens the stream; a playing item resumes where it was. `GET /api/info` lists
  `resolutions` and `frame_rates`. Sources are scaled to fit (letterboxed), so
  a lower setting also lowers the bitrate.
- **Notices** (WebSocket `{type:"notice"}`): `id, level (info|success|warning|error),
  kind (queued|playlist|upnext|error|...), title, message, ttl_ms`, plus `count`
  (playlist), `seconds` (upnext), `position` (queued). Whether to show them is a
  per-browser choice made by the client.
- **Playlists.** `POST /api/queue {url, playlist?}`: a link that is only a
  playlist is expanded; a video link that also names one is a single video unless
  `playlist: true`. Entries are queued by page URL and resolved to streams when
  their turn comes (the next one is opened ahead, `PREFETCH_SECONDS` before the end).
- **Preview.** `GET /api/preview.mjpg` is `multipart/x-mixed-replace` JPEG, ~4 fps,
  decoded from what is actually being sent. 409 when no stream is open. (The web
  UI no longer has a "Tune in" button; the endpoint remains.)
- **Artwork.** `GET /api/artwork.jpg` is one JPEG of what is playing, for a client
  to ask for again every few seconds (it is not live; `Cache-Control: no-store`).
  It is the stream as sent, so a video shows its current picture and an audio
  file with cover art shows the cover. In audio-only mode nothing is sent, so a
  local file's own picture is read instead. 204 when there is nothing to show
  (idle, still connecting, or a link in audio-only mode). The first request
  starts the decoding; it stops `ART_KEEP_SECONDS` (15 s) after the last.

## Quality, buffering and seeking

- **Quality.** `Settings.resolution` / `fps` default to `"auto"`: the highest the
  video has, up to 1080p60 (all Discord carries), and for yt-dlp the best format
  up to that height. The stream opens at 1080p30 and reopens once if an item
  needs more; it never shrinks. A fixed setting (`1080p`..`240p`, `60|30|15`)
  scales to fit, lowers the bitrate, and makes yt-dlp fetch no more than that.
- **Buffering.** A file is decoded and encoded ahead (20 s, at most 3x real time)
  and the last 10 s sent are kept. The producer waits when full; nothing is
  discarded while the sender is held (pause, start gate, seek). Live sources keep
  a one second queue and drop the oldest. `State.buffered` is how far into the
  media what is ready reaches.
- **Waiting on the source.** `State.buffering` is set while playback has caught up
  with what is ready: `{have, need, eta, text, fraction}`, bytes ready and bytes
  wanted before it carries on (4 s of the stream), the seconds that will take at
  the present rate (null if nothing is arriving), and `text` ready to show:
  `2.4MiB/10MiB (for approx. 2 seconds)` (or `(stalled)`). Pushed about twice a
  second while it lasts. The server does not yet put a screen on the stream for
  viewers while it waits.
- **Seeking.** Inside the buffer a seek moves the read position to the nearest
  keyframe (about one a second; within 1.5 s) and shows again in tens of
  milliseconds. Outside it the source is reopened at the target, as before.
  The response and `position` report where it landed.
- **Prefetch.** 30 s before an item ends the next is opened and its first
  seconds are decoded, so the change has no gap.

## Hardware and the device survey

- **The survey.** `strawberry-remote diagnose [--json]`, or `POST /api/diagnostics`,
  times every encoder and decoder this machine has (PyAV's own, and the system
  ffmpeg's `ffmpeg:h264_nvenc`/`ffmpeg:h264_qsv` where PyAV's cannot open), alone
  and as a whole pipeline at 1080p60, 1080p30, 720p60, 720p30 and 480p30. Each
  probe runs in its own process with a deadline, so a hung driver is reported,
  not waited on. A failed probe says why and what would fix it (`explanation`,
  `remedy`: an old NVIDIA driver, a missing Quick Sync runtime, a missing device).
  The result is kept in the state folder (`device.json`) until PyAV, FFmpeg, the
  core count or the machine changes.
- **Using it.** `Settings.hardware` (`"auto"`, default, or `"off"`;
  `POST /api/settings {hardware}`): auto encodes and decodes on what the survey
  recommends, keeps "auto" quality within the sizes and rates that kept up (a Pi 4
  makes 720p60 and 1080p30, so a 60 fps item plays at 720p60), and asks yt-dlp and
  Twitch for renditions at those rates (H.264 first when it decodes in hardware).
  A setting chosen by hand is kept as chosen. Off is software, as before.
  Changing it restarts the stream once. Without a survey, everything stays in
  software at the sizes asked for.
- **Playback comes first.** A survey is refused while something plays; queueing
  something during a survey stops it after the probe in hand. A stopped or failed
  survey is not kept and changes nothing. Probes encode at the bitrate the stream
  would use for that size and rate, and a pipeline counts only if nearly every
  picture comes out, in order.
- **A stalled encoder.** A system-ffmpeg encoder that stops taking pictures, or
  takes them and returns none, is killed after a few seconds; the item and the
  idle slate carry on in software.

## Picking up where it stopped, and the report of what was played

A small SQLite file keeps the bookkeeping (`--state-db`, `[webui] state_db`, default
`$XDG_STATE_HOME/strawberry/webui.sqlite3`; standard library `sqlite3`, WAL, the
schema is versioned with `PRAGMA user_version` and migrated in order). It holds:

- **The session**: the channel last joined, and whether it was left *on purpose*
  (`POST /api/voice/leave`). A restart, a crash or a lost connection is not a leave.
- **The player**, rewritten about a second after any change and on shutdown: the
  item playing (its source: path or page URL, the yt-dlp flag, whether the title
  was given or came from the source) and how far in; the queue in order, each with
  the same; the settings in force; what "auto" quality had grown to; whether it
  was paused.
- **Plays**: one row per item, with the channel, when it started, seconds played
  and how it ended (`finished`, `skipped`, `stopped`, `failed`, `reopened`, or
  `interrupted` for one the process never recorded the end of).

On connecting (and on connecting again after a lost connection), if the last
session was not left on purpose and its channel can still be joined:

- if READY says someone else is in that channel, the server **rejoins it and
  carries on**: the queue is restored, the settings and quality floor are put back,
  the item that was playing starts two seconds before where it stopped, and is
  held paused if it was paused;
- otherwise nothing is joined. `State.resume` (`{channel, queued, title, position}`)
  is set while not in a channel, and `POST /api/session/resume` takes it up (404 if
  there is nothing). A channel READY says nothing about is treated as "cannot tell",
  never as "empty".

`GET /api/history?limit=50` returns the report, newest first:
`[{title, kind, detail, source, channel, started_at, seconds, reason}]`. `source` is what
to queue the item again from: the link, or the path in the media folder.

## Direct messages and group chats

- `GET /api/directory` also returns `direct`: DMs and group chats, most recently
  active first, each `{id, name, group, members, icon}` (members excludes you).
  Only the 60 most recent are listed. Guilds carry `icon` too. These are
  addresses on Discord's picture host (`cdn.discordapp.com`), null when there is
  no picture; the browser loads them itself.
- Join one with `POST /api/voice/join {"channel_id": "<id>"}` and no `guild_id`.
  It is a call: the stream is created with `type: "call"`. Joining does not ring
  anyone. The channel in `State` has `guild_id: null` and `guild_name` of
  "Direct message" or "Group chat".

## Changing quality while playing

`resolution` and `fps` are changed on the open stream: it announces the new
size and rate (op 12, as the reference client does) and nothing is deleted or
created. The status screen is shown at the new size while what was playing is
made again to match; it resumes from where it was. `mode`, `codec` and `profile`
still reopen the stream. "Auto" raises the announced size the same way when a
video needs more than the last, and never lowers it.

## Stream requests

A Go Live stream is only created after the deletion of the previous one is
confirmed (bounded at 3 s), and a request Discord does not answer within 8 s is
sent once more, then fails with "Discord did not start the stream" shown to the
user, instead of waiting for ever.
