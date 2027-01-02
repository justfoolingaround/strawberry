import { afterEach, describe, expect, it, vi } from "vitest";
import { artworkUrl } from "./artwork";
import { installMediaSession, planOf, silentWav, syncMediaSession } from "./mediasession";
import { state } from "./session";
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
    adult: false,
  },
  settings: { incognito: false, adult: "blur" },
  seekable: true,
  duration: 10200,
} as unknown as State;

const withSettings = (over: Partial<State["settings"]>, adult = false): State => ({
  ...base,
  settings: { ...base.settings, ...over },
  current: base.current ? { ...base.current, adult } : null,
});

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
      artwork: true,
    });
  });
  it("gives the system no title, place or picture while incognito", () => {
    const p = planOf(withSettings({ incognito: true }));
    expect(JSON.stringify(p)).not.toMatch(/Heat|Friends|Movie night/);
    expect(p).toMatchObject({ playback: "playing", artwork: false });
  });
  it("gives no picture of an adult item unless such pictures are shown", () => {
    expect(planOf(withSettings({ adult: "blur" }, true))).toMatchObject({ title: "Heat", artwork: false });
    expect(planOf(withSettings({ adult: "show" }, true))).toMatchObject({ title: "Heat", artwork: true });
    expect(JSON.stringify(planOf(withSettings({ adult: "off" }, true)))).not.toMatch(/Heat|Friends/);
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

describe("the system's media controls", () => {
  function fakeSession() {
    const handlers = new Map<string, unknown>();
    const session = {
      metadata: null as { title: string; artist: string; artwork: unknown[] } | null,
      playbackState: "none",
      setActionHandler: (name: string, handler: unknown) => handlers.set(name, handler),
      setPositionState: vi.fn(),
    };
    vi.stubGlobal("navigator", { mediaSession: session });
    vi.stubGlobal(
      "MediaMetadata",
      class {
        constructor(init: object) {
          Object.assign(this, init);
        }
      },
    );
    vi.stubGlobal(
      "Audio",
      class {
        loop = false;
        play = () => Promise.resolve();
        pause = () => {};
      },
    );
    return { session, handlers };
  }
  afterEach(() => {
    state.value = null;
    artworkUrl.value = null;
    syncMediaSession(); // forgets what it showed, for the next test
    vi.unstubAllGlobals();
  });

  it("hand the system no picture while incognito, even with one at hand", () => {
    const { session } = fakeSession();
    state.value = withSettings({ incognito: true });
    artworkUrl.value = "blob:cover";
    syncMediaSession();
    expect(session.metadata?.artwork).toEqual([]);
    expect(session.metadata?.title).not.toBe("Heat");
  });

  it("drop the last item's length when a live one follows it", () => {
    const { session } = fakeSession();
    state.value = base;
    syncMediaSession();
    expect(session.setPositionState).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 10200 }));
    state.value = { ...base, seekable: false, duration: null };
    syncMediaSession();
    expect(session.setPositionState).toHaveBeenLastCalledWith();
  });

  it("are taken back off, with what they showed, on signing out", () => {
    const { session, handlers } = fakeSession();
    const uninstall = installMediaSession();
    expect(handlers.get("pause")).toBeTypeOf("function");
    state.value = base;
    syncMediaSession();
    expect(session.metadata?.title).toBe("Heat");
    uninstall();
    expect([...handlers.values()].every((h) => h === null)).toBe(true);
    expect(session.metadata).toBeNull();
    expect(session.playbackState).toBe("none");
  });
});
