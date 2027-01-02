/** What the palettes list. An entry is a thing to do; building the lists is
 * separate from showing them so what is offered when can be checked. */
import { addLink } from "./addLink";
import { api } from "./api";
import { distinctPlays } from "./describe";
import type { IconName } from "./icons.generated";
import { checkUrl } from "./link";
import {
  channelOpen,
  developerTools,
  go,
  setDeveloperTools,
  startAdding,
  startSearching,
  statsVisible,
  type Tab,
} from "./nav";
import { helpOpen } from "./palette";
import { act, logout } from "./session";
import type { Shortcut } from "./shortcuts";
import { SEEK_SECONDS } from "./shortcuts";
import { choices, nextLabel, nextTrack } from "./subtitles";
import { setTheme, type Theme, theme } from "./theme";
import type { Directory, Info, Played, State } from "./types";

export interface Entry {
  id: string;
  title: string;
  /** one line saying what it does or what will happen */
  hint?: string;
  icon: IconName;
  group: string;
  shortcut?: Shortcut;
  /** more words that find it */
  keywords?: string;
  danger?: boolean;
  run: () => void;
}

export interface Context {
  state: State | null;
  info: Info | null;
  tab: Tab;
}

const SCREENS: { tab: Tab; title: string; icon: IconName; hint: string }[] = [
  { tab: "remote", title: "Remote", icon: "cast", hint: "The player and the queue" },
  { tab: "search", title: "Search", icon: "search", hint: "Find something to play" },
  { tab: "library", title: "Library", icon: "library_music", hint: "What was played, and your files" },
  { tab: "stats", title: "Statistics", icon: "monitoring", hint: "How the stream is doing" },
  { tab: "settings", title: "Settings", icon: "settings", hint: "Look, quality and account" },
];

/** The screens, minus the one already open (and Statistics unless it is on). */
export function screenEntries(c: Context): Entry[] {
  return SCREENS.filter((s) => s.tab !== c.tab && (s.tab !== "stats" || statsVisible())).map((s) => ({
    id: `go:${s.tab}`,
    title: `Go to ${s.title}`,
    hint: s.hint,
    icon: s.icon,
    group: "Screens",
    keywords: s.title,
    run: () => (s.tab === "search" ? startSearching() : go(s.tab)),
  }));
}

/** Words typed that are a link, or are not: add the link, or search for the words. */
export function typedEntries(text: string, c: Context): Entry[] {
  const typed = text.trim();
  if (!typed) return [];
  if (checkUrl(typed) === "valid") {
    return [
      {
        id: "typed:add",
        title: `Add to the queue: ${typed}`,
        hint: "The link you typed",
        icon: "add",
        group: "This link",
        run: () => void addLink(typed),
      },
      {
        id: "typed:next",
        title: `Play next: ${typed}`,
        hint: "Puts it at the front of the queue",
        icon: "queue_music",
        group: "This link",
        run: () => void addLink(typed, { playNext: true }),
      },
    ];
  }
  return (c.info?.search ?? []).map((s) => ({
    id: `typed:search:${s.id}`,
    title: `Search ${s.label} for “${typed}”`,
    hint: s.hint,
    icon: "search" as const,
    group: "Search",
    run: () => startSearching(typed, s.id),
  }));
}

/** What was played, each to queue again. */
export function playedEntries(plays: readonly Played[]): Entry[] {
  return distinctPlays(plays).map((p) => ({
    id: `again:${p.kind}:${p.source}`,
    title: p.title,
    hint: "Played before: add it to the queue again",
    icon: p.kind === "url" ? ("link" as const) : ("description" as const),
    group: "Recently played",
    run: () =>
      p.kind === "url"
        ? void addLink(p.source)
        : void act(() => api.enqueue({ file: p.source, title: p.title })),
  }));
}

