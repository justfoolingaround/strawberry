import { api } from "../api";
import { artworkUrl } from "../artwork";
import { blurred, sourceLabel } from "../describe";
import { go } from "../nav";
import { act, state } from "../session";
import { Artwork, IconButton } from "./ui";

/** What is playing, kept in view away from the Remote screen. Its artwork
 * travels to the full player when you go back. */
export function MiniPlayer() {
  const s = state.value;
  const cur = s?.current;
  if (!s || !cur) return null;
  const playing = s.status === "playing";
  return (
    <aside class="mini" aria-label="Now playing">
      <button
        type="button"
        class="mini-open state"
        onClick={() => go("remote")}
        aria-label={`Open the player: ${cur.title}`}
      >
        <Artwork name="np-art" class="thumb" src={artworkUrl.value} blur={blurred(cur, state.value)} />
        <span class="li-text">
          <span class="mini-title md-title-small">{cur.title}</span>
          <span class="li-supporting md-body-small">{sourceLabel(cur)}</span>
        </span>
      </button>
      <IconButton
        icon={playing ? "pause" : "play_arrow"}
        label={playing ? "Pause" : "Play"}
        tone="filled"
        disabled={s.status === "connecting"}
        onClick={() => act(playing ? api.pause : s.status === "paused" ? api.resume : api.play)}
      />
      <IconButton icon="skip_next" label="Skip to next" tone="tonal" onClick={() => act(api.skip)} />
    </aside>
  );
}
