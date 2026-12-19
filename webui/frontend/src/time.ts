/** Format seconds as m:ss, or h:mm:ss from one hour up. */
export function formatTime(seconds: number): string {
  const total = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${ss}`;
  return `${String(m).padStart(2, "0")}:${ss}`;
}

export function clamp(v: number, lo: number, hi: number): number {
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
  let p = playing ? position + Math.max(0, nowMs - receivedAtMs) / 1000 : position;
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
