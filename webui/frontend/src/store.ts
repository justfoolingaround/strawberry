import { computed, signal } from "@preact/signals";
import { ApiError, api, setUnauthorizedHandler } from "./api";
import { interpolatePosition } from "./time";
import { THEME_COLOR } from "./theme-colors.generated";
import type { Info, Notice, NoticeLevel, State } from "./types";

export type Auth = "unknown" | "in" | "out";
export type WsStatus = "connecting" | "open" | "closed";
/** One main tab does everything day to day; the others are settings. */
export type Tab = "remote" | "stats" | "settings";

/** A notice on screen. `leaving` plays the exit animation before removal. */
export interface Toast extends Notice { leaving: boolean }

export const auth = signal<Auth>("unknown");
export const state = signal<State | null>(null);
export const info = signal<Info | null>(null);
export const wsStatus = signal<WsStatus>("connecting");
export const tab = signal<Tab>("remote");

/** Switch screens. Where the browser can, the artwork travels between the
 * mini player and the full player instead of one cutting to the other. */
export function go(next: Tab): void {
  if (tab.value === next) return;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const start = (document as Document & { startViewTransition?: (cb: () => Promise<void>) => unknown }).startViewTransition;
  if (!start || reduced) {
    tab.value = next;
    return;
  }
  start.call(document, async () => {
    tab.value = next;
    await new Promise((resolve) => setTimeout(resolve, 0)); // let the new screen render
  });
}

/** Whether the add sheet / channel sheet is open. */
export const addOpen = signal(false);
export const channelOpen = signal(false);
/** What a screen reader is told (track changes, status): see `Announcer`. */
export const announcement = signal("");
export const toasts = signal<Toast[]>([]);
/** performance.now() reading when the current `state` arrived */
export const receivedAt = signal(0);
/** ticks while playing so position displays re-render */
export const clock = signal(performance.now());

export const connected = computed(() => wsStatus.value === "open" && !!state.value?.ready);

/** True when `incoming` is older than what is shown, from the same server run. */
export function isStale(current: State | null, incoming: State): boolean {
  return current !== null && current.boot === incoming.boot && incoming.rev < current.rev;
}

export function setState(s: State): void {
  // a command's reply and a pushed update can cross; keep the newer
  if (isStale(state.value, s)) return;
  receivedAt.value = performance.now();
  state.value = s;
}

export function currentPosition(): number {
  const s = state.value;
  if (!s) return 0;
  void clock.value; // subscribe
  return interpolatePosition(s.position, s.status === "playing", receivedAt.value, performance.now(), s.duration);
}

export type Theme = "auto" | "light" | "dark" | "amoled";
export const THEMES: Theme[] = ["auto", "light", "dark", "amoled"];
const THEME_KEY = "strawberry.theme";

/** A stored value as a theme; anything unknown is "auto". */
export function parseTheme(raw: string | null): Theme {
  return THEMES.includes(raw as Theme) ? (raw as Theme) : "auto";
}

function loadTheme(): Theme {
  try {
    return parseTheme(localStorage.getItem(THEME_KEY));
  } catch {
    return "auto";
  }
}

/** The look in use: your choice, or the device's own when it is "auto". */
export const theme = signal<Theme>(loadTheme());

/** Put `t` on the page: a data attribute the styles key off, and the bar colour. */
export function applyTheme(t: Theme): void {
  const root = document.documentElement;
  if (t === "auto") delete root.dataset.theme;
  else root.dataset.theme = t;
  const dark = window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? true;
  const shown = t === "auto" ? (dark ? "dark" : "light") : t;
  document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]').forEach((m) => {
    m.removeAttribute("media");
    m.content = THEME_COLOR[shown];
  });
}

/** Choose a look; kept on this browser only. */
export function setTheme(t: Theme): void {
  theme.value = t;
  try {
    localStorage.setItem(THEME_KEY, t);
  } catch {
    /* private mode: it still applies until the page closes */
  }
  applyTheme(t);
}

const NOTIFY_KEY = "strawberry.notifications";
function loadNotify(): boolean {
  try {
    return localStorage.getItem(NOTIFY_KEY) !== "off";
  } catch {
    return true;
  }
}
/** Whether pop-up notifications are shown. Per browser: a phone and a desktop
 * can differ. Errors are still shown in the player either way. */
