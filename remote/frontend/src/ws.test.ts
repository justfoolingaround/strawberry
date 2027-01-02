import { describe, expect, it } from "vitest";
import { toasts } from "./toasts";
import { backoff, receive } from "./ws";

describe("the reconnect delay", () => {
  it("starts at half a second and doubles", () => {
    expect([0, 1, 2, 3].map(backoff)).toEqual([500, 1000, 2000, 4000]);
  });
  it("never waits more than ten seconds", () => {
    expect(backoff(5)).toBe(10000);
    expect(backoff(50)).toBe(10000);
  });
});

describe("a pushed message", () => {
  it("that this page does not know is said, once, not dropped in silence", () => {
    toasts.value = [];
    receive(JSON.stringify({ type: "state", state: { status: "a status from the future" } }));
    receive(JSON.stringify({ type: "state", state: {} }));
    expect(toasts.value.map((t) => [t.level, t.message])).toEqual([
      ["error", "The server sent an update this page does not know. Reload to update it."],
    ]);
  });
});
