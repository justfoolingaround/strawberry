import { type Codec, preference } from "./storage";
import { THEME_COLOR } from "./theme-colors.generated";

export type Theme = "auto" | "light" | "dark" | "amoled";
const THEMES: readonly Theme[] = ["auto", "light", "dark", "amoled"];

/** A stored value as a theme; anything unknown is "auto". */
export function parseTheme(raw: string | null): Theme {
  return THEMES.find((t) => t === raw) ?? "auto";
}

const codec: Codec<Theme> = { parse: parseTheme, format: (t) => t };
const stored = preference("strawberry.theme", codec);

/** The look in use: your choice, or the device's own when it is "auto". */
export const theme = stored.value;

/** Put `t` on the page: a data attribute the styles key off, and the bar colour. */
export function applyTheme(t: Theme): void {
  const root = document.documentElement;
  if (t === "auto") delete root.dataset["theme"];
  else root.dataset["theme"] = t;
  const dark = window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? true;
  const shown = t === "auto" ? (dark ? "dark" : "light") : t;
  for (const meta of document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')) {
    meta.removeAttribute("media");
    meta.content = THEME_COLOR[shown];
  }
}

/** Choose a look; kept on this browser only. */
export function setTheme(t: Theme): void {
  stored.set(t);
  applyTheme(t);
}
