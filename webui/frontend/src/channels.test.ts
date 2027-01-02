import { describe, expect, it } from "vitest";
import { DIRECT, initialOf, matches, openingPlace, placeCount, plural, sheetTitle } from "./channels";
import type { Channel, Directory } from "./types";

const guild = (id: string) => ({ id, name: id, icon: null, channels: [] });
const chat = { id: "c", name: "Ann", group: false, members: 1, icon: null };
const dir = (guilds: string[], direct: boolean): Directory => ({
  guilds: guilds.map(guild),
  direct: direct ? [chat] : [],
});
const joined = (guild_id: string | null): Channel => ({
  guild_id,
  channel_id: "9",
  guild_name: null,
  channel_name: null,
});

describe("where the channel sheet opens", () => {
  it("counts the chats as one place", () => {
    expect(placeCount(dir(["a", "b"], true))).toBe(3);
    expect(placeCount(dir([], false))).toBe(0);
  });
  it("opens where you already are", () => {
    expect(openingPlace(dir(["a", "b"], true), joined("b"))).toBe("b");
    expect(openingPlace(dir(["a", "b"], true), joined(null))).toBe(DIRECT);
  });
  it("goes straight in when there is one place, and lists them otherwise", () => {
    expect(openingPlace(dir(["a"], false), null)).toBe("a");
    expect(openingPlace(dir([], true), null)).toBe(DIRECT);
    expect(openingPlace(dir(["a"], true), null)).toBeNull();
    expect(openingPlace(dir([], false), null)).toBeNull();
  });
});

describe("the channel sheet's words", () => {
  it("titles each step", () => {
    expect(sheetTitle(null, undefined, false)).toBe("Join a channel");
    expect(sheetTitle(null, undefined, true)).toBe("Change channel");
    expect(sheetTitle(DIRECT, undefined, true)).toBe("Direct messages");
    expect(sheetTitle("g", "Friends", true)).toBe("Friends");
    expect(sheetTitle("g", undefined, true)).toBe("Server");
  });
  it("filters without minding case or padding", () => {
    expect(matches("Movie Night", "  movie ")).toBe(true);
    expect(matches("Movie Night", "music")).toBe(false);
  });
  it("makes an initial and counts in plain words", () => {
    expect(initialOf("friends")).toBe("F");
    expect(initialOf("")).toBe("?");
    expect(plural(1, "chat")).toBe("1 chat");
    expect(plural(3, "voice channel")).toBe("3 voice channels");
  });
});
