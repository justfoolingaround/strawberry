import { describe, expect, it } from "vitest";
import {
  ago,
  answeredShare,
  formatBytes,
  formatCount,
  formatKbps,
  formatLength,
  formatMegabytes,
  formatMs,
  formatUptime,
} from "./format";

describe("the statistics formats", () => {
  it("reads sizes the way people do", () => {
    expect(formatBytes(37)).toBe("37 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(formatBytes(250 * 1024 * 1024)).toBe("250 MB");
  });
  it("shows a dash where there is no reading", () => {
    expect(formatMs(null)).toBe("–");
    expect(formatKbps(undefined)).toBe("–");
    expect(answeredShare(0, 0)).toBe("–");
  });
  it("switches unit where the number gets long", () => {
    expect(formatMs(42.4)).toBe("42 ms");
    expect(formatMs(1250)).toBe("1.3 s");
    expect(formatKbps(850)).toBe("850 kbps");
    expect(formatKbps(3500)).toBe("3.5 Mbps");
    expect(answeredShare(3, 4)).toBe("75%");
  });
  it("counts uptime down to the unit that matters", () => {
    expect(formatUptime(37)).toBe("37s");
    expect(formatUptime(250)).toBe("4m 10s");
    expect(formatUptime(3720)).toBe("1h 02m");
  });
});

describe("lengths and moments in words", () => {
  it("says lengths as people do", () => {
    expect(formatLength(45)).toBe("45 s");
    expect(formatLength(725)).toBe("12 min");
    expect(formatLength(7800)).toBe("2h 10m");
  });
  it("says when, in words", () => {
    expect(ago(1000, 1010)).toBe("just now");
    expect(ago(1000, 1000 + 300)).toBe("5 min ago");
    expect(ago(1000, 1000 + 7200)).toBe("2 h ago");
    expect(ago(1000, 1000 + 100000)).toBe("yesterday");
  });
  it("groups the digits of a count", () => {
    expect(formatCount(1234567)).toBe((1234567).toLocaleString());
  });
});

describe("sizes", () => {
  it("reads bytes the way people do", () => {
    expect(formatBytes(37)).toBe("37 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1024 * 1024 * 820)).toBe("820 MB");
  });
  it("takes a size given in megabytes", () => {
    expect(formatMegabytes(512)).toBe("512 MB");
    expect(formatMegabytes(2048)).toBe("2.0 GB");
  });
});
