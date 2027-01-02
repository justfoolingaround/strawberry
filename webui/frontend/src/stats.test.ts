import { describe, expect, it } from "vitest";
import {
  advance,
  cpuText,
  heartbeatsFailing,
  heartbeatsLost,
  mediaTotals,
  NO_SERIES,
  secondsAhead,
  totalDropped,
  verdict,
} from "./stats";
import type { Stats } from "./types";

/** A healthy stream; each test spoils one thing. */
const reading = (over: Partial<Stats> = {}): Stats =>
  ({
    connected: true,
    streaming: true,
    latency: { gateway_ms: 40, media_ms: 20, heartbeats_sent: 10, heartbeats_acked: 10 },
    video: { fps: 30, kbps: 2000, frames: 900, packets: 3000, bytes: 1_500_000 },
    audio: { fps: 50, kbps: 128, frames: 1500, packets: 1500, bytes: 40_000 },
    drops: { source_video: 0, source_audio: 0, slips: 0, stalls: 0 },
    buffer: { seconds_ahead: 4, bytes_ahead: null, fill_kbps: null },
    process: { cpu_percent: 20, loop_lag_ms: 5 },
    ...over,
  }) as Stats;

describe("the verdict on a stream", () => {
  it("says so when all is well", () => {
    expect(verdict(reading())).toEqual({ ok: true, text: "Streaming normally." });
  });
  it("says there is no channel, or nothing streaming, before anything else", () => {
    expect(verdict(reading({ connected: false })).text).toBe("Not in a channel.");
    expect(verdict(reading({ streaming: false }))).toEqual({
      ok: true,
      text: "Connected. Nothing is streaming.",
    });
  });
  it("names the first problem: heartbeats, then stalls, then drops, then lag", () => {
    const lost = reading({ latency: { ...reading().latency, heartbeats_acked: 7 } });
    expect(verdict(lost).text).toMatch(/heartbeats/);
    expect(verdict(reading({ drops: { ...reading().drops, stalls: 1 } })).text).toBe(
      "Ran out of buffered video 1 time.",
    );
    expect(verdict(reading({ drops: { ...reading().drops, stalls: 2 } })).text).toMatch(/2 times/);
    expect(verdict(reading({ drops: { ...reading().drops, source_video: 3 } })).text).toMatch(
      /3 frames or packets/,
    );
    expect(verdict(reading({ process: { ...reading().process, loop_lag_ms: 250 } })).text).toMatch(
      /struggling/,
    );
  });
  it("lets one unanswered heartbeat pass", () => {
    const one = reading({ latency: { ...reading().latency, heartbeats_acked: 9 } });
    expect(heartbeatsLost(one)).toBe(1);
    expect(heartbeatsFailing(one)).toBe(false);
    expect(verdict(one).ok).toBe(true);
  });
});

describe("the sparkline series", () => {
  it("adds one reading to each", () => {
    const next = advance(NO_SERIES, reading(), 12);
    expect(next.roundTrip).toEqual([12]);
    expect(next.gateway).toEqual([40]);
    expect(next.videoFps).toEqual([30]);
    expect(next.ahead).toEqual([4]);
  });
  it("leaves rates out while nothing streams", () => {
    const next = advance(NO_SERIES, reading({ streaming: false }), 12);
    expect(next.videoFps).toEqual([]);
    expect(next.audioKbps).toEqual([]);
    expect(next.cpu).toEqual([20]);
  });
});

describe("the statistics' words", () => {
  it("totals what was dropped", () => {
    expect(totalDropped(reading({ drops: { source_video: 2, source_audio: 3, slips: 4, stalls: 9 } }))).toBe(
      9,
    );
  });
  it("sums up what was sent, and how far ahead the buffer is", () => {
    expect(mediaTotals(reading().video)).toBe(
      `${(900).toLocaleString()} frames, ${(3000).toLocaleString()} packets, 1.4 MB`,
    );
    expect(secondsAhead(4.26)).toBe("4.3 s");
    expect(secondsAhead(null)).toBe("–");
  });
});

describe("cpuText", () => {
  it.each([
    [0, "0%"],
    [80.4, "80%"],
    [100, "100%"],
    [193, "193% (1.9 cores)"],
    [400, "400% (4.0 cores)"],
  ])("says %f as %s", (percent, text) => {
    expect(cpuText(percent)).toBe(text);
  });
});
