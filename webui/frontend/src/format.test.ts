import { describe, expect, it } from "vitest";
import { resumeText } from "./format";

describe("resumeText", () => {
  it("says where, what, how far in, and how many more", () => {
    expect(resumeText({ channel: "Guild · General", queued: 3, title: "Song", position: 75 }))
      .toBe("Pick up in Guild · General: “Song” from 01:15 and 2 more.");
  });
  it("leaves out what it does not have", () => {
    expect(resumeText({ channel: "Alice", queued: 1, title: "Song", position: 0.4 }))
      .toBe("Pick up in Alice: “Song”.");
    expect(resumeText({ channel: "Alice", queued: 2, title: null, position: 0 }))
      .toBe("Pick up in Alice: the queue.");
  });
});

import { answeredShare, formatBytes, formatKbps, formatMs, formatUptime } from "./format";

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
