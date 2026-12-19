import { describe, expect, it, vi } from "vitest";
import { isStale } from "./store";
import type { State } from "./types";

const at = (boot: string, rev: number) => ({ boot, rev }) as State;

describe("isStale", () => {
  it("accepts anything when nothing is shown yet", () => {
    expect(isStale(null, at("a", 0))).toBe(false);
  });
  it("rejects an older state from the same server run", () => {
    expect(isStale(at("a", 5), at("a", 4))).toBe(true);
  });
  it("accepts the same or a newer one", () => {
    expect(isStale(at("a", 5), at("a", 5))).toBe(false);
    expect(isStale(at("a", 5), at("a", 6))).toBe(false);
  });
  it("accepts a lower rev from a restarted server", () => {
    expect(isStale(at("a", 50), at("b", 1))).toBe(false);
  });
});

import { beforeEach } from "vitest";
import { LEAVE_MS, MAX_TOASTS, dismissToast, notify, notifications, setNotifications, toasts } from "./store";
import type { Notice } from "./types";
import { THEME_COLOR } from "./theme-colors.generated";

const notice = (id: string, extra: Partial<Notice> = {}): Notice => ({
  id, level: "info", kind: "info", title: null, message: id, ttl_ms: 10_000, ...extra,
});

describe("notifications", () => {
  beforeEach(() => { setNotifications(true); toasts.value = []; });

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

describe("theme", () => {
  it("reads a stored value and falls back to auto for anything else", async () => {
    const { parseTheme } = await import("./store");
    expect(parseTheme("amoled")).toBe("amoled");
    expect(parseTheme("dark")).toBe("dark");
    expect(parseTheme("neon")).toBe("auto");
    expect(parseTheme(null)).toBe("auto");
  });

  it("puts the choice on the page and removes it for auto", async () => {
    const root = { dataset: {} as Record<string, string> };
    const metas = [{ content: "", removeAttribute: vi.fn() }];
    vi.stubGlobal("document", { documentElement: root, querySelectorAll: () => metas });
    vi.stubGlobal("window", { matchMedia: () => ({ matches: true }) });
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
    const { setTheme } = await import("./store");
    setTheme("amoled");
    expect(root.dataset.theme).toBe("amoled");
    expect(metas[0].content).toBe("#000000"); // the browser bar goes black too
    setTheme("auto");
    expect(root.dataset.theme).toBeUndefined();
    expect(metas[0].content).toBe(THEME_COLOR.dark); // auto on a dark device
    vi.unstubAllGlobals();
  });
});
