import { api } from "../api";
import { artworkUrl } from "../artwork";
import { blurred, isBuffering, statusOf, subtitleOf } from "../describe";
import { startAdding } from "../nav";
import { act, currentPosition, state } from "../session";
import { choices, shownLabel } from "../subtitles";
import { SKIP_SECONDS } from "../time";
import type { State } from "../types";
import { IdleHome } from "./IdleHome";
import { Slider } from "./Slider";
import { Artwork, Button, Icon, IconButton, Loading, MenuButton } from "./ui";

/** Which call the big play button makes: pause while playing, otherwise play or resume. */
const playPauseCall = (status: State["status"]) =>
  status === "playing" ? api.pause : status === "paused" ? api.resume : api.play;

/** The picture, with a spinner over it while connecting or waiting on the source. */
function Hero({ s, buffering }: { s: State; buffering: boolean }) {
  const connecting = s.status === "connecting";
  return (
    <div class="now-art">
      <Artwork
        name={s.current ? "np-art" : undefined}
        class="hero"
        src={s.current ? artworkUrl.value : null}
        blur={blurred(s.current, s)}
      />
      {(connecting || buffering) && (
        <span class="now-art-busy">
          <Loading label={connecting ? (s.phase ?? "Connecting") : "Buffering"} />
        </span>
      )}
    </div>
  );
}

/** What it is and what it is doing, in words. */
function Info({ s, buffering }: { s: State; buffering: boolean }) {
  const status = statusOf(s.status, buffering);
  return (
    <div class="now-info">
      <p class={`status status-${buffering ? "buffering" : s.status} md-label-large`}>
        <Icon name={status.icon} /> {status.label}
      </p>
      {s.buffering && <p class="buffer-line md-body-medium">{s.buffering.text}</p>}
      <h2 class="now-title md-title-large">{s.current ? s.current.title : "Nothing playing"}</h2>
      <p class="now-sub md-body-medium">{subtitleOf(s)}</p>
      {s.error && (
        <p class="inline-error md-body-medium" role="alert">
          <Icon name="error" /> {s.error}
        </p>
      )}
      {!s.current && s.queue.length === 0 && (
        <Button variant="tonal" icon="add" onClick={startAdding}>
          Add something
        </Button>
      )}
    </div>
  );
}

function Transport({ s, canSeek }: { s: State; canSeek: boolean }) {
  const playing = s.status === "playing";
  const connecting = s.status === "connecting";
  const skip = (delta: number) => act(() => api.seek({ delta }));
  return (
    <fieldset class="transport" aria-label="Playback controls">
      <IconButton
        icon="stop"
        label="Stop"
        tone="tonal"
        danger
        disabled={!s.current}
        onClick={() => act(api.stop)}
      />
      <IconButton
        icon="replay_10"
        label={`Back ${SKIP_SECONDS} seconds`}
        disabled={!canSeek}
        onClick={() => skip(-SKIP_SECONDS)}
      />
      <button
        type="button"
        class="play state"
        data-playing={playing}
        disabled={connecting}
        aria-label={playing ? "Pause" : "Play"}
        onClick={() => act(playPauseCall(s.status))}
      >
        {connecting ? <Loading small /> : <Icon name={playing ? "pause" : "play_arrow"} />}
      </button>
      <IconButton
        icon="forward_10"
        label={`Forward ${SKIP_SECONDS} seconds`}
        disabled={!canSeek}
        onClick={() => skip(SKIP_SECONDS)}
      />
      <IconButton
        icon="skip_next"
        label="Skip to next"
        tone="tonal"
        disabled={!s.current && !s.queue.length}
        onClick={() => act(api.skip)}
      />
      <SubtitleMenu s={s} />
    </fieldset>
  );
}

/** A closed-caption button: lit while subtitles are on, with the choices in a menu above it. */
function SubtitleMenu({ s }: { s: State }) {
  const shown = s.subtitles;
  if (!shown || shown.tracks.length === 0) return null;
  const on = shown.selected !== null;
  return (
    <MenuButton
      label="Subtitles"
      align="end"
      placement="above"
      entries={choices(shown).map((c) => ({
        label: c.label,
        ...(c.current ? { icon: "check" as const } : {}),
        onSelect: () => void act(() => api.subtitles(c.track)),
      }))}
      render={(trigger) => (
        <IconButton
          icon="closed_caption"
          label={`Subtitles: ${shownLabel(shown)}`}
          tone={on ? "tonal" : "standard"}
          pressed={on}
          {...trigger}
        />
      )}
    />
  );
}

/** The player: artwork, what it is, where you are in it, and the controls. */
export function NowPlaying() {
  const s = state.value;
  if (!s) return null;
  if (!s.channel && !s.current) return <IdleHome />;

  const position = currentPosition();
  const buffering = s.buffering !== null || isBuffering(s, position);
  const canSeek = s.seekable && s.duration !== null && !!s.current;
  return (
    <section class="now" aria-label="Player">
      <Hero s={s} buffering={buffering} />
      <Info s={s} buffering={buffering} />
      <Slider
        position={position}
        duration={s.current ? s.duration : null}
        disabled={!canSeek}
        playing={s.status === "playing"}
        buffered={s.current ? s.buffered : null}
        loading={s.status === "connecting"}
        onSeek={(p) => void act(() => api.seek({ position: p }))}
        {...(s.current && s.duration === null && s.status === "playing"
          ? { live: { behind: s.behind_live, onRejoin: () => void act(api.live) } }
          : {})}
      />
      <Transport s={s} canSeek={canSeek} />
    </section>
  );
}
