import { signal } from "@preact/signals";
import { ApiError, api, setUnauthorizedHandler, UNAUTHORIZED } from "./api";
import { interpolatePosition } from "./time";
import { toast } from "./toasts";
import type { Auth, Info, SettingsUpdate, State, WsStatus } from "./types";

export const auth = signal<Auth>("unknown");
export const state = signal<State | null>(null);
export const info = signal<Info | null>(null);
export const wsStatus = signal<WsStatus>("connecting");
/** performance.now() reading when the current `state` arrived */
const receivedAt = signal(0);
/** ticks while playing so position displays re-render */
export const clock = signal(performance.now());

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

/** Whether the position runs on by itself between updates: playing, not held up
 * waiting for what has not been made yet (the server holds the position still
 * then), and with the socket open to say when either changes. */
function flowing(s: State, ws: WsStatus): boolean {
  return s.status === "playing" && s.buffering === null && ws === "open";
}

export function currentPosition(): number {
  const s = state.value;
  if (!s) return 0;
  void clock.value; // subscribe
  return interpolatePosition(
    s.position,
    flowing(s, wsStatus.value),
    receivedAt.value,
    performance.now(),
    s.duration,
  );
}

/** Why the server could not be reached on the way in, while it is asked again. */
export const bootProblem = signal<string | null>(null);
/** How long after a failed start the server is asked again. */
export const BOOT_RETRY_MS = 3000;
let bootRetry: ReturnType<typeof setTimeout> | undefined;

function signOut(): void {
  clearTimeout(bootRetry);
  bootRetry = undefined;
  bootProblem.value = null;
  auth.value = "out";
  state.value = null;
  info.value = null;
}
setUnauthorizedHandler(signOut);

/** What went wrong in words, or null when the login screen takes over. */
export function failureOf(e: unknown): string | null {
  if (!(e instanceof ApiError)) return String(e);
  return e.status === UNAUTHORIZED ? null : e.detail;
}

export function reportError(e: unknown): void {
  const message = failureOf(e);
  if (message !== null) toast(message, "error");
}

/** Null means success, undefined means the login screen took over. */
export async function tryAct(call: () => Promise<State>): Promise<string | null | undefined> {
  try {
    setState(await call());
    return null;
  } catch (e) {
    const message = failureOf(e);
    return message === null ? undefined : message || "The request failed.";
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

let infoAsked = 0;

/** Change settings that what the server offers turns on (adult sources change the
 * search sources), then read what it offers: after the change has landed, never
 * alongside it, or the answer could be from before it. False when it was refused. */
export async function changeOffer(patch: SettingsUpdate): Promise<boolean> {
  if (!(await act(() => api.settings(patch)))) return false;
  const mine = ++infoAsked; // of two changes in a row, the answer after the later one is kept
  try {
    const found = await api.info();
    if (mine === infoAsked) info.value = found;
  } catch (e) {
    if (mine === infoAsked) reportError(e);
  }
  return true;
}

/** Fetch state + info and enter the app. Only a 401 leads to the login screen;
 * a server that cannot be reached, fails or answers in a shape this page does not
 * know is said so, and asked again until it answers. */
export async function bootstrap(): Promise<void> {
  clearTimeout(bootRetry);
  bootRetry = undefined;
  try {
    const [s, i] = await Promise.all([api.state(), api.info()]);
    info.value = i;
    setState(s);
    bootProblem.value = null;
    auth.value = "in";
  } catch (e) {
    const problem = failureOf(e);
    if (problem === null) return; // not signed in: the login screen has taken over
    bootProblem.value = problem || "The server did not answer.";
    auth.value = "unknown";
    bootRetry = setTimeout(() => void bootstrap(), BOOT_RETRY_MS);
  }
}

/** Quiet re-sync used by the socket; a 401 still reaches the login screen via api.ts. */
export async function refetchState(): Promise<void> {
  try {
    setState(await api.state());
  } catch {
    // the socket retry loop keeps trying
  }
}

/** Sign out on the server, then here. When the server cannot be told, this stays
 * signed in and says so: its cookie would still work. False when it did not sign out. */
export async function logout(): Promise<boolean> {
  try {
    await api.logout();
  } catch (e) {
    const problem = failureOf(e);
    if (problem !== null) {
      toast(`Not signed out: ${problem || "the server did not answer"}`, "error");
      return false;
    }
    // a 401: the server already had this browser signed out
  }
  signOut();
  return true;
}
