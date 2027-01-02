import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { api } from "./api";
import {
  type Context,
  channelEntries,
  commandEntries,
  playedEntries,
  screenEntries,
  typedEntries,
} from "./entries";
import { readInput } from "./palette";
import { state } from "./session";
import type { Directory, Info, Played, State } from "./types";

const fixture = <T>(name: string): T =>
  JSON.parse(readFileSync(new URL(`./fixtures/${name}.json`, import.meta.url), "utf8")) as T;

const playing = fixture<State>("state");
const info = fixture<Info>("info");
const context = (state: Partial<State> | null, tab: Context["tab"] = "remote"): Context => ({
  state: state === null ? null : { ...playing, ...state },
  info,
  tab,
});
const idle: Partial<State> = { status: "idle", current: null, queue: [], seekable: false, channel: null };
const titles = (entries: { title: string }[]) => entries.map((e) => e.title);

describe("the input of the palette", () => {
  it("is the go palette until it starts with >", () => {
    expect(readInput("  skip ")).toEqual({ mode: "go", query: "skip" });
    expect(readInput(">")).toEqual({ mode: "command", query: "" });
    expect(readInput("> resolution 720")).toEqual({ mode: "command", query: "resolution 720" });
    expect(readInput("a > b")).toEqual({ mode: "go", query: "a > b" });
  });
});

describe("the commands", () => {
  it("offer pause, skip, stop and seeking while something plays", () => {
    const found = titles(commandEntries(context({})));
    expect(found).toEqual(
      expect.arrayContaining(["Pause", "Skip to the next item", "Stop playing", "Back 10 seconds"]),
    );
    expect(found).not.toContain("Resume");
  });

  it("offer resume rather than pause when paused", () => {
    const found = titles(commandEntries(context({ status: "paused" })));
    expect(found).toContain("Resume");
    expect(found).not.toContain("Pause");
  });

  it("offer only what can be done when nothing is playing", () => {
    const found = titles(commandEntries(context(idle)));
    for (const absent of [
      "Pause",
      "Resume",
      "Skip to the next item",
      "Stop playing",
      "Back 10 seconds",
      "Clear the queue",
    ]) {
      expect(found).not.toContain(absent);
    }
    expect(found).toContain("Join a channel…");
    expect(found).not.toContain("Leave the channel");
  });

  it("offer to play a waiting queue, and to clear it", () => {
    const queue = playing.queue.length
      ? playing.queue
      : [
          {
            auto: false,
            id: "x",
            title: "X",
            kind: "url" as const,
            detail: "",
            duration: null,
            channel: null,
            site: null,
            adult: false,
          },
        ];
    const found = commandEntries(context({ ...idle, queue }));
    expect(titles(found)).toContain("Play the queue");
    expect(found.find((e) => e.id === "clear")?.danger).toBe(true);
  });

  it("offer to leave the channel that is joined, or to carry on in the last one", () => {
    expect(titles(commandEntries(context({})))).toContain("Leave the channel");
    const resume = { channel: "Fake Guild · general", queued: 2, title: "Heat", position: 3 };
    const found = titles(commandEntries(context({ ...idle, resume })));
    expect(found).toContain("Carry on in Fake Guild · general");
  });

  it("offer every choice for a stream setting except the one in use", () => {
    const found = titles(commandEntries(context({})));
    expect(found).toContain("Resolution: 720p");
    expect(found).not.toContain(`Resolution: ${playing.settings.resolution}`);
    expect(found).toContain("Mode: camera");
    expect(found).toContain("Codec: AV1");
    expect(found).not.toContain("Codec: H264");
  });

  it("say what a setting is now, so the choice is informed", () => {
    const entry = commandEntries(context({})).find((e) => e.id === "set:resolution:720p");
    expect(entry?.hint).toBe(`Now ${playing.settings.resolution}`);
  });

  it("run a setting change through the settings call", () => {
    const entry = commandEntries(context({})).find((e) => e.id === "set:mode:camera");
    expect(typeof entry?.run).toBe("function");
  });

  it("show the shortcut a command has, and search under the first source's name", () => {
    const entries = commandEntries(context({}));
    expect(entries.find((e) => e.id === "pause")?.shortcut).toBe("play-pause");
    expect(entries.find((e) => e.id === "search:youtube")?.shortcut).toBe("search");
    expect(entries.find((e) => e.id === "search:twitch")?.shortcut).toBeUndefined();
  });

  it("give every command a unique id, a title and an icon", () => {
    const entries = commandEntries(context({}));
    expect(new Set(entries.map((e) => e.id)).size).toBe(entries.length);
    expect(entries.every((e) => e.title && e.icon && e.group)).toBe(true);
  });

  it("list nothing about a player before the first state arrives", () => {
    const found = titles(commandEntries(context(null)));
    expect(found).not.toContain("Pause");
    expect(found).toContain("Sign out");
  });
});

describe("the screens", () => {
  it("leave out the one already open", () => {
    expect(titles(screenEntries(context({}, "library")))).not.toContain("Go to Library");
    expect(titles(screenEntries(context({}, "library")))).toContain("Go to Remote");
  });
});

