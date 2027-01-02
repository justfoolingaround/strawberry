# Cord notes

`Cord` starts one player process and keeps a resumable session with it; `Discord` is
one logged-in user's gateway. `Cord.join` joins a channel through the gateway and
returns a `VoiceSession`, whose `open_*` blocks hand Discord's voice and stream servers
to the player and yield a `Playback`. `.importlinter` keeps the two halves apart: only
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

It runs in a process group of its own, so a terminal's Ctrl-C reaches only Cord, which
then leaves Discord in order. It gets our environment (`STRAW_SURVEY`, `RUST_LOG`) plus a fresh
`STRAW_TOKEN`, without `STRAW_DISCORD_TOKEN`. A player that exits is restarted, and its
output goes into our log.

## Protocol notes

- There is no way to close only the stream connection (`"stream": null` is not specified), so
  each `open_*` block ends with a `DELETE` of the whole player, and the next one sends `voice`
  again.
- A camera has no stream key or RTC server: `stream` is sent with `mode: "camera"`, both empty,
  and the voice server's token and endpoint.
- A session's id is made up here, and its events are subscribed to before it is created.
- Sessions the player still has of ours when we connect, and that nobody here knows, were left
  by an earlier run: they are ended.
- Close code 4000 means another program uses the player with our token. We do not take the
  connection back (they would take turns for ever); what plays is `lost`.

## When the player goes away

- A lost connection alone changes nothing: the player plays on for a minute, and we connect again.
- If it comes back without our session, `Playback` makes it again under a new id, with all that is
  wanted now: item, position (as far as it had got when the connection broke), pause, subtitles,
  size and preview. A live item starts at its edge, a finished one is not played again.
- The player first tries the old Discord details. If they are dead it says so, and we leave and
  join again, and ask for the stream again; once. A connection lost after that is `lost`.
- After two minutes without the player, what it played is `lost`.
