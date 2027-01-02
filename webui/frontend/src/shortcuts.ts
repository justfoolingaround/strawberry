/** The keyboard shortcuts, and which key press is which. Pure: the page's
 * listener asks `shortcutFor` and acts on the answer. */

export type Shortcut =
  | "go-palette"
  | "command-palette"
  | "search"
  | "help"
  | "play-pause"
  | "skip"
  | "back"
  | "forward"
  | "subtitles";

/** What is needed to know of a key press. */
export interface KeyPress {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  /** the focus is somewhere a key means something else (a field, a button, a slider) */
  focusBusy: boolean;
  /** a dialog or the palette is open */
  modalOpen: boolean;
}

/** Seconds the arrow keys move the position. */
export const SEEK_SECONDS = 10;

export interface ShortcutInfo {
  id: Shortcut;
  /** what it does, for the help */
  does: string;
  /** the keys, as written on a PC keyboard; the first is the one to show */
  keys: readonly string[];
}

export const SHORTCUTS: readonly ShortcutInfo[] = [
  { id: "go-palette", does: "Go to a screen, a channel or something played before", keys: ["Ctrl", "P"] },
  { id: "command-palette", does: "Run any command", keys: ["Ctrl", "Shift", "P"] },
  { id: "search", does: "Search for something to play", keys: ["/"] },
  { id: "play-pause", does: "Play or pause", keys: ["Space"] },
  { id: "skip", does: "Skip to the next item", keys: ["N"] },
  { id: "subtitles", does: "Switch the subtitles", keys: ["C"] },
  { id: "back", does: `Back ${SEEK_SECONDS} seconds`, keys: ["←"] },
  { id: "forward", does: `Forward ${SEEK_SECONDS} seconds`, keys: ["→"] },
  { id: "help", does: "Show these shortcuts", keys: ["?"] },
];

/** The keys of a shortcut, as this keyboard calls them: a Mac's Command for Ctrl. */
export function keysOf(id: Shortcut, mac: boolean): string[] {
  const keys = SHORTCUTS.find((s) => s.id === id)?.keys ?? [];
  return keys.map((k) => (mac && k === "Ctrl" ? "⌘" : mac && k === "Shift" ? "⇧" : k));
}

/** Whether to take it as a Mac: only for what the keys are called. */
export const isMac = (): boolean =>
  typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/** Keys that are a shortcut with or without Shift. */
const KEYS: Readonly<Record<string, Shortcut>> = {
  "/": "search",
  "?": "help",
  " ": "play-pause",
  ArrowLeft: "back",
  ArrowRight: "forward",
};
/** Letters that are a shortcut, only without Shift. */
const LETTERS: Readonly<Record<string, Shortcut>> = { n: "skip", c: "subtitles" };

/** Which shortcut a key press is, or null if it is none (or must be left alone). */
export function shortcutFor(e: KeyPress): Shortcut | null {
  const command = e.ctrlKey || e.metaKey;
  const key = e.key.toLowerCase();
  if (command && !e.altKey && key === "p") return e.shiftKey ? "command-palette" : "go-palette";
  if (e.key === "F1" && !command && !e.altKey) return "command-palette";
  if (command || e.altKey || e.focusBusy || e.modalOpen) return null;
  return KEYS[e.key] ?? (e.shiftKey ? null : (LETTERS[key] ?? null));
}

/** Leave caret movement, composition and modified editing keys to the field. */
export function listKey(
  e: Pick<KeyboardEvent, "key" | "isComposing" | "altKey" | "ctrlKey" | "metaKey" | "shiftKey" | "repeat">,
) {
  if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return false;
  if (e.key === "Enter") return !e.repeat;
  return !e.shiftKey && (e.key === "ArrowUp" || e.key === "ArrowDown" || e.key === "Tab");
}

const BUSY_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A", "SUMMARY"]);
const BUSY_ROLES = new Set(["slider", "textbox", "combobox", "menuitem", "option", "switch", "radio", "tab"]);

/** Whether a key pressed with the focus on `target` belongs to it. */
export function focusIsBusy(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (BUSY_TAGS.has(target.tagName) || target.isContentEditable) return true;
  const role = target.getAttribute("role");
  return role !== null && BUSY_ROLES.has(role);
}
