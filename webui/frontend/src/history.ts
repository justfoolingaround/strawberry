/** The last N readings of something, oldest first, for a sparkline. */
export const HISTORY = 60;

export function pushed(history: readonly number[], value: number | null, limit = HISTORY): number[] {
  if (value === null || !Number.isFinite(value)) return history.slice(-limit);
  return [...history, value].slice(-limit);
}

/** An SVG `points` string that fits the readings into `width` x `height`. */
export function sparkPoints(values: readonly number[], width: number, height: number): string {
  if (values.length < 2) return "";
  const low = Math.min(...values);
  const high = Math.max(...values);
  const span = high - low || 1;
  const step = width / (values.length - 1);
  return values
    .map((v, i) => `${(i * step).toFixed(1)},${(height - ((v - low) / span) * height).toFixed(1)}`)
    .join(" ");
}
