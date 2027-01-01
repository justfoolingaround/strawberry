import { signal } from "@preact/signals";
import { ApiError, api, setUnauthorizedHandler, UNAUTHORIZED } from "./api";
import { interpolatePosition } from "./time";
import { toast } from "./toasts";
import type { Auth, Info, State, WsStatus } from "./types";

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

export function currentPosition(): number {
  const s = state.value;
  if (!s) return 0;
  void clock.value; // subscribe
  return interpolatePosition(
    s.position,
    s.status === "playing",
    receivedAt.value,
    performance.now(),
    s.duration,
  );
}

function signOut(): void {
  auth.value = "out";
  state.value = null;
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

/** Fetch state + info and enter the app, or fall to login on 401. */
export async function bootstrap(): Promise<void> {
  try {
    const [s, i] = await Promise.all([api.state(), api.info()]);
    info.value = i;
    setState(s);
    auth.value = "in";
  } catch (e) {
    reportError(e);
    auth.value = "out";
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

export async function logout(): Promise<void> {
  try {
    await api.logout();
  } catch {
    // signing out locally is enough
  }
  signOut();
}
