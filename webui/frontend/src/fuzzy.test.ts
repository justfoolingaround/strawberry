import { describe, expect, it } from "vitest";
import { fuzzyMatch, rank } from "./fuzzy";

describe("fuzzyMatch", () => {
  it("matches everything when nothing is typed", () => {
    expect(fuzzyMatch("", "Anything")).toEqual({ score: 0, indexes: [] });
    expect(fuzzyMatch("   ", "Anything")).toEqual({ score: 0, indexes: [] });
  });

  it("ignores case and reports which characters matched", () => {
    expect(fuzzyMatch("SKIP", "Skip to the next item")?.indexes).toEqual([0, 1, 2, 3]);
  });

  it("finds scattered letters, in order, and no others", () => {
    expect(fuzzyMatch("sti", "Skip to the next item")?.indexes).toEqual([0, 5, 17]);
    expect(fuzzyMatch("xz", "Skip to the next item")).toBeNull();
    expect(fuzzyMatch("ps", "Skip")).toBeNull();
  });

  it("needs every word, in any order", () => {
    expect(fuzzyMatch("next skip", "Skip to the next item")).not.toBeNull();
    expect(fuzzyMatch("next banana", "Skip to the next item")).toBeNull();
  });

  it("prefers a whole run to scattered letters, and the start of a word to the middle", () => {
    const run = fuzzyMatch("sta", "Statistics")?.score ?? 0;
    const scattered = fuzzyMatch("sta", "Skip to the next item, again")?.score ?? 0;
    expect(run).toBeGreaterThan(scattered);
    const start = fuzzyMatch("go", "Go to Settings")?.score ?? 0;
    const middle = fuzzyMatch("go", "Forgot")?.score ?? 0;
    expect(start).toBeGreaterThan(middle);
  });
});

describe("rank", () => {
  const names = ["Leave the channel", "Join a channel…", "Clear the queue", "Channel: change"];

  it("keeps the order when nothing is typed", () => {
    expect(rank(names, "", (n) => n).map((r) => r.item)).toEqual(names);
  });

  it("drops what does not match and puts the best first", () => {
    const found = rank(names, "chan", (n) => n).map((r) => r.item);
    expect(found[0]).toBe("Channel: change");
    expect(found).not.toContain("Clear the queue");
    expect(found).toHaveLength(3);
  });

  it("keeps the original order between equal scores", () => {
    const same = ["alpha one", "alpha two", "alpha three"];
    expect(rank(same, "alpha", (n) => n).map((r) => r.item)).toEqual(same);
  });
});
