# Straw Link notes

## How the engine switch works

`wire.engine` (`python` | `strawlink`, default `python`) and `wire.straw_player`
(binary path; unset falls back to `$STRAW_PLAYER`, then `PATH`) live in
`strawberry.app.settings.schema.Wire`. `strawberry.app.engine.Engine` is built by the
`Controller` from its `Wire`; `Controller.join` calls `Engine.join`, which returns the
core `VoiceSession` for `python`, or starts one `StrawLink` (player process + client,
kept per Discord user) and returns a `LinkVoiceSession` for `strawlink`. The app is typed
against `AnyVoice` / `AnyPlayback` / `AnyPreview` unions, so basedpyright checks every
member the app uses on both engines. `strawberry_link` is imported lazily.

## App `Playback` members that only approximate the Python engine

- Commands (`pause`, `resume`, `seek`, `skip`, `refresh`, `stall`, `unstall`,
  `play_source`) are synchronous in the app. They update local state at once and return
  what was asked (`seek` returns the clamped target, not where the player landed); the
  REST call follows from one ordered worker. `playerUpdate`s are ignored while a command
  is in flight, and the command's reply state is taken instead.
- `position` is the last reported position moved along by the local clock between
  updates (1 s apart), frozen while paused, seeking, stalled or finished.
- `duration` / `seekable` come from the local lookup (the app still opens and probes the
  source in process) until the player reports a duration or starts the track.
- `stats()` carries only `slips` and `dropped_video` (the player's `framesDropped`) from
  the last `stats` message; `dropped_audio` and `runs` are 0 and `connection` is None, so
  the stats pane shows no media heartbeat / NACK / RTX detail and the health watch sees no
  heartbeat.
- `controls` has only `paused` (local) and `failure` (from `TrackExceptionEvent`, a
  `loadFailed` end, a refused track PATCH, or a lost connection).
- `timeline` has only `watch_started`.
- `preview` polls `GET .../preview` every 0.5 s while someone listens (it sets
  `preview: true` on the first listener, `false` after the last); `supported` is always
  True (the player makes the JPEG).
- `codec` is the player's reported codec, else the requested one (`auto` means H264).
- `lost`: set by `ConnectionLostEvent` (either connection) or by a `ready` that did not
  resume (the player restarted). Audio playbacks have no `lost` (as in Python); there the
  same cases finish the item with a failure so the queue moves on.
- Slates: the slate's picture is rendered (at time 0, so animation is not sent) to a PNG in
  a private temp folder and sent as a looping image track. While a slate (or stall slate)
  is on the wire it is redrawn every second and sent again only when the picture changed.
  Files are deleted on `ResourceReleasedEvent` (the newest is kept) and the folder on close.
- `retune` PATCHes `plan`; the app then plays a new slate as in Python.

## Not done

- Headers: `TrackRequest.headers`/`audioHeaders` are always empty. The core `Opened`
  keeps no headers (`Located.headers` is consumed by the extension's stream proxy, which
  hands the source a local proxy URL the player can reach on the same machine).
- Subtitles: burned-in subtitles are a local `Source.overlay`; nothing is sent as
  `TrackRequest.subtitles` yet. Subtitle changes only trigger `POST .../refresh`.
- The app still opens (probes) each item in process before handing its URL over; the
  prefetch no longer warms (decodes) the next item under Straw Link, but it still opens it.
- `open_go_live(profile=..., dump_rtp=...)` and `open_audio(rtx=...)` are accepted and
  ignored (the player's own settings). `pause_event` is honoured only at open.
- The `play`/`camera`/`go_live` run-for-a-duration helpers of `VoiceSession` have no
  `LinkVoiceSession` equivalent (the app does not use them).
- A lost Discord gateway does not by itself DELETE the player; the stage's close does.
- No player is re-created after a player restart: the playback reports the loss and the
  app reopens the stream (video) or fails the item (audio).

## Protocol gaps and ambiguities (for PROTOCOL.md)

- There is no way to close only the stream connection (`"stream": null` is not
  specified), so each `open_*` block ends with `DELETE` of the whole player, and the next
  block sends `voice` again. This mirrors the Python engine, which opens a media
  connection per block.
- A camera has no stream key or RTC server: `stream` is sent with `mode: "camera"`,
  `streamKey`/`rtcServerId` empty, and the voice server's token and endpoint.
- Players are keyed by guild id; a private call (no guild) uses the channel id.
- `PlayerState` carries no track id, so a state cannot be tied to a track; the client
  relies on command replies and `TrackEndEvent` ids instead.

## Suspected Python defects

None found in the code this package adapts.
