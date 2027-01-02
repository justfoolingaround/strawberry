import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  dismissToast,
  LEAVE_MS,
  MAX_TOASTS,
  notifications,
  notify,
  setNotifications,
  toasts,
} from "./toasts";
import type { Notice } from "./types";

const notice = (id: string, extra: Partial<Notice> = {}): Notice => ({
  id,
  level: "info",
  kind: "info",
  title: null,
  message: id,
  ttl_ms: 10_000,
  ...extra,
});

describe("notifications", () => {
  beforeEach(() => {
    setNotifications(true);
    toasts.value = [];
  });

  it("shows a notice, and can be switched off and on", () => {
    notify(notice("a"));
    expect(toasts.value.map((t) => t.id)).toEqual(["a"]);
    setNotifications(false);
    expect(notifications.value).toBe(false);
    expect(toasts.value).toEqual([]); // switching off clears what is showing
    notify(notice("b"));
    expect(toasts.value).toEqual([]); // and nothing new appears
    setNotifications(true);
    notify(notice("c"));
    expect(toasts.value.map((t) => t.id)).toEqual(["c"]);
  });

  it("remembers the choice in the browser", () => {
    const kept = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => kept.get(k) ?? null,
      setItem: (k: string, v: string) => void kept.set(k, v),
    });
    setNotifications(false);
    expect(localStorage.getItem("strawberry.notifications")).toBe("off");
    setNotifications(true);
    expect(localStorage.getItem("strawberry.notifications")).toBe("on");
    vi.unstubAllGlobals();
  });

  it("keeps the newest few when a burst arrives", () => {
    for (let i = 0; i < MAX_TOASTS + 3; i++) notify(notice(`n${i}`));
    expect(toasts.value).toHaveLength(MAX_TOASTS);
    expect(toasts.value[toasts.value.length - 1]?.id).toBe(`n${MAX_TOASTS + 2}`);
  });

  it("replaces a notice that has the same id instead of stacking it", () => {
    notify(notice("x", { message: "one" }));
    notify(notice("x", { message: "two" }));
    expect(toasts.value.map((t) => t.message)).toEqual(["two"]);
  });

  it("plays the exit before removing", async () => {
    vi.useFakeTimers();
    notify(notice("y"));
    dismissToast("y");
    expect(toasts.value[0]?.leaving).toBe(true);
    vi.advanceTimersByTime(LEAVE_MS + 1);
    expect(toasts.value).toEqual([]);
    vi.useRealTimers();
  });
});
