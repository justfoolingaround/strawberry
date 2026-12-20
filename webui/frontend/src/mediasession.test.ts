import { describe, expect, it } from "vitest";
import { planOf, silentWav } from "./mediasession";
import type { State } from "./types";

const base = {
  status: "playing",
  channel: { guild_id: "1", channel_id: "9", guild_name: "Friends", channel_name: "Movie night" },
  current: {
    auto: false,
    id: "q1",
    title: "Heat",
    kind: "file",
    detail: "heat.mkv",
    duration: 10200,
    channel: null,
    site: null,
  },
  seekable: true,
  duration: 10200,
} as unknown as State;

describe("the lock screen", () => {
  it("shows nothing when nothing is playing", () => {
    expect(planOf(null)).toBeNull();
    expect(planOf({ ...base, current: null })).toBeNull();
  });
  it("names the title and where it is streaming", () => {
    expect(planOf(base)).toEqual({
      title: "Heat",
      artist: "Friends · Movie night",
      playback: "playing",
      duration: 10200,
    });
  });
  it("has no scrub bar for what cannot be sought, and says paused", () => {
    const p = planOf({ ...base, status: "paused", seekable: false });
    expect(p?.playback).toBe("paused");
    expect(p?.duration).toBeNull();
  });
});

describe("the silent sound", () => {
  it("is a well-formed one-second mono WAV of silence", () => {
    const wav = silentWav();
    const text = (a: number, n: number) => String.fromCharCode(...wav.slice(a, a + n));
    expect(text(0, 4)).toBe("RIFF");
    expect(text(8, 4)).toBe("WAVE");
    expect(new DataView(wav.buffer).getUint32(24, true)).toBe(8000);
    expect(wav.length).toBe(44 + 8000);
    expect(new Set(wav.slice(44))).toEqual(new Set([128]));
  });
});
