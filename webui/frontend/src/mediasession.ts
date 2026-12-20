import { untracked } from "@preact/signals";
import { api } from "./api";
import { artworkUrl } from "./artwork";
import { act, currentPosition, state } from "./session";
import { SKIP_SECONDS } from "./time";
import type { State } from "./types";

/** What size the artwork is declared as; the browser scales it. */
const ARTWORK_SIZES = "512x512";

export interface SessionPlan {
  title: string;
  artist: string;
  playback: "playing" | "paused" | "none";
  duration: number | null;
}

/** What the phone's lock screen and a headset should show for this state, or
 * null when there is nothing to show. */
export function planOf(s: State | null): SessionPlan | null {
  if (!s?.current) return null;
  const ch = s.channel;
  const place = ch ? [ch.guild_name, ch.channel_name ?? ch.channel_id].filter(Boolean).join(" · ") : "";
  return {
    title: s.current.title,
    artist: place || "Strawberry",
    playback: s.status === "playing" ? "playing" : s.status === "paused" ? "paused" : "none",
    duration: s.seekable ? s.duration : null,
  };
}

const WAV_HEADER_BYTES = 44;
const FMT_CHUNK_BYTES = 16;
const PCM_FORMAT = 1;
const MONO = 1;
const BITS_PER_SAMPLE = 8;
const BYTES_PER_SAMPLE = BITS_PER_SAMPLE / 8;
/** 8-bit WAV samples are unsigned, so silence is the middle of the range. */
const SILENT_SAMPLE = 128;

/** One second of silence, as a WAV file. A page only gets lock-screen controls
 * while it is playing sound, and a remote plays none, so it plays this, quietly. */
export function silentWav(seconds = 1, rate = 8000): Uint8Array<ArrayBuffer> {
  const dataBytes = seconds * rate * BYTES_PER_SAMPLE;
  const out = new Uint8Array(new ArrayBuffer(WAV_HEADER_BYTES + dataBytes));
  const view = new DataView(out.buffer);
  const ascii = (at: number, text: string) => {
    for (const [i, c] of [...text].entries()) view.setUint8(at + i, c.charCodeAt(0));
  };
  ascii(0, "RIFF");
  view.setUint32(4, WAV_HEADER_BYTES - 8 + dataBytes, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, FMT_CHUNK_BYTES, true);
  view.setUint16(20, PCM_FORMAT, true);
  view.setUint16(22, MONO, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * MONO * BYTES_PER_SAMPLE, true);
  view.setUint16(32, MONO * BYTES_PER_SAMPLE, true);
  view.setUint16(34, BITS_PER_SAMPLE, true);
  ascii(36, "data");
  view.setUint32(40, dataBytes, true);
  out.fill(SILENT_SAMPLE, WAV_HEADER_BYTES);
  return out;
}

let keeper: HTMLAudioElement | null = null;

function keepAlive(playing: boolean): void {
  if (!keeper) {
    keeper = new Audio(URL.createObjectURL(new Blob([silentWav()], { type: "audio/wav" })));
    keeper.loop = true;
  }
  if (playing) void keeper.play().catch(() => undefined);
  else keeper.pause();
}

/** What the lock screen last showed, so it is redrawn only when that changes
 * and not on every state push (which would flicker the artwork). */
let shown = "";

function showDetails(plan: SessionPlan, art: string | null): void {
  const key = JSON.stringify([plan.title, plan.artist, art]);
  if (key === shown) return;
  shown = key;
  navigator.mediaSession.metadata = new MediaMetadata({
    title: plan.title,
    artist: plan.artist,
    artwork: art ? [{ src: art, sizes: ARTWORK_SIZES }] : [],
  });
}

function showPosition(duration: number): void {
  try {
    navigator.mediaSession.setPositionState({
      duration,
      position: Math.min(untracked(currentPosition), duration),
      playbackRate: 1,
    });
  } catch {
    // the browser refused a position it did not like
  }
}

/** Show what is playing on the lock screen, and let it be controlled from there. */
export function syncMediaSession(): void {
  if (!("mediaSession" in navigator)) return;
  const session = navigator.mediaSession;
  const plan = planOf(state.value);
  const art = artworkUrl.value;
  if (!plan) {
    shown = "";
    session.metadata = null;
    session.playbackState = "none";
    keepAlive(false);
    return;
  }
  showDetails(plan, art);
  session.playbackState = plan.playback;
  keepAlive(plan.playback === "playing");
  if (plan.duration) showPosition(plan.duration);
}

export function installMediaSession(): void {
  if (!("mediaSession" in navigator)) return;
  const set = (name: MediaSessionAction, handler: MediaSessionActionHandler) => {
    try {
      navigator.mediaSession.setActionHandler(name, handler);
    } catch {
      // this browser does not offer that action
    }
  };
  set("play", () => void act(api.resume));
  set("pause", () => void act(api.pause));
  set("stop", () => void act(api.stop));
  set("nexttrack", () => void act(api.skip));
  set("seekbackward", () => void act(() => api.seek({ delta: -SKIP_SECONDS })));
  set("seekforward", () => void act(() => api.seek({ delta: SKIP_SECONDS })));
  set("seekto", ({ seekTime }) => {
    if (seekTime !== undefined && seekTime !== null) void act(() => api.seek({ position: seekTime }));
  });
}
