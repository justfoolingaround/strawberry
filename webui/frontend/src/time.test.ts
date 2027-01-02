import { describe, expect, it } from "vitest";
import {
  behindLabel,
  formatTime,
  fractionsOf,
  interpolatePosition,
  moveTarget,
  pad2,
  pointerToTime,
  reorderIndex,
  seekTarget,
  splitClock,
} from "./time";

describe("formatTime", () => {
  it("formats mm:ss", () => {
    expect(formatTime(0)).toBe("00:00");
    expect(formatTime(65.9)).toBe("01:05");
    expect(formatTime(3599)).toBe("59:59");
  });
  it("formats h:mm:ss", () => {
    expect(formatTime(3600)).toBe("1:00:00");
    expect(formatTime(3725)).toBe("1:02:05");
  });
  it("handles bad input", () => {
    expect(formatTime(-5)).toBe("00:00");
    expect(formatTime(NaN)).toBe("00:00");
  });
});

describe("interpolatePosition", () => {
  it("advances while playing", () => {
    expect(interpolatePosition(10, true, 1000, 3500, 100)).toBe(12.5);
  });
  it("holds while paused", () => {
    expect(interpolatePosition(10, false, 1000, 9000, 100)).toBe(10);
  });
  it("clamps to duration, and ignores it when unknown", () => {
    expect(interpolatePosition(99, true, 0, 5000, 100)).toBe(100);
    expect(interpolatePosition(99, true, 0, 5000, null)).toBe(104);
  });
  it("never goes negative or backwards", () => {
    expect(interpolatePosition(1, true, 5000, 4000, null)).toBe(1);
    expect(interpolatePosition(-3, false, 0, 0, null)).toBe(0);
  });
});

describe("pointerToTime", () => {
  it("maps linearly", () => {
    expect(pointerToTime(150, 100, 200, 60)).toBe(15);
  });
  it("clamps outside the track", () => {
    expect(pointerToTime(0, 100, 200, 60)).toBe(0);
    expect(pointerToTime(999, 100, 200, 60)).toBe(60);
  });
  it("is 0 for degenerate input", () => {
    expect(pointerToTime(10, 0, 0, 60)).toBe(0);
    expect(pointerToTime(10, 0, 100, 0)).toBe(0);
  });
});

describe("queue reorder helpers", () => {
  it("moveTarget respects bounds", () => {
    expect(moveTarget(0, -1, 3)).toBeNull();
    expect(moveTarget(2, 1, 3)).toBeNull();
    expect(moveTarget(1, -1, 3)).toBe(0);
    expect(moveTarget(1, 1, 3)).toBe(2);
  });
  it("reorderIndex clamps and detects no-ops", () => {
    expect(reorderIndex(1, 1, 4)).toBeNull();
    expect(reorderIndex(0, 9, 4)).toBe(3);
    expect(reorderIndex(2, -4, 4)).toBe(0);
    expect(reorderIndex(0, 0, 0)).toBeNull();
  });
});

describe("the seek bar's keys", () => {
  it("steps by five seconds, a page by thirty, and stays inside the media", () => {
    expect(seekTarget("ArrowRight", 10, 100)).toBe(15);
    expect(seekTarget("ArrowDown", 10, 100)).toBe(5);
    expect(seekTarget("PageUp", 10, 100)).toBe(40);
    expect(seekTarget("ArrowLeft", 2, 100)).toBe(0);
    expect(seekTarget("PageUp", 90, 100)).toBe(100);
  });
  it("jumps to the ends, and ignores other keys", () => {
    expect(seekTarget("Home", 50, 100)).toBe(0);
    expect(seekTarget("End", 50, 100)).toBe(100);
    expect(seekTarget("a", 50, 100)).toBeNull();
  });
});

describe("the slider's bars", () => {
  it("are fractions of the whole, kept inside 0 to 1", () => {
    expect(fractionsOf(25, 100, 60)).toEqual({ played: 0.25, ready: 0.6 });
    expect(fractionsOf(150, 100, 300)).toEqual({ played: 1, ready: 1 });
  });
  it("show nothing without a length, and no ready bar without a buffer", () => {
    expect(fractionsOf(5, 0, 10)).toEqual({ played: 0, ready: 0 });
    expect(fractionsOf(25, 100, null)).toEqual({ played: 0.25, ready: 0 });
  });
});

describe("splitting seconds into a clock", () => {
  it("gives hours, minutes and seconds", () => {
    expect(splitClock(3725.9)).toEqual({ h: 1, m: 2, s: 5 });
    expect(splitClock(59)).toEqual({ h: 0, m: 0, s: 59 });
  });
  it("treats what is not a time as zero", () => {
    expect(splitClock(-5)).toEqual({ h: 0, m: 0, s: 0 });
    expect(splitClock(Number.NaN)).toEqual({ h: 0, m: 0, s: 0 });
  });
  it("pads to two digits", () => {
    expect(pad2(7)).toBe("07");
    expect(pad2(42)).toBe("42");
  });
});

describe("how far behind live", () => {
  it("is just Live when close, unknown, or not a number", () => {
    expect(behindLabel(null)).toBe("Live");
    expect(behindLabel(1.4)).toBe("Live");
    expect(behindLabel(Number.NaN)).toBe("Live");
  });
  it("says how far behind it is with a tenth of a second", () => {
    expect(behindLabel(1.5)).toBe("Live · 1.5 s behind");
    expect(behindLabel(7.04)).toBe("Live · 7.0 s behind");
  });
});