/** Every voice channel and chat that can be joined. */
export function channelEntries(directory: Directory, c: Context): Entry[] {
  const here = c.state?.channel?.channel_id;
  const rooms = directory.guilds.flatMap((g) =>
    g.channels.map((ch) => ({ id: ch.id, guild: g.id, place: `${g.name} · ${ch.name}`, stage: ch.stage })),
  );
  const chats = directory.direct.map((d) => ({ id: d.id, guild: null, place: d.name, stage: false }));
  return [...rooms, ...chats]
    .filter((r) => r.id !== here)
    .map((r) => ({
      id: `join:${r.id}`,
      title: `Join ${r.place}`,
      hint: r.guild === null ? "A chat" : r.stage ? "A stage channel" : "A voice channel",
      icon: r.guild === null ? ("chat" as const) : ("graphic_eq" as const),
      group: "Channels",
      keywords: "channel voice",
      run: () => void act(() => api.join(r.id, r.guild)),
    }));
}

const LOOKS: { value: Theme; label: string }[] = [
  { value: "auto", label: "the device's" },
  { value: "light", label: "light" },
  { value: "dark", label: "dark" },
  { value: "amoled", label: "AMOLED" },
];

function playerEntries(s: State): Entry[] {
  const out: Entry[] = [];
  const player = (
    id: string,
    title: string,
    icon: IconName,
    run: () => Promise<State>,
    extra: Partial<Entry> = {},
  ) => out.push({ id, title, icon, group: "Player", run: () => void act(run), ...extra });
  if (s.status === "playing") player("pause", "Pause", "pause", api.pause, { shortcut: "play-pause" });
  if (s.status === "paused") player("resume", "Resume", "play_arrow", api.resume, { shortcut: "play-pause" });
  if (s.status === "idle" && s.queue.length > 0)
    player("play", "Play the queue", "play_arrow", api.play, { shortcut: "play-pause" });
  if (s.current || s.queue.length > 0)
    player("skip", "Skip to the next item", "skip_next", api.skip, { shortcut: "skip" });
  if (s.current)
    player("stop", "Stop playing", "stop", api.stop, { hint: "Ends the stream; the queue is kept" });
  if (s.seekable) {
    player("back", `Back ${SEEK_SECONDS} seconds`, "replay_10", () => api.seek({ delta: -SEEK_SECONDS }), {
      shortcut: "back",
    });
    player(
      "forward",
      `Forward ${SEEK_SECONDS} seconds`,
      "forward_10",
      () => api.seek({ delta: SEEK_SECONDS }),
      {
        shortcut: "forward",
      },
    );
  }
  if (s.queue.length > 0)
    player("clear", "Clear the queue", "delete", api.clear, {
      hint: `Removes the ${s.queue.length} waiting ${s.queue.length === 1 ? "item" : "items"}`,
      danger: true,
    });
  return out;
}

function channelCommands(s: State): Entry[] {
  const out: Entry[] = [
    {
      id: "channel:join",
      title: s.channel ? "Change channel…" : "Join a channel…",
      hint: "Opens the list of channels",
      icon: "group",
      group: "Channel",
      run: () => {
        channelOpen.value = true;
      },
    },
  ];
  if (s.channel)
    out.push({
      id: "channel:leave",
      title: "Leave the channel",
      hint: "The stream stops; the queue is kept",
      icon: "call_end",
      group: "Channel",
      danger: true,
      run: () => void act(api.leave),
    });
  if (!s.channel && s.resume)
    out.push({
      id: "channel:resume",
      title: `Carry on in ${s.resume.channel}`,
      hint: "Picks up the last session and its queue",
      icon: "refresh",
      group: "Channel",
      run: () => void act(api.resumeSession),
    });
  return out;
}

/** Switching the subtitles of what is playing: one key press, or any one track. */
function subtitleCommands(s: State): Entry[] {
  const shown = s.subtitles;
  if (!shown || shown.tracks.length === 0) return [];
  const ask = (track: string) => () => void act(() => api.subtitles(track));
  return [
    {
      id: "subtitles:next",
      title: nextLabel(shown),
      icon: "closed_caption",
      group: "Subtitles",
      shortcut: "subtitles",
      keywords: "captions cc switch",
      run: ask(nextTrack(shown)),
    },
    ...choices(shown)
      .filter((c) => !c.current)
      .map((c) => ({
        id: `subtitles:${c.track}`,
        title: `Subtitles: ${c.label}`,
        icon: "closed_caption" as const,
        group: "Subtitles",
        keywords: "captions cc",
        run: ask(c.track),
      })),
  ];
}

