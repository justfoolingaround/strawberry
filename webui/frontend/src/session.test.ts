import { describe, expect, it } from "vitest";
import { isStale } from "./session";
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
