import { signal } from "@preact/signals";
import { onOff, preference } from "./storage";
import type { Notice, NoticeLevel } from "./types";

/** A notice on screen. `leaving` plays the exit animation before removal. */
export interface Toast extends Notice {
  leaving: boolean;
}

/** How long the exit animation runs; the CSS uses the same figure. */
export const LEAVE_MS = 260;
/** At most this many on screen: a burst keeps the newest. */
export const MAX_TOASTS = 4;
/** What a toast waits after the pointer or focus leaves it. */
const GRACE_MS = 2000;
const ERROR_TTL_MS = 6000;
const INFO_TTL_MS = 3500;

export const toasts = signal<Toast[]>([]);

const notificationsPref = preference("strawberry.notifications", onOff(true));
/** Whether pop-up notifications are shown. Per browser: a phone and a desktop
 * can differ. Errors are still shown in the player either way. */
export const notifications = notificationsPref.value;

export function setNotifications(on: boolean): void {
  notificationsPref.set(on);
  if (!on) toasts.value = [];
}

const timers = new Map<string, ReturnType<typeof setTimeout>>();

function arm(id: string, ms: number): void {
  clearTimeout(timers.get(id));
  timers.set(
    id,
    setTimeout(() => dismissToast(id), ms),
  );
}

/** Show a notice from the server. Does nothing while notifications are off.
 * A notice with the id of one already showing replaces it in place. */
export function notify(n: Notice): void {
  if (!notifications.value) return;
  const rest = toasts.value.filter((t) => t.id !== n.id);
  toasts.value = [...rest, { ...n, leaving: false }].slice(-MAX_TOASTS);
  arm(n.id, n.ttl_ms);
}

/** Keep a toast while it is being read (hover/focus), then give it a short grace. */
export function holdToast(id: string, held: boolean): void {
  if (held) clearTimeout(timers.get(id));
  else arm(id, GRACE_MS);
}

let localSeq = 0;
/** A message from this page itself (a failed request), not from the server. */
export function toast(message: string, level: NoticeLevel = "info"): void {
  notify({
    id: `local-${++localSeq}`,
    level,
    kind: level,
    title: null,
    message,
    ttl_ms: level === "error" ? ERROR_TTL_MS : INFO_TTL_MS,
  });
}

export function dismissToast(id: string): void {
  clearTimeout(timers.get(id));
  timers.delete(id);
  if (!toasts.value.some((t) => t.id === id && !t.leaving)) return;
  toasts.value = toasts.value.map((t) => (t.id === id ? { ...t, leaving: true } : t));
  setTimeout(() => {
    toasts.value = toasts.value.filter((t) => t.id !== id);
  }, LEAVE_MS);
}
