import { describe, expect, it } from "vitest";
import { formatTime, interpolatePosition, moveTarget, pointerToTime, reorderIndex } from "./time";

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
