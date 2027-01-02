import { describe, expect, it } from "vitest";
import {
  announcementFor,
  blurred,
  distinctPlays,
  queueBadge,
  resumeText,
  runtimeOf,
  runtimeText,
  sourceLabel,
  statusOf,
  subtitleOf,
} from "./describe";
import type { Item, Played, State } from "./types";

describe("resumeText", () => {
  it("says where, what, how far in, and how many more", () => {
    expect(resumeText({ channel: "Guild · General", queued: 3, title: "Song", position: 75 })).toBe(
      "Pick up in Guild · General: “Song” from 01:15 and 2 more.",
    );
  });
  it("leaves out what it does not have", () => {
    expect(resumeText({ channel: "Alice", queued: 1, title: "Song", position: 0.4 })).toBe(
      "Pick up in Alice: “Song”.",
    );
    expect(resumeText({ channel: "Alice", queued: 2, title: null, position: 0 })).toBe(
      "Pick up in Alice: the queue.",
    );
  });
});

const item = (duration: number | null) => ({
  auto: false,
  id: "q",
  title: "t",
  kind: "file" as const,
  detail: "d",
  duration,
});
const queueState = (current: number | null, position: number, queue: (number | null)[]) =>
  ({
    current: current === null ? null : item(current),
    duration: current,
    position,
    queue: queue.map(item),
  }) as unknown as State;

describe("how long a movie night is", () => {
  it("adds up what is playing and what is queued, and says when it ends", () => {
    const now = new Date("2026-12-19T21:30:00");
    const r = runtimeOf(queueState(3600, 600, [3600, 1200]), now);
    expect(r).toMatchObject({ seconds: 3000 + 3600 + 1200, unknown: 0 });
    expect(r.endsAt?.getTime()).toBe(now.getTime() + 7800 * 1000);
    expect(runtimeText(r, "en-US")).toBe("about 2h 10m, ends around 11:40 PM");
  });
  it("does not guess at links it has not measured", () => {
    const r = runtimeOf(queueState(3600, 0, [null, 1800, null]), new Date());
    expect(r.unknown).toBe(2);
    expect(r.endsAt).toBeNull();
    expect(runtimeText(r)).toBe("1h 30m + 2 not measured yet");
  });
  it("says nothing for an empty queue", () => {
    expect(runtimeText(runtimeOf(queueState(null, 0, []), new Date()))).toBe("");
  });
});

describe("what was played", () => {
  const play = (source: string, at: number): Played => ({
    title: source,
    kind: "url",
    detail: source,
    source,
    channel: null,
    started_at: at,
    seconds: 1,
    reason: "finished",
  });
  it("lists each thing once, newest first, and skips what cannot be queued again", () => {
    const list = distinctPlays([play("a", 9), play("b", 8), play("a", 7), { ...play("", 6), source: "" }]);
    expect(list.map((p) => p.source)).toEqual(["a", "b"]);
  });
});

describe("what the player says it is doing", () => {
  it("names each status in words with an icon", () => {
    expect(statusOf("playing", false)).toEqual({ icon: "graphic_eq", label: "Playing" });
    expect(statusOf("paused", false).label).toBe("Paused");
    expect(statusOf("connecting", false).label).toBe("Connecting");
    expect(statusOf("error", false).label).toBe("Error");
    expect(statusOf("idle", false).label).toBe("Idle");
  });
  it("says buffering whatever the status is", () => {
    expect(statusOf("playing", true)).toEqual({ icon: "sync", label: "Buffering" });
  });
});

describe("the line under the title", () => {
  const base: Pick<State, "status" | "phase" | "current" | "queue"> = {
    status: "idle",
    phase: null,
    current: null,
    queue: [],
  };
  it("says what is being done while connecting", () => {
    expect(subtitleOf({ ...base, status: "connecting", phase: "Joining the channel" })).toBe(
      "Joining the channel",
    );
  });
  it("names where the playing item is from", () => {
    const current = {
      auto: false,
      id: "q",
      title: "Heat",
      kind: "file",
      detail: "Movies/Heat.mkv",
      duration: null,
      channel: null,
      site: null,
      adult: false,
    } as const;
    expect(subtitleOf({ ...base, status: "playing", current })).toBe("Movies");
  });
  it("says what to do next when nothing plays", () => {
    expect(subtitleOf(base)).toMatch(/Paste a link/);
    const queued: typeof base = {
      ...base,
      queue: [
        {
          auto: false,
          id: "q",
          title: "t",
          kind: "url",
          detail: "u",
          duration: null,
          channel: null,
          site: null,
          adult: false,
        },
      ],
    } as const;
    expect(subtitleOf(queued)).toBe("Press play to start the queue");
  });
});

describe("what a screen reader is told", () => {
  const playing = (over: Partial<State> = {}): State =>
    ({
      status: "playing",
      phase: null,
      error: null,
      current: { auto: false, id: "q1", title: "Heat", kind: "file", detail: "heat.mkv", duration: 60 },
      ...over,
    }) as State;
  const heard = { track: "q1", status: "playing" };

  it("announces a new track by title", () => {
    expect(announcementFor(playing(), { track: null, status: null })).toBe("Now playing Heat");
  });
  it("says nothing when the track ends and nothing replaces it", () => {
    expect(announcementFor(playing({ current: null }), heard)).toBeNull();
  });
  it("says nothing while nothing changed", () => {
    expect(announcementFor(playing(), heard)).toBeNull();
  });
  it("announces a change of status in words", () => {
    expect(announcementFor(playing({ status: "paused" }), heard)).toBe("Player paused");
    expect(announcementFor(playing({ status: "connecting", phase: "Joining" }), heard)).toBe("Joining");
    expect(announcementFor(playing({ status: "connecting" }), heard)).toBe("Connecting");
    expect(announcementFor(playing({ status: "error", error: "No route" }), heard)).toBe("Error: No route");
  });
});

it("labels only items chosen by autoplay", () => {
  expect(queueBadge({ auto: true })).toBe("Autoplay");
  expect(queueBadge({ auto: false })).toBeNull();
});

describe("where an item is from", () => {
  const link = (over: Partial<Item>): Item => ({
    id: "q1",
    title: "t",
    kind: "url",
    detail: "https://www.youtube.com/watch?v=x",
    duration: null,
    auto: false,
    channel: null,
    site: null,
    adult: false,
    ...over,
  });
  it.each([
    [{ channel: "Pyrocynical", site: "YouTube" }, "Pyrocynical · YouTube"],
    [{ site: "YouTube" }, "YouTube"],
    [{}, "youtube.com"],
    [{ channel: "Pyrocynical" }, "Pyrocynical · youtube.com"],
    [{ detail: "not a link" }, "Link"],
  ])("%j is %s", (over, shown) => {
    expect(sourceLabel(link(over))).toBe(shown);
  });
  it("shows a file as its folder", () => {
    expect(sourceLabel(link({ kind: "file", detail: "Movies/Heat.mkv", site: "YouTube" }))).toBe("Movies");
  });
});

describe("when a picture is blurred", () => {
  const withMode = (adult: "off" | "blur" | "show") => ({ settings: { adult } }) as unknown as State;
  it.each([
    [true, "blur", true],
    [true, "show", false],
    [true, "off", false],
    [false, "blur", false],
  ] as const)("an adult item is %s with the setting at %s: %s", (adult, mode, hidden) => {
    expect(blurred({ adult }, withMode(mode))).toBe(hidden);
  });
  it("is not for nothing playing, or before the state is known", () => {
    expect(blurred(null, withMode("blur"))).toBe(false);
    expect(blurred({ adult: true }, null)).toBe(false);
  });
});
