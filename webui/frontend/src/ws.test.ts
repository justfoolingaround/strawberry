import { describe, expect, it } from "vitest";
import { backoff } from "./ws";

describe("the reconnect delay", () => {
  it("starts at half a second and doubles", () => {
    expect([0, 1, 2, 3].map(backoff)).toEqual([500, 1000, 2000, 4000]);
  });
  it("never waits more than ten seconds", () => {
    expect(backoff(5)).toBe(10000);
    expect(backoff(50)).toBe(10000);
  });
});
