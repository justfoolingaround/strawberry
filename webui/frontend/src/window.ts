import { signal } from "@preact/signals";

/** Material 3 window size classes. The CSS container queries use the same
 * widths (tests/system.test.ts checks they agree). */
export const WINDOW_MIN = { medium: 600, expanded: 840, large: 1200 } as const;
export type WindowClass = "compact" | "medium" | "expanded" | "large";

export function classify(width: number): WindowClass {
  if (width >= WINDOW_MIN.large) return "large";
  if (width >= WINDOW_MIN.expanded) return "expanded";
  if (width >= WINDOW_MIN.medium) return "medium";
  return "compact";
}

/** What a page without a window (a test) is taken to be. */
const PHONE_WIDTH_PX = 390;

/** The class of the app's own width (not the screen's): set by `App`. */
export const windowClass = signal<WindowClass>(
  classify(typeof window === "undefined" ? PHONE_WIDTH_PX : window.innerWidth),
);
