import { formatLength } from "./format";
import { formatTime, MS_PER_SECOND } from "./time";
import type { Health, Item, Played, Resume, State, WsStatus } from "./types";

/** Whether a picture from this item is hidden behind a blur: it is from an adult
 * source, and the setting asks for blurring. */
export function blurred(item: Pick<Item, "adult"> | null | undefined, s: State | null): boolean {
  return Boolean(item?.adult) && s?.settings.adult === "blur";
}

function hostOf(link: string): string | null {
  try {
    return new URL(link).hostname.replace(/^www\./, "") || null;
  } catch {
    return null;
  }
}

/** What to show under a title: where it comes from, never a raw URL. A link is
 * "Channel · Site" ("Pyrocynical · YouTube"), the site alone when the channel is
 * not known, or its host for a site nothing names; a file is the folder it is in. */
export function sourceLabel(item: Item): string {
  if (item.kind === "url")
    return [item.channel, item.site ?? hostOf(item.detail)].filter(Boolean).join(" · ") || "Link";
  const folders = item.detail.split("/").filter(Boolean);
  folders.pop(); // the file's own name is the title
  return folders.length ? folders.join(" / ") : "Media library";
}

export function queueBadge(item: Pick<Item, "auto">) {
  return item.auto ? "Autoplay" : null;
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
  const what = r.title
    ? `“${r.title}”${r.position >= 1 ? ` from ${formatTime(r.position)}` : ""}`
    : "the queue";
  const more = r.title && r.queued > 1 ? ` and ${r.queued - 1} more` : "";
  return `Pick up in ${r.channel}: ${what}${more}.`;
}

/** Playing, but what is ready to send has run out just ahead of the position. */
export function isBuffering(s: State, position: number): boolean {
  if (s.status !== "playing" || s.buffered === null || s.duration === null) return false;
  const nearEnd = s.buffered >= s.duration - 1;
  return !nearEnd && s.buffered - position < 0.35;
}

export interface Runtime {
  /** seconds of what is known, the item playing included */
  seconds: number;
  /** queued items whose length is not known (links that have not been looked up) */
  unknown: number;
  /** when the last of it would end, if every length is known */
  endsAt: Date | null;
}

/** How long what is left will take: what is playing, then the queue. */
export function runtimeOf(s: Pick<State, "queue" | "current" | "duration" | "position">, now: Date): Runtime {
  const rest = s.current && s.duration !== null ? Math.max(0, s.duration - s.position) : 0;
  let seconds = rest;
  let unknown = s.current && s.duration === null ? 1 : 0;
  for (const item of s.queue) {
    if (item.duration === null) unknown += 1;
    else seconds += item.duration;
  }
  const anything = s.queue.length > 0 || !!s.current;
  return {
    seconds,
    unknown,
    endsAt: anything && unknown === 0 ? new Date(now.getTime() + seconds * MS_PER_SECOND) : null,
  };
}

/** "about 2h 10m, ends around 11:40 PM", or what is known and how much is not. */
export function runtimeText(r: Runtime, locale?: string): string {
  if (r.seconds === 0 && r.unknown === 0) return "";
  const known = r.seconds > 0 ? formatLength(r.seconds) : "";
  if (r.unknown > 0) {
    const links = `${r.unknown} not measured yet`;
    return known ? `${known} + ${links}` : links;
  }
  const at = r.endsAt?.toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" }) ?? "";
  return `about ${known}, ends around ${at}`;
}

/** The newest line for each thing played, in order, so a favourite is listed once. */
export function distinctPlays(plays: readonly Played[]): Played[] {
  const seen = new Set<string>();
  const out: Played[] = [];
  for (const p of plays) {
    const key = `${p.kind}:${p.source || p.title}`;
    if (!p.source || seen.has(key)) continue;
    seen.add(key);
    out.push(p);
  }
  return out;
}

export const HEALTH_LABEL: Record<Health, string> = {
  smooth: "Smooth",
  catching_up: "Catching up",
  poor: "Unstable",
};

export interface PlayerStatus {
  icon: "sync" | "graphic_eq" | "pause" | "error" | "stop";
  label: string;
}

/** What the player is doing, in words and with an icon: never only a colour. */
export function statusOf(status: State["status"], buffering: boolean): PlayerStatus {
  if (buffering) return { icon: "sync", label: "Buffering" };
  switch (status) {
    case "playing":
      return { icon: "graphic_eq", label: "Playing" };
    case "paused":
      return { icon: "pause", label: "Paused" };
    case "connecting":
      return { icon: "sync", label: "Connecting" };
    case "error":
      return { icon: "error", label: "Error" };
    default:
      return { icon: "stop", label: "Idle" };
  }
}

/** The line under the title: what is happening, where it is from, or what to do next. */
export function subtitleOf(s: Pick<State, "status" | "phase" | "current" | "queue">): string {
  if (s.status === "connecting" && s.phase) return s.phase;
  if (s.current) return sourceLabel(s.current);
  return s.queue.length ? "Press play to start the queue" : "Paste a link, or pick from the Library";
}

/** What a screen reader should hear now, given the track and status last announced. */
export function announcementFor(
  s: State,
  last: { track: string | null; status: string | null },
): string | null {
  const track = s.current?.id ?? null;
  if (track !== last.track) return s.current ? `Now playing ${s.current.title}` : null;
  if (s.status === last.status) return null;
  if (s.status === "connecting") return s.phase ?? "Connecting";
  if (s.status === "error" && s.error) return `Error: ${s.error}`;
  return `Player ${s.status}`;
}
