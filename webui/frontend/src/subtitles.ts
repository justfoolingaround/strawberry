/** Choosing subtitles: what the menu offers, and which track a key press moves to. */

import type { State } from "./types";

export type Subtitles = NonNullable<State["subtitles"]>;

/** The track a request names that turns subtitles off. */
export const OFF = "off";
/** The track a request names that picks by language again. */
export const AUTO = "auto";

/** One choice in the menu. */
export interface Choice {
  /** what to ask the server for */
  track: string;
  label: string;
  /** what is on screen now */
  current: boolean;
}

/** The choices, in the order the menu shows them: off, then each track, then automatic. */
export function choices(s: Subtitles): Choice[] {
  const out: Choice[] = [{ track: OFF, label: "Off", current: s.selected === null }];
  for (const t of s.tracks) out.push({ track: t.id, label: t.label, current: s.selected === t.id });
  if (s.tracks.length > 0) out.push({ track: AUTO, label: "Automatic (by language)", current: false });
  return out;
}

/** The track one press of the key moves to: off, then each track in turn, then off. */
export function nextTrack(s: Subtitles): string {
  if (s.selected === null) return s.tracks[0]?.id ?? OFF;
  const at = s.tracks.findIndex((t) => t.id === s.selected);
  return s.tracks[at + 1]?.id ?? OFF;
}

/** What the key does, in words, for the palette: "Subtitles: Russian" or "Subtitles: off". */
export function nextLabel(s: Subtitles): string {
  const to = nextTrack(s);
  return `Subtitles: ${to === OFF ? "off" : (s.tracks.find((t) => t.id === to)?.label ?? to)}`;
}

/** What is on screen, for the button: the track's label, or "Off", or "Loading". */
export function shownLabel(s: Subtitles): string {
  if (s.loading) return "Loading";
  return s.tracks.find((t) => t.id === s.selected)?.label ?? "Off";
}
