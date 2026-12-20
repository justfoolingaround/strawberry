import { signal } from "@preact/signals";

/** Which palette is open: Ctrl+P ("go") or Ctrl+Shift+P ("command"). */
export type PaletteMode = "go" | "command";

export const palette = signal<PaletteMode | null>(null);
/** Whether the keyboard shortcut list is open. */
export const helpOpen = signal(false);

/** What the palette field starts with in each mode. A leading `>` is what makes
 * it the command palette, as in an editor: delete it to go back. */
export const COMMAND_PREFIX = ">";

export function openPalette(mode: PaletteMode): void {
  palette.value = mode;
}

export function closePalette(): void {
  palette.value = null;
}

/** The palette's mode and search words for what is typed in its field. */
export function readInput(text: string): { mode: PaletteMode; query: string } {
  const command = text.startsWith(COMMAND_PREFIX);
  return {
    mode: command ? "command" : "go",
    query: (command ? text.slice(COMMAND_PREFIX.length) : text).trim(),
  };
}

/** The text a palette opens with. */
export const initialText = (mode: PaletteMode): string => (mode === "command" ? COMMAND_PREFIX : "");
