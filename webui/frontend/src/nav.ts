import { signal } from "@preact/signals";
import { info } from "./session";
import { onOff, preference } from "./storage";

/** One main tab does everything day to day; the others are settings. */
export type Tab = "remote" | "library" | "stats" | "settings";

export const tab = signal<Tab>("remote");
/** The queue sheet on a phone: open or peeking. */
export const queueOpen = signal(false);
/** Bumped to put the cursor in the "paste a link" field, wherever it is. */
export const focusAdd = signal(0);
/** Whether the channel sheet is open. */
export const channelOpen = signal(false);

/** Open the queue and put the cursor in the "paste a link" field. */
export function startAdding(): void {
  queueOpen.value = true;
  focusAdd.value += 1;
}

/** Switch screens. Where the browser can, the artwork travels between the
 * mini player and the full player instead of one cutting to the other. */
export function go(next: Tab): void {
  if (tab.value === next) return;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  if (!document.startViewTransition || reduced) {
    tab.value = next;
    return;
  }
  document.startViewTransition(async () => {
    tab.value = next;
    await new Promise((resolve) => setTimeout(resolve, 0)); // let the new screen render
  });
}

const developerPref = preference("strawberry.developer", onOff(false));
/** Whether the developer tools (the Statistics screen) are shown. Per browser,
 * off until asked for. */
export const developerTools = developerPref.value;

export function setDeveloperTools(on: boolean): void {
  developerPref.set(on);
  if (!on && tab.value === "stats") tab.value = "settings";
}

/** Whether to offer the statistics: the server allows them and this browser asked. */
export function statsVisible(): boolean {
  return developerTools.value && info.value?.developer_tools === true;
}
