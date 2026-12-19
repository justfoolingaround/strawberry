import { api } from "../api";
import { artworkUrl } from "../artwork";
import { isBuffering, sourceLabel } from "../format";
import { act, addOpen, channelOpen, currentPosition, state } from "../store";
import { IconButton, Button, EmptyState, Icon, Loading, Artwork } from "./ui";
import { Slider } from "./Slider";

/** What the player is doing, in words and with an icon: never only a colour. */
function statusOf(s: NonNullable<typeof state.value>, buffering: boolean) {
  if (buffering) return { icon: "sync", label: "Buffering" } as const;
  switch (s.status) {
    case "playing": return { icon: "graphic_eq", label: "Playing" } as const;
    case "paused": return { icon: "pause", label: "Paused" } as const;
    case "connecting": return { icon: "sync", label: "Connecting" } as const;
    case "error": return { icon: "error", label: "Error" } as const;
    default: return { icon: "stop", label: "Idle" } as const;
  }
}

/** The player: artwork, what it is, where you are in it, and the controls. */
export function NowPlaying() {
  const s = state.value;
  if (!s) return null;
  const pos = currentPosition();
  const cur = s.current;
  const playing = s.status === "playing";
  const connecting = s.status === "connecting";
  const buffering = s.buffering !== null || isBuffering(s, pos);
  const canSeek = s.seekable && s.duration !== null && !!cur;
  const status = statusOf(s, buffering);
  const toggle = () => act(playing ? api.pause : s.status === "paused" ? api.resume : api.play);

  if (!s.channel && !cur) {
    return (
      <section class="now" aria-label="Player">
        <EmptyState icon="group" title="Not in a channel"
          action={<Button variant="filled" icon="call_end" onClick={() => (channelOpen.value = true)}>Join a channel</Button>}>
          Join a voice channel, a direct message or a group call to start streaming.
        </EmptyState>
      </section>
    );
  }

  return (
    <section class="now" aria-label="Player">
      <div class="now-art">
        <Artwork name={cur ? "np-art" : undefined} class="hero" src={cur ? artworkUrl.value : null} />
        {(connecting || buffering) && (
          <span class="now-art-busy"><Loading label={connecting ? (s.phase ?? "Connecting") : "Buffering"} /></span>
        )}
      </div>

      <div class="now-info">
        <p class={`status status-${buffering ? "buffering" : s.status} md-label-large`}>
          <Icon name={status.icon} /> {status.label}
        </p>
        {s.buffering && <p class="buffer-line md-body-medium">{s.buffering.text}</p>}
        <h2 class="now-title md-title-large">{cur ? cur.title : "Nothing playing"}</h2>
        <p class="now-sub md-body-medium">
          {connecting && s.phase
            ? s.phase
            : cur
              ? sourceLabel(cur)
              : s.queue.length ? "Press play to start the queue" : "Add a link or a file to begin"}
        </p>
        {s.error && (
          <p class="inline-error md-body-medium" role="alert"><Icon name="error" /> {s.error}</p>
        )}
        {!cur && s.queue.length === 0 && (
          <Button variant="filled" icon="add" onClick={() => (addOpen.value = true)}>Add to queue</Button>
        )}
      </div>

      <Slider position={pos} duration={cur ? s.duration : null} disabled={!canSeek} playing={playing}
        buffered={cur ? s.buffered : null} loading={connecting}
        onSeek={(p) => void act(() => api.seek({ position: p }))} />

      <div class="transport" role="group" aria-label="Playback controls">
        <IconButton icon="stop" label="Stop" tone="tonal" danger disabled={!cur} onClick={() => act(api.stop)} />
        <IconButton icon="replay_10" label="Back 10 seconds" disabled={!canSeek} onClick={() => act(() => api.seek({ delta: -10 }))} />
        <button type="button" class="play state" data-playing={playing} disabled={connecting}
          aria-label={playing ? "Pause" : "Play"} onClick={toggle}>
          {connecting ? <Loading small /> : <Icon name={playing ? "pause" : "play_arrow"} />}
        </button>
        <IconButton icon="forward_10" label="Forward 10 seconds" disabled={!canSeek} onClick={() => act(() => api.seek({ delta: 10 }))} />
        <IconButton icon="skip_next" label="Skip to next" tone="tonal" disabled={!cur && !s.queue.length} onClick={() => act(api.skip)} />
      </div>
    </section>
  );
}
