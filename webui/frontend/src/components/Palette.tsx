import { Fragment } from "preact";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { api } from "../api";
import {
  type Context,
  channelEntries,
  commandEntries,
  type Entry,
  playedEntries,
  screenEntries,
  typedEntries,
} from "../entries";
import { type Ranked, rank } from "../fuzzy";
import { tab } from "../nav";
import { COMMAND_PREFIX, closePalette, initialText, palette, readInput } from "../palette";
import { info, reportError, state } from "../session";
import { isMac, keysOf, listKey } from "../shortcuts";
import type { Directory, Played } from "../types";
import { Icon, Modal } from "./ui";
import { useActive } from "./useActive";

/** What was played and what can be joined, fetched when the palette opens. */
function useLookups() {
  const [plays, setPlays] = useState<Played[]>([]);
  const [directory, setDirectory] = useState<Directory | null>(null);
  useEffect(() => {
    let live = true;
    api
      .history()
      .then((p) => live && setPlays(p))
      .catch((error) => {
        if (live) reportError(error);
      });
    api
      .directory()
      .then((d) => live && setDirectory(d))
      .catch((error) => {
        if (live) reportError(error);
      });
    return () => {
      live = false;
    };
  }, []);
  return { plays, directory };
}

const MAX_SHOWN = 40;
const RECENT_SHOWN = 6;
const CHANNELS_SHOWN = 5;

function words(e: Entry): string {
  return `${e.title} ${e.keywords ?? ""} ${e.group}`;
}

/** The rows for what is typed, in order, each with the letters to highlight. */
function rows(text: string, c: Context, plays: Played[], directory: Directory | null): Ranked<Entry>[] {
  const { mode, query } = readInput(text);
  if (mode === "command") return rank(commandEntries(c), query, words).slice(0, MAX_SHOWN);
  const places = [
    ...screenEntries(c),
    ...playedEntries(plays),
    ...(directory ? channelEntries(directory, c) : []),
  ];
  const typed = typedEntries(query, c).map((item) => ({
    item,
    match: { score: Number.POSITIVE_INFINITY, indexes: [] as number[] },
  }));
  if (query) return [...typed, ...rank(places, query, words)].slice(0, MAX_SHOWN);
  const screens = screenEntries(c);
  const recent = playedEntries(plays).slice(0, RECENT_SHOWN);
  const channels = directory ? channelEntries(directory, c).slice(0, CHANNELS_SHOWN) : [];
  return [...screens, ...recent, ...channels].map((item) => ({ item, match: { score: 0, indexes: [] } }));
}

/** The title cut into runs of matched and unmatched letters, each keyed by where it starts. */
function runsOf(title: string, indexes: number[]): { at: number; text: string; lit: boolean }[] {
  const lit = new Set(indexes);
  const runs: { at: number; text: string; lit: boolean }[] = [];
  [...title].forEach((ch, at) => {
    const last = runs[runs.length - 1];
    if (last && last.lit === lit.has(at)) last.text += ch;
    else runs.push({ at, text: ch, lit: lit.has(at) });
  });
  return runs;
}

function Title({ entry, indexes }: { entry: Entry; indexes: number[] }) {
  return (
    <span class="md-body-large palette-title">
      {runsOf(entry.title, indexes).map((r) =>
        r.lit ? <mark key={r.at}>{r.text}</mark> : <span key={r.at}>{r.text}</span>,
      )}
    </span>
  );
}

function Keys({ entry }: { entry: Entry }) {
  if (!entry.shortcut) return null;
  return (
    <span class="keys">
      {keysOf(entry.shortcut, isMac()).map((k) => (
        <kbd key={k}>{k}</kbd>
      ))}
    </span>
  );
}

/** The two palettes: Ctrl+P to go somewhere, Ctrl+Shift+P (or `>`) to do something. */
export function Palette() {
  const mode = palette.value;
  const open = mode !== null;
  return (
    <Modal open={open} onClose={closePalette} className="palette" label="Command palette">
      {mode && <PaletteBody mode={mode} />}
    </Modal>
  );
}

function PaletteBody(props: { mode: "go" | "command" }) {
  const { plays, directory } = useLookups();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(initialText(props.mode));
  const [current, server, screen] = [state.value, info.value, tab.value];
  const shown = useMemo(
    () => rows(text, { state: current, info: server, tab: screen }, plays, directory),
    [text, current, server, screen, plays, directory],
  );
  const list = useActive(shown.length, text);
  const { mode } = readInput(text);

  useEffect(() => {
    input.current?.focus();
    const end = input.current?.value.length ?? 0;
    input.current?.setSelectionRange(end, end);
  }, []);

  function run(entry: Entry) {
    closePalette();
    window.setTimeout(entry.run, 0);
  }
  const onKey = (e: KeyboardEvent) => {
    if (!listKey(e)) return;
    if (list.move(e.key)) return e.preventDefault();
    if (e.key === "Enter") {
      e.preventDefault();
      const chosen = shown[list.active];
      if (chosen) run(chosen.item);
    } else if (e.key === "Tab") {
      e.preventDefault();
      setText(mode === "go" ? COMMAND_PREFIX : "");
    }
  };

  let lastGroup = "";
  return (
    <div class="palette-box">
      <div class="palette-field">
        <Icon name={mode === "command" ? "terminal" : "search"} class="palette-icon" />
        <input
          ref={input}
          type="text"
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-list"
          aria-activedescendant={shown.length ? `palette-${list.active}` : undefined}
          aria-label={mode === "command" ? "Run a command" : "Go to, or add a link"}
          autoComplete="off"
          spellcheck={false}
          placeholder={mode === "command" ? "Type a command" : "Go to a screen, a channel, or paste a link"}
          value={text}
          onInput={(e) => setText(e.currentTarget.value)}
          onKeyDown={onKey}
        />
      </div>
      <div
        id="palette-list"
        class="palette-list"
        role="listbox"
        aria-label={mode === "command" ? "Commands" : "Places"}
      >
        {shown.map(({ item, match }, i) => {
          const heading = item.group !== lastGroup ? item.group : null;
          lastGroup = item.group;
          return (
            <Fragment key={item.id}>
              {heading && (
                <p class="palette-group md-label-medium" role="presentation">
                  {heading}
                </p>
              )}
              <div
                id={`palette-${i}`}
                role="option"
                aria-selected={i === list.active}
                tabIndex={-1}
                class={`palette-row${i === list.active ? " active" : ""}${item.danger ? " danger" : ""}`}
                onMouseMove={() => list.setActive(i)}
                onClick={() => run(item)}
                onKeyDown={(e) => e.key === "Enter" && run(item)}
              >
                <Icon name={item.icon} class="palette-row-icon" />
                <span class="li-text">
                  <Title entry={item} indexes={match.indexes} />
                  {item.hint && <span class="li-supporting md-body-small">{item.hint}</span>}
                </span>
                <Keys entry={item} />
              </div>
            </Fragment>
          );
        })}
        {shown.length === 0 && (
          <p class="palette-empty md-body-medium" role="presentation">
            {mode === "command"
              ? "No command matches."
              : "Nothing matches. Paste a link to add it, or press Tab for commands."}
          </p>
        )}
      </div>
      <p class="palette-foot md-label-small">
        <span>
          <kbd>↑</kbd> <kbd>↓</kbd> move
        </span>
        <span>
          <kbd>Enter</kbd> {mode === "command" ? "run" : "open"}
        </span>
        <span>
          <kbd>Tab</kbd> {mode === "command" ? "go to" : "commands"}
        </span>
        <span>
          <kbd>Esc</kbd> close
        </span>
      </p>
    </div>
  );
}
