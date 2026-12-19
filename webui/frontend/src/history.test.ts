import { describe, expect, it } from "vitest";
import { pushed, sparkPoints } from "./history";

describe("history", () => {
  it("keeps the newest readings and skips what is not a number", () => {
    expect(pushed([1, 2, 3], 4, 3)).toEqual([2, 3, 4]);
    expect(pushed([1, 2], null)).toEqual([1, 2]);
    expect(pushed([1, 2], Number.NaN)).toEqual([1, 2]);
  });
  it("draws nothing for one point and spans the box for more", () => {
    expect(sparkPoints([5], 100, 20)).toBe("");
    expect(sparkPoints([0, 10], 100, 20)).toBe("0.0,20.0 100.0,0.0");
    expect(sparkPoints([3, 3, 3], 100, 20)).toBe("0.0,20.0 50.0,20.0 100.0,20.0");
  });
});