function autoplayCommand({ autoplay }: State["settings"]): Entry {
  return {
    id: "set:autoplay",
    title: autoplay ? "Autoplay: turn off" : "Autoplay: turn on",
    icon: "tune",
    group: "Stream",
    keywords: "stream settings",
    run: () => void act(() => api.settings({ autoplay: !autoplay })),
  };
}

function incognitoCommand({ incognito }: State["settings"]): Entry {
  return {
    id: "set:incognito",
    title: incognito ? "Incognito: turn off" : "Incognito: turn on",
    icon: "visibility_off",
    group: "Stream",
    keywords: "private history trace",
    run: () => void act(() => api.settings({ incognito: !incognito })),
  };
}

function qualityCommands(s: State, info: Info): Entry[] {
  const now = s.settings;
  const choices: {
    id: string;
    group: string;
    label: string;
    options: readonly (string | number)[];
    current: string | number;
    key: string;
  }[] = [
    { id: "mode", group: "Stream", label: "Mode", options: info.modes, current: now.mode, key: "mode" },
    { id: "codec", group: "Stream", label: "Codec", options: info.codecs, current: now.codec, key: "codec" },
    {
      id: "profile",
      group: "Stream",
      label: "Quality",
      options: info.profiles,
      current: now.profile,
      key: "profile",
    },
    {
      id: "resolution",
      group: "Stream",
      label: "Resolution",
      options: info.resolutions,
      current: now.resolution,
      key: "resolution",
    },
    {
      id: "fps",
      group: "Stream",
      label: "Frame rate",
      options: info.frame_rates,
      current: now.fps,
      key: "fps",
    },
  ];
  return choices.flatMap((c) =>
    c.options
      .filter((o) => o !== c.current)
      .map((o) => ({
        id: `set:${c.id}:${o}`,
        title: `${c.label}: ${String(o).replace("_", " ")}`,
        hint: `Now ${String(c.current).replace("_", " ")}`,
        icon: "tune" as const,
        group: c.group,
        keywords: `stream settings ${c.id}`,
        run: () => void act(() => api.settings({ [c.key]: o })),
      })),
  );
}

function appCommands(c: Context): Entry[] {
  const out: Entry[] = [
    {
      id: "add",
      title: "Add a link…",
      hint: "Puts the cursor in the link field",
      icon: "link",
      group: "Add",
      run: startAdding,
    },
    ...(c.info?.search ?? []).map((s) => ({
      id: `search:${s.id}`,
      title: `Search ${s.label}…`,
      hint: s.hint,
      icon: "search" as const,
      group: "Add",
      ...(s.id === c.info?.search[0]?.id ? { shortcut: "search" as const } : {}),
      run: () => startSearching("", s.id),
    })),
    ...LOOKS.filter((l) => l.value !== theme.value).map((l) => ({
      id: `theme:${l.value}`,
      title: `Use the ${l.label} look`,
      hint: `Now ${LOOKS.find((x) => x.value === theme.value)?.label ?? "the device's"}`,
      icon: "contrast" as const,
      group: "App",
      keywords: "theme dark light colour",
      run: () => setTheme(l.value),
    })),
    {
      id: "help",
      title: "Show the keyboard shortcuts",
      icon: "keyboard",
      group: "App",
      shortcut: "help",
      run: () => {
        helpOpen.value = true;
      },
    },
    { id: "logout", title: "Sign out", icon: "logout", group: "App", run: () => void logout() },
  ];
  if (c.info?.developer_tools)
    out.push({
      id: "developer",
      title: developerTools.value ? "Hide the developer tools" : "Show the developer tools",
      hint: "Statistics about the stream",
      icon: "monitoring",
      group: "App",
      run: () => setDeveloperTools(!developerTools.value),
    });
  return out;
}

/** Every command for the situation: what cannot be done now is not listed. */
export function commandEntries(c: Context): Entry[] {
  const s = c.state;
  return [
    ...(s
      ? [
          ...playerEntries(s),
          ...subtitleCommands(s),
          autoplayCommand(s.settings),
          incognitoCommand(s.settings),
        ]
      : []),
    ...appCommands(c),
    ...(s ? channelCommands(s) : []),
    ...(s && c.info ? qualityCommands(s, c.info) : []),
    ...screenEntries(c),
  ];
}
