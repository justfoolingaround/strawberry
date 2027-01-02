# Straw Link notes

`StrawLink` starts one player process and keeps a resumable session with it; `Discord` is
one logged-in user's gateway. `StrawLink.join` joins a channel through the gateway and
returns a `LinkVoiceSession`, whose `open_*` blocks hand Discord's voice and stream servers
to the player and yield a `RemotePlayback`. `.importlinter` keeps the two halves apart: only
`facade` and `cli` know both.

## How a playback behaves

- Commands (`play`, `pause`, `resume`, `seek`, `skip`, `refresh`, `stall`, `unstall`) update
  local state at once and return what was asked (`seek` returns the clamped target, not where
  the player landed). The REST calls follow from one ordered worker. `playerUpdate`s are
  ignored while a command is in flight; the command's reply state is taken instead.
- A new track's state is not taken from the player until its `TrackStartEvent`: until then
  the player may still describe the track before it. That a track ended comes only from its
  own `TrackEndEvent`, for the same reason (`PlayerState` has no track id).
- `position` is the last reported one, moved along by the local clock between updates
  (1 s apart); frozen while paused, seeking, stalled or finished.
- `duration` and `seekable` are what the caller's `Media` says until the player reports them.
- `controls.failure` says why an item failed or a connection was lost.
- `lost` is set by `ConnectionLostEvent` (either connection) and by a `ready` that did not
  resume (the player restarted). Nothing is rebuilt: the caller opens a new block.
- `preview` polls the player's JPEG every 0.5 s while someone listens.
- A `Picture` (a slate) is drawn to a PNG in a private temporary folder and sent as a looping
  image track. While it is on the wire it is drawn again every second and sent again only if
  it changed. Files go on `ResourceReleasedEvent` (the newest is kept), the folder on close.
- `codec="auto"` means H264: nothing negotiates a codec with the viewers.

## The player process

It runs in a process group of its own, so a terminal's Ctrl-C reaches only Straw Link, which
then leaves Discord in order. It gets our environment (`STRAW_SURVEY`, `RUST_LOG`) plus a fresh
`STRAW_PASSWORD`, without `STRAW_DISCORD_TOKEN`. A player that exits is restarted, and its
output goes into our log.

## Protocol notes

- There is no way to close only the stream connection (`"stream": null` is not specified), so
  each `open_*` block ends with a `DELETE` of the whole player, and the next one sends `voice`
  again.
- A camera has no stream key or RTC server: `stream` is sent with `mode: "camera"`, both empty,
  and the voice server's token and endpoint.
- Players are keyed by guild id; a private call uses its channel id.

## Not done

- Subtitles: `TrackRequest.subtitles` is never sent.
- A player lost to a restart or a dropped connection is not opened again.
