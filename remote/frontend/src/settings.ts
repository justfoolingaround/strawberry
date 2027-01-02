import { sentence } from "./format";
import type { FrameRate, Mode, Resolution } from "./types";

/** The words for each choice offered in the settings. */
export const resolutionLabel = (v: Resolution): string => (v === "auto" ? "Auto (best available)" : v);

export const rateLabel = (v: string): string =>
  v === "auto" ? "Auto (the video's own)" : /^\d+$/.test(v) ? `${v} fps` : sentence(v);

export const modeLabel = (v: Mode): string => (v === "go_live" ? "Go Live" : sentence(v));

export const codecLabel = (v: string): string => (v === "auto" ? "Auto" : v);

/** The frame rate a picked label stands for, among those the server offers. */
export function parseFrameRate(picked: string, offered: readonly FrameRate[]): FrameRate | undefined {
  return offered.find((rate) => String(rate) === picked);
}
