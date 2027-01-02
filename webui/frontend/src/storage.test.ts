import { afterEach, describe, expect, it, vi } from "vitest";
import { onOff, preference } from "./storage";

function browserStorage(initial: Record<string, string> = {}) {
  const kept = new Map(Object.entries(initial));
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null,
    setItem: (k: string, v: string) => void kept.set(k, v),
  });
  return kept;
}

afterEach(() => vi.unstubAllGlobals());

describe("an on/off preference", () => {
  it("means the default until something recognisable is stored", () => {
    expect(onOff(true).parse(null)).toBe(true);
    expect(onOff(false).parse(null)).toBe(false);
    expect(onOff(true).parse("nonsense")).toBe(true);
    expect(onOff(false).parse("on")).toBe(true);
    expect(onOff(true).parse("off")).toBe(false);
  });
});

describe("a stored preference", () => {
  it("starts from what the browser kept, and writes changes back", () => {
    const kept = browserStorage({ choice: "on" });
    const pref = preference("choice", onOff(false));
    expect(pref.value.value).toBe(true);
    pref.set(false);
    expect(pref.value.value).toBe(false);
    expect(kept.get("choice")).toBe("off");
  });

  it("still works while the browser refuses to store anything", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    const pref = preference("choice", onOff(true));
    expect(pref.value.value).toBe(true);
    pref.set(false);
    expect(pref.value.value).toBe(false);
  });
});