export const notifications = signal<boolean>(loadNotify());
export function setNotifications(on: boolean): void {
  notifications.value = on;
  try {
    localStorage.setItem(NOTIFY_KEY, on ? "on" : "off");
  } catch {
    /* private mode: it lasts until the page closes */
  }
  if (!on) toasts.value = [];
}

const DEVELOPER_KEY = "strawberry.developer";
function loadDeveloper(): boolean {
  try {
    return localStorage.getItem(DEVELOPER_KEY) === "on";
  } catch {
    return false;
  }
}
/** Whether the developer tools (the Statistics screen) are shown. Per browser,
 * off until asked for. */
export const developerTools = signal<boolean>(loadDeveloper());
export function setDeveloperTools(on: boolean): void {
  developerTools.value = on;
  try {
    localStorage.setItem(DEVELOPER_KEY, on ? "on" : "off");
  } catch {
    /* private mode: it lasts until the page closes */
  }
  if (!on && tab.value === "stats") tab.value = "settings";
}

/** Whether to offer the statistics: the server allows them and this browser asked. */
export function statsVisible(): boolean {
  return developerTools.value && info.value?.developer_tools === true;
}

/** How long the exit animation runs; the CSS uses the same figure. */
export const LEAVE_MS = 260;
/** At most this many on screen: a burst keeps the newest. */
export const MAX_TOASTS = 4;
const timers = new Map<string, ReturnType<typeof setTimeout>>();

/** Show a notice from the server. Does nothing while notifications are off.
 * A notice with the id of one already showing replaces it in place. */
export function notify(n: Notice): void {
  if (!notifications.value) return;
  const rest = toasts.value.filter((t) => t.id !== n.id);
  toasts.value = [...rest, { ...n, leaving: false }].slice(-MAX_TOASTS);
  arm(n.id, n.ttl_ms);
}
function arm(id: string, ms: number): void {
  clearTimeout(timers.get(id));
  timers.set(id, setTimeout(() => dismissToast(id), ms));
}
/** Keep a toast while it is being read (hover/focus), then give it a short grace. */
export function holdToast(id: string, held: boolean): void {
  if (held) clearTimeout(timers.get(id));
  else arm(id, 2000);
}

let localSeq = 0;
/** A message from this page itself (a failed request), not from the server. */
export function toast(message: string, level: NoticeLevel = "info"): void {
  notify({
    id: `local-${++localSeq}`, level, kind: level, title: null, message,
    ttl_ms: level === "error" ? 6000 : 3500,
  });
}
export function dismissToast(id: string): void {
  clearTimeout(timers.get(id));
  timers.delete(id);
  if (!toasts.value.some((t) => t.id === id && !t.leaving)) return;
  toasts.value = toasts.value.map((t) => (t.id === id ? { ...t, leaving: true } : t));
  setTimeout(() => { toasts.value = toasts.value.filter((t) => t.id !== id); }, LEAVE_MS);
}

setUnauthorizedHandler(() => {
  auth.value = "out";
  state.value = null;
});

/** Like `act`, but the failure comes back instead of being toasted, for a form
 * that shows it next to the field. */
export async function tryAct(call: () => Promise<State>): Promise<string | null> {
  try {
    setState(await call());
    return null;
  } catch (e) {
    if (e instanceof ApiError) return e.status === 401 ? null : e.detail;
    return String(e);
  }
}

/** Run an API call that returns State; replace the signal with it, toast failures. */
export async function act(call: () => Promise<State>): Promise<boolean> {
  try {
    setState(await call());
    return true;
  } catch (e) {
    reportError(e);
    return false;
  }
}

export function reportError(e: unknown): void {
  if (e instanceof ApiError) {
    if (e.status === 401) return; // login screen takes over
    toast(e.detail, "error");
  } else {
    toast(String(e), "error");
  }
}

/** Fetch state + info and enter the app, or fall to login on 401. */
export async function bootstrap(): Promise<void> {
  try {
    const [s, i] = await Promise.all([api.state(), api.info()]);
    info.value = i;
    setState(s);
    auth.value = "in";
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) auth.value = "out";
    else {
      reportError(e);
      auth.value = "out";
    }
  }
}

/** Quiet re-sync used by the socket; a 401 still reaches the login screen via api.ts. */
export async function refetchState(): Promise<void> {
  try {
    setState(await api.state());
  } catch {
    /* the socket retry loop keeps trying */
  }
}

export async function logout(): Promise<void> {
  try {
    await api.logout();
  } catch {
    /* ignore */
  }
  auth.value = "out";
  state.value = null;
}
