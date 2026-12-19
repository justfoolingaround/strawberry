import { formatTime } from "./time";
import type { Item, Resume, State } from "./types";
import type { WsStatus } from "./store";

/** What to show under a title: where it comes from, never a raw URL. A link is
 * its site ("youtube.com"); a file is the folder it is in. */
export function sourceLabel(item: Item): string {
  if (item.kind === "url") {
    try {
      return new URL(item.detail).hostname.replace(/^www\./, "") || "Link";
    } catch {
      return "Link";
    }
  }
  const folders = item.detail.split("/").filter(Boolean);
  folders.pop(); // the file's own name is the title
  return folders.length ? folders.join(" / ") : "Media library";
}

export type UrlCheck = "empty" | "valid" | "invalid";

/** Whether `raw` is a web link the server can be given. */
export function checkUrl(raw: string): UrlCheck {
  const text = raw.trim();
  if (!text) return "empty";
  try {
    const url = new URL(text);
    const web = url.protocol === "http:" || url.protocol === "https:";
    return web && url.hostname.length > 0 ? "valid" : "invalid";
  } catch {
    return "invalid";
  }
}

function params(raw: string): URLSearchParams | null {
  try {
    return new URL(raw.trim()).searchParams;
  } catch {
    return null;
  }
}

/** A video link that also names a playlist: the one case where adding the
 * whole playlist is a choice (a link that is only a playlist is added whole). */
export function isVideoInPlaylist(raw: string): boolean {
  const p = params(raw);
  return p !== null && p.has("list") && p.has("v");
}

export function isPlaylistOnly(raw: string): boolean {
  const p = params(raw);
  return p !== null && p.has("list") && !p.has("v");
}

/** "go_live" -> "Go live"; "H264" stays as it is. */
export function sentence(text: string): string {
  const words = text.replace(/_/g, " ");
  if (words !== words.toLowerCase()) return words; // a name like H264 or AV1
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export interface Connection {
  kind: "connected" | "connecting" | "disconnected";
  label: string;
}

/** The link to the server and to Discord as one word, so it is never only a colour. */
export function connection(ws: WsStatus, ready: boolean | undefined): Connection {
  if (ws === "closed") return { kind: "disconnected", label: "Disconnected" };
  if (ws === "connecting" || !ready) return { kind: "connecting", label: "Connecting" };
  return { kind: "connected", label: "Connected" };
}

/** What picking up the last session means, in a sentence for a banner. */
export function resumeText(r: Resume): string {
  const what = r.title ? `“${r.title}”${r.position >= 1 ? ` from ${formatTime(r.position)}` : ""}` : "the queue";
  const more = r.title && r.queued > 1 ? ` and ${r.queued - 1} more` : "";
  return `Pick up in ${r.channel}: ${what}${more}.`;
}

/** Playing, but what is ready to send has run out just ahead of the position. */
export function isBuffering(s: State, position: number): boolean {
  if (s.status !== "playing" || s.buffered === null || s.duration === null) return false;
  const nearEnd = s.buffered >= s.duration - 1;
  return !nearEnd && s.buffered - position < 0.35;
}

/** `1.4 MB`, `820 KB`, `37 B`: sizes as people read them. */
export function formatBytes(bytes: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

/** `42 ms`, `1.2 s`, or a dash when there is nothing to say yet. */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "–";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

/** `3 Mbps`, `850 kbps`. */
export function formatKbps(kbps: number | null | undefined): string {
  if (kbps === null || kbps === undefined) return "–";
  return kbps >= 1000 ? `${(kbps / 1000).toFixed(1)} Mbps` : `${Math.round(kbps)} kbps`;
}

/** `1h 02m`, `4m 10s`, `37s`. */
export function formatUptime(seconds: number): string {
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

/** What share of requests were answered, or a dash with none asked. */
export function answeredShare(answered: number, requested: number): string {
  return requested > 0 ? `${Math.round((answered / requested) * 100)}%` : "–";
}
