export const MS_PER_SECOND = 1000;
export const SECONDS_PER_MINUTE = 60;
export const SECONDS_PER_HOUR = 3600;
export const SECONDS_PER_DAY = 86400;

/** The clock now, in seconds since 1970 (what the server stamps its history with). */
export const nowSeconds = (): number => Date.now() / MS_PER_SECOND;

/** Whole seconds split into hours, minutes and seconds; anything unusable is zero. */
export function splitClock(seconds: number): { h: number; m: number; s: number } {
  const total = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  return {
    h: Math.floor(total / SECONDS_PER_HOUR),
    m: Math.floor((total % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE),
    s: total % SECONDS_PER_MINUTE,
  };
}

/** A number as two digits: `07`. */
export const pad2 = (n: number): string => String(n).padStart(2, "0");

/** Format seconds as mm:ss, or h:mm:ss from one hour up. */
export function formatTime(seconds: number): string {
  const { h, m, s } = splitClock(seconds);
  return h > 0 ? `${h}:${pad2(m)}:${pad2(s)}` : `${pad2(m)}:${pad2(s)}`;
}

/** Seconds behind live under which a stream reads as simply "Live". */
const AT_LIVE_SECONDS = 1.5;

/** A live item's place: `Live`, or how far behind its broadcaster it is. */
export function behindLabel(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < AT_LIVE_SECONDS) return "Live";
  return `Live · ${seconds.toFixed(1)} s behind`;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

/**
 * Current position from a pushed state. `nowMs`/`receivedAtMs` are both from
 * performance.now(); the server's position_at is deliberately not used.
 */
export function interpolatePosition(
  position: number,
  playing: boolean,
  receivedAtMs: number,
  nowMs: number,
  duration: number | null,
): number {
  let p = playing ? position + Math.max(0, nowMs - receivedAtMs) / MS_PER_SECOND : position;
  p = Math.max(0, p);
  if (duration !== null && duration >= 0) p = Math.min(p, duration);
  return p;
}

/** Map a pointer x coordinate on a track to a time in [0, duration]. */
export function pointerToTime(clientX: number, left: number, width: number, duration: number): number {
  if (width <= 0 || duration <= 0) return 0;
  return clamp((clientX - left) / width, 0, 1) * duration;
}

/** Target index for moving the item at `index` by `dir` within a list; null if it would not move. */
export function moveTarget(index: number, dir: -1 | 1, length: number): number | null {
  const to = index + dir;
  return to < 0 || to >= length ? null : to;
}

/** Index after dragging from `from` over the row at `over`, clamped; null if unchanged. */
export function reorderIndex(from: number, over: number, length: number): number | null {
  if (length <= 0) return null;
  const to = clamp(over, 0, length - 1);
  return to === from ? null : to;
}

/** How far the skip buttons, the lock screen and a headset move the position. */
export const SKIP_SECONDS = 10;

const KEY_SECONDS: Record<string, number> = {
  ArrowLeft: -5,
  ArrowDown: -5,
  ArrowRight: 5,
  ArrowUp: 5,
  PageDown: -30,
  PageUp: 30,
};

/** Where a key on the seek bar moves to, or null for a key it does not use. */
export function seekTarget(key: string, position: number, duration: number): number | null {
  if (key === "Home") return 0;
  if (key === "End") return duration;
  const step = KEY_SECONDS[key];
  return step === undefined ? null : clamp(position + step, 0, duration);
}

export interface Fractions {
  /** how far along, 0 to 1 */
  played: number;
  /** how much is ready to send, 0 to 1 */
  ready: number;
}

/** The slider's two bars as fractions of the whole; nothing when the length is unknown. */
export function fractionsOf(shown: number, duration: number, buffered: number | null): Fractions {
  if (duration <= 0) return { played: 0, ready: 0 };
  return {
    played: clamp(shown / duration, 0, 1),
    ready: buffered === null ? 0 : clamp(buffered / duration, 0, 1),
  };
}