describe("what was typed", () => {
  it("is a link to add, or to play next", () => {
    const found = typedEntries("https://youtu.be/abc", context({}));
    expect(titles(found)).toEqual([
      "Add to the queue: https://youtu.be/abc",
      "Play next: https://youtu.be/abc",
    ]);
  });

  it("is a search in each source when it is not a link", () => {
    expect(titles(typedEntries("lofi beats", context({})))).toEqual([
      "Search YouTube for “lofi beats”",
      "Search Twitch for “lofi beats”",
    ]);
  });

  it("is nothing when it is blank", () => {
    expect(typedEntries("   ", context({}))).toEqual([]);
  });
});

describe("the places to go", () => {
  const directory: Directory = {
    guilds: [
      {
        id: "1",
        name: "Guild",
        icon: null,
        channels: [
          { id: "10", name: "general", stage: false },
          { id: "11", name: "talk", stage: true },
        ],
      },
    ],
    direct: [{ id: "20", name: "A friend", group: false, members: 2, icon: null }],
  };

  it("are the channels and chats, except the one already joined", () => {
    const found = channelEntries(
      directory,
      context({ channel: { guild_id: "1", channel_id: "10", guild_name: "Guild", channel_name: "general" } }),
    );
    expect(titles(found)).toEqual(["Join Guild · talk", "Join A friend"]);
    expect(found[0]?.hint).toBe("A stage channel");
    expect(found[1]?.hint).toBe("A chat");
  });

  it("include recently played items, each once", () => {
    const play = (title: string, source: string): Played => ({
      title,
      kind: "url",
      detail: "",
      source,
      channel: null,
      started_at: 1,
      seconds: null,
      reason: null,
    });
    const found = playedEntries([
      play("A", "https://a"),
      play("A again", "https://a"),
      play("B", "https://b"),
    ]);
    expect(titles(found)).toEqual(["A", "B"]);
  });
});

it.each([
  [false, "turn on"],
  [true, "turn off"],
] as const)("offers only the applicable autoplay action when enabled is %s", (autoplay, action) => {
  const commands = commandEntries(context({ settings: { ...playing.settings, autoplay } }));
  expect(titles(commands).filter((title) => title.startsWith("Autoplay"))).toEqual([`Autoplay: ${action}`]);
});

it.each([false, true])(
  "posts the inverse of autoplay %s without changing other settings",
  async (autoplay) => {
    const settings = vi.spyOn(api, "settings").mockResolvedValue(playing);
    try {
      const commands = commandEntries(context({ settings: { ...playing.settings, autoplay } }));
      commands.find((entry) => entry.id === "set:autoplay")?.run();
      expect(settings).toHaveBeenCalledExactlyOnceWith({ autoplay: !autoplay });
      await Promise.resolve();
    } finally {
      settings.mockRestore();
      state.value = null;
    }
  },
);

it.each([
  [false, "Incognito: turn on"],
  [true, "Incognito: turn off"],
] as const)("offers the one incognito action that applies when it is %s", (incognito, title) => {
  const commands = commandEntries(context({ settings: { ...playing.settings, incognito } }));
  expect(titles(commands).filter((t) => t.startsWith("Incognito"))).toEqual([title]);
});

it.each([false, true])("posts the inverse of incognito %s and nothing else", async (incognito) => {
  const settings = vi.spyOn(api, "settings").mockResolvedValue(playing);
  try {
    const commands = commandEntries(context({ settings: { ...playing.settings, incognito } }));
    commands.find((entry) => entry.id === "set:incognito")?.run();
    expect(settings).toHaveBeenCalledExactlyOnceWith({ incognito: !incognito });
    await Promise.resolve();
  } finally {
    settings.mockRestore();
    state.value = null;
  }
});

describe("the subtitle commands", () => {
  const withTracks = (selected: string | null): Partial<State> => ({
    subtitles: { ...(playing.subtitles as NonNullable<State["subtitles"]>), selected },
  });

  it("offer the next track on the key, and every track that is not on screen", () => {
    const commands = commandEntries(context(withTracks("sidecar-1")));
    expect(titles(commands.filter((c) => c.group === "Subtitles"))).toEqual([
      "Subtitles: Russian",
      "Subtitles: Off",
      "Subtitles: Russian",
      "Subtitles: Automatic (by language)",
    ]);
    expect(commands.find((c) => c.shortcut === "subtitles")?.title).toBe("Subtitles: Russian");
  });

  it("offer nothing when the item has no tracks or nothing is playing", () => {
    const none = { subtitles: { ...(playing.subtitles as NonNullable<State["subtitles"]>), tracks: [] } };
    for (const s of [none, { subtitles: null }]) {
      expect(commandEntries(context(s)).filter((c) => c.group === "Subtitles")).toEqual([]);
    }
  });

  it.each([
    ["subtitles:next", "sidecar-2"],
    ["subtitles:off", "off"],
    ["subtitles:auto", "auto"],
  ])("%s asks the server for %s", async (id, track) => {
    const ask = vi.spyOn(api, "subtitles").mockResolvedValue(playing);
    try {
      commandEntries(context(withTracks("sidecar-1")))
        .find((c) => c.id === id)
        ?.run();
      expect(ask).toHaveBeenCalledExactlyOnceWith(track);
      await Promise.resolve();
    } finally {
      ask.mockRestore();
      state.value = null;
    }
  });
});
