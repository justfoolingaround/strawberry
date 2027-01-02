import { describe, expect, it } from "vitest";
import { AUTO, choices, nextLabel, nextTrack, OFF, type Subtitles, shownLabel } from "./subtitles";

const track = (id: string, label: string) => ({ id, label, language: null, forced: false, default: false });
const offered = (selected: string | null, extra: Partial<Subtitles> = {}): Subtitles => ({
  tracks: [track("a", "English"), track("b", "Russian")],
  selected,
  mode: "auto",
  loading: false,
  ...extra,
});

describe("the menu", () => {
  it("offers off, each track, then automatic, marking what is on screen", () => {
    expect(choices(offered("b"))).toEqual([
      { track: OFF, label: "Off", current: false },
      { track: "a", label: "English", current: false },
      { track: "b", label: "Russian", current: true },
      { track: AUTO, label: "Automatic (by language)", current: false },
    ]);
  });

  it("marks off when nothing is shown", () => {
    expect(choices(offered(null))[0]?.current).toBe(true);
  });

  it("offers only off when the item has no tracks", () => {
    expect(choices(offered(null, { tracks: [] })).map((c) => c.track)).toEqual([OFF]);
  });
});

describe("the key", () => {
  it.each([
    [null, "a"],
    ["a", "b"],
    ["b", OFF],
  ])("moves from %s to %s", (from, to) => {
    expect(nextTrack(offered(from))).toBe(to);
  });

  it("stays off when there is nothing to show", () => {
    expect(nextTrack(offered(null, { tracks: [] }))).toBe(OFF);
  });

  it("says where it goes", () => {
    expect(nextLabel(offered(null))).toBe("Subtitles: English");
    expect(nextLabel(offered("b"))).toBe("Subtitles: off");
  });
});

describe("the button", () => {
  it("shows the track, off, or that it is loading", () => {
    expect(shownLabel(offered("b"))).toBe("Russian");
    expect(shownLabel(offered(null))).toBe("Off");
    expect(shownLabel(offered("a", { loading: true }))).toBe("Loading");
  });
});
