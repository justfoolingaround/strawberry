import { describe, expect, it, vi } from "vitest";
import { THEME_COLOR } from "./theme-colors.generated";

describe("theme", () => {
  it("reads a stored value and falls back to auto for anything else", async () => {
    const { parseTheme } = await import("./theme");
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
    const { setTheme } = await import("./theme");
    setTheme("amoled");
    expect(root.dataset["theme"]).toBe("amoled");
    expect(metas[0]?.content).toBe("#000000"); // the browser bar goes black too
    setTheme("auto");
    expect(root.dataset["theme"]).toBeUndefined();
    expect(metas[0]?.content).toBe(THEME_COLOR.dark); // auto on a dark device
    vi.unstubAllGlobals();
  });
});
