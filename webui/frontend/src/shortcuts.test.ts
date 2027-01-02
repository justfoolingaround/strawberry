import { describe, expect, it } from "vitest";
import { type KeyPress, keysOf, listKey, SHORTCUTS, shortcutFor } from "./shortcuts";

const press = (key: string, more: Partial<KeyPress> = {}): KeyPress => ({
  key,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  altKey: false,
  focusBusy: false,
  modalOpen: false,
  ...more,
});

describe("the palettes", () => {
  it("opens the go palette on Ctrl+P or Command+P, whatever has the focus", () => {
    expect(shortcutFor(press("p", { ctrlKey: true }))).toBe("go-palette");
    expect(shortcutFor(press("p", { metaKey: true }))).toBe("go-palette");
    expect(shortcutFor(press("p", { ctrlKey: true, focusBusy: true, modalOpen: true }))).toBe("go-palette");
  });

  it("opens the command palette on Ctrl+Shift+P, in either case of letter, and on F1", () => {
    expect(shortcutFor(press("P", { ctrlKey: true, shiftKey: true }))).toBe("command-palette");
    expect(shortcutFor(press("p", { ctrlKey: true, shiftKey: true }))).toBe("command-palette");
    expect(shortcutFor(press("F1"))).toBe("command-palette");
  });

  it("leaves Alt+Ctrl+P alone", () => {
    expect(shortcutFor(press("p", { ctrlKey: true, altKey: true }))).toBeNull();
  });
});

describe("the single keys", () => {
  it.each([
    ["/", "search"],
    ["?", "help"],
    [" ", "play-pause"],
    ["n", "skip"],
    ["N", "skip"],
    ["c", "subtitles"],
    ["C", "subtitles"],
    ["ArrowLeft", "back"],
    ["ArrowRight", "forward"],
  ] as const)("%j is %s", (key, shortcut) => {
    expect(shortcutFor(press(key, key === "?" || key === "N" ? { shiftKey: key === "?" } : {}))).toBe(
      shortcut,
    );
  });

  it("is left alone while typing, on a button or slider, or with a dialog open", () => {
    expect(shortcutFor(press(" ", { focusBusy: true }))).toBeNull();
    expect(shortcutFor(press("/", { modalOpen: true }))).toBeNull();
  });

  it("is left alone with Ctrl, Command or Alt held, so the browser's own keys work", () => {
    expect(shortcutFor(press("n", { ctrlKey: true }))).toBeNull();
    expect(shortcutFor(press("ArrowLeft", { altKey: true }))).toBeNull();
    expect(shortcutFor(press("n", { metaKey: true }))).toBeNull();
  });

  it("takes the letters only without Shift", () => {
    expect(shortcutFor(press("c", { shiftKey: true }))).toBeNull();
    expect(shortcutFor(press("n", { shiftKey: true }))).toBeNull();
  });

  it("knows no other keys", () => {
    expect(shortcutFor(press("x"))).toBeNull();
    expect(shortcutFor(press("Enter"))).toBeNull();
  });
});

describe("how they are written", () => {
  it("writes Ctrl and Shift for a PC and their symbols for a Mac", () => {
    expect(keysOf("command-palette", false)).toEqual(["Ctrl", "Shift", "P"]);
    expect(keysOf("command-palette", true)).toEqual(["⌘", "⇧", "P"]);
    expect(keysOf("search", false)).toEqual(["/"]);
  });

  it("lists every shortcut once, each described", () => {
    const ids = SHORTCUTS.map((s) => s.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(SHORTCUTS.every((s) => s.does.length > 0 && s.keys.length > 0)).toBe(true);
  });
});

it("preserves editing keys and composition while navigating results", () => {
  const key = (name: string, extra: Partial<KeyboardEvent> = {}) =>
    listKey({ ...press(name), repeat: false, isComposing: false, ...extra });
  for (const name of ["Home", "End", "ArrowLeft", "ArrowRight", " "]) expect(key(name)).toBe(false);
  for (const name of ["ArrowUp", "ArrowDown", "Tab", "Enter"]) expect(key(name)).toBe(true);
  for (const modifier of ["ctrlKey", "metaKey", "altKey", "isComposing", "repeat"])
    expect(key("Enter", { [modifier]: true })).toBe(false);
  expect(key("Enter", { shiftKey: true })).toBe(true);
  expect(key("ArrowUp", { shiftKey: true })).toBe(false);
});
