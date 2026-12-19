import { signal } from "@preact/signals";
import { api } from "./api";

/** How often the picture is asked for again once there is one (not live). */
export const ARTWORK_REFRESH_MS = 5000;
/** Until the first one: the stream is still starting, and asking is cheap. */
export const ARTWORK_RETRY_MS = 1500;

/** An object URL for the picture of what is playing, or null for the placeholder. */
export const artworkUrl = signal<string | null>(null);

let timer: ReturnType<typeof setTimeout> | undefined;
let run = 0;

function show(url: string | null): void {
  const old = artworkUrl.value;
  artworkUrl.value = url;
  if (old) URL.revokeObjectURL(old);
}

/**
 * Keep `artworkUrl` current for as long as something is playing. Starting it
 * again (a new item) clears the picture at once, so the last one's cover does
 * not sit under the next one's title. Returns the function that stops it.
 */
export function watchArtwork(): () => void {
  stop();
  const mine = ++run;
  const tick = async (): Promise<void> => {
    const hidden = typeof document !== "undefined" && document.hidden;
    const blob = hidden ? null : await api.artwork();
    if (mine !== run) return; // replaced or stopped while it was on the way
    if (blob) show(URL.createObjectURL(blob));
    timer = setTimeout(
      () => void tick(),
      blob || artworkUrl.value ? ARTWORK_REFRESH_MS : ARTWORK_RETRY_MS,
    );
  };
  void tick();
  return () => {
    if (mine === run) stop();
  };
}

function stop(): void {
  run++;
  if (timer !== undefined) clearTimeout(timer);
  timer = undefined;
  show(null);
}
