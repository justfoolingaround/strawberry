import {
  MS_PER_SECOND,
  pad2,
  SECONDS_PER_DAY,
  SECONDS_PER_HOUR,
  SECONDS_PER_MINUTE,
  splitClock,
} from "./time";

const BYTES_PER_UNIT = 1024;

/** `1.4 MB`, `820 KB`, `37 B`: sizes as people read them. */
export function formatBytes(bytes: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= BYTES_PER_UNIT && unit < units.length - 1) {
    value /= BYTES_PER_UNIT;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

/** `42 ms`, `1.2 s`, or a dash when there is nothing to say yet. */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "–";
  return ms >= MS_PER_SECOND ? `${(ms / MS_PER_SECOND).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

const KBPS_PER_MBPS = 1000;

/** `3 Mbps`, `850 kbps`. */
export function formatKbps(kbps: number | null | undefined): string {
  if (kbps === null || kbps === undefined) return "–";
  return kbps >= KBPS_PER_MBPS ? `${(kbps / KBPS_PER_MBPS).toFixed(1)} Mbps` : `${Math.round(kbps)} kbps`;
}

/** `1h 02m`, `4m 10s`, `37s`. */
export function formatUptime(seconds: number): string {
  const { h, m, s } = splitClock(seconds);
  if (h > 0) return `${h}h ${pad2(m)}m`;
  if (m > 0) return `${m}m ${pad2(s)}s`;
  return `${s}s`;
}

const PERCENT = 100;

/** What share of requests were answered, or a dash with none asked. */
export function answeredShare(answered: number, requested: number): string {
  return requested > 0 ? `${Math.round((answered / requested) * PERCENT)}%` : "–";
}

const MINUTES_PER_HOUR = 60;

/** `45 s`, `12 min`, `2h 10m`: a length as people say it. */
export function formatLength(seconds: number): string {
  const total = Math.round(seconds);
  if (total < SECONDS_PER_MINUTE) return `${total} s`;
  const minutes = Math.round(total / SECONDS_PER_MINUTE);
  if (minutes < MINUTES_PER_HOUR) return `${minutes} min`;
  return `${Math.floor(minutes / MINUTES_PER_HOUR)}h ${pad2(minutes % MINUTES_PER_HOUR)}m`;
}

/** A moment as "just now", "12 min ago", "yesterday", or the date. */
export function ago(thenSeconds: number, nowSeconds: number): string {
  const d = Math.max(0, nowSeconds - thenSeconds);
  if (d < SECONDS_PER_MINUTE) return "just now";
  if (d < SECONDS_PER_HOUR) return `${Math.round(d / SECONDS_PER_MINUTE)} min ago`;
  if (d < SECONDS_PER_DAY) return `${Math.round(d / SECONDS_PER_HOUR)} h ago`;
  if (d < 2 * SECONDS_PER_DAY) return "yesterday";
  return new Date(thenSeconds * MS_PER_SECOND).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

/** "go_live" -> "Go live"; "H264" stays as it is. */
export function sentence(text: string): string {
  const words = text.replace(/_/g, " ");
  if (words !== words.toLowerCase()) return words; // a name like H264 or AV1
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A count with thousands separators: `12,408`. */
export function formatCount(n: number): string {
  return n.toLocaleString();
}

/** A size given in megabytes, as `1.4 GB` or `820 MB`. */
export const formatMegabytes = (mb: number): string => formatBytes(mb * BYTES_PER_UNIT ** 2);
