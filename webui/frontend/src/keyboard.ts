import { commandEntries } from "./entries";
import { tab } from "./nav";
import { closePalette, helpOpen, openPalette, palette } from "./palette";
import { info, state } from "./session";
import { focusIsBusy, type Shortcut, shortcutFor } from "./shortcuts";

/** Run what a shortcut stands for: the palettes here, anything else as the
 * command that wears that shortcut (so a key and the palette never disagree). */
function perform(id: Shortcut): boolean {
  if (id === "go-palette" || id === "command-palette") {
    const mode = id === "go-palette" ? "go" : "command";
    if (palette.value === mode) closePalette();
    else openPalette(mode);
    return true;
  }
  if (id === "help") {
    helpOpen.value = !helpOpen.value;
    return true;
  }
  const command = commandEntries({ state: state.value, info: info.value, tab: tab.value }).find(
    (e) => e.shortcut === id,
  );
  if (!command) return false;
  command.run();
  return true;
}

/** Listen for the keyboard shortcuts on the whole page. Returns how to stop. */
export function installShortcuts(): () => void {
  const onKey = (e: KeyboardEvent) => {
    if (e.defaultPrevented || e.isComposing) return;
    const id = shortcutFor({
      key: e.key,
      ctrlKey: e.ctrlKey,
      metaKey: e.metaKey,
      shiftKey: e.shiftKey,
      altKey: e.altKey,
      focusBusy: focusIsBusy(e.target),
      modalOpen: document.querySelector("dialog[open]") !== null,
    });
    if (id !== null && perform(id)) e.preventDefault();
  };
  window.addEventListener("keydown", onKey);
  return () => window.removeEventListener("keydown", onKey);
}
