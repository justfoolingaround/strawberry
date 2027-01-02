import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/** The frontend's import contracts, the counterpart of the backend's import-linter:
 *
 *   components  →  state  →  pure
 *
 * "pure" modules are plain functions and types: they import nothing from the
 * stateful modules or the components, so they can be tested without a page.
 * The stateless widgets in components/ui import nothing of the app at all. */
const root = dirname(fileURLToPath(import.meta.url));

const PURE = [
  "types",
  "time",
  "format",
  "link",
  "selection",
  "search",
  "channels",
  "stats",
  "history",
  "base",
  "describe",
  "settings",
  "fuzzy",
  "shortcuts",
  "subtitles",
  "extensionSettings",
  "diagnostics",
];
const STATE = [
  "api",
  "addLink",
  "artwork",
  "deviceSurvey",
  "entries",
  "mediasession",
  "nav",
  "palette",
  "searching",
  "session",
  "storage",
  "theme",
  "toasts",
  "usePolling",
  "keyboard",
  "window",
  "ws",
];

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name);
    if (e.isDirectory()) return sources(path);
    return /\.tsx?$/.test(e.name) && !/\.(test|generated)\./.test(e.name) ? [path] : [];
  });
}

/** Where each import in `file` points, as a path under src without the extension. */
function importsOf(file: string): string[] {
  const text = readFileSync(file, "utf8");
  const found = [...text.matchAll(/from "(\.[^"]*)"/g)].map((m) => m[1] ?? "");
  return found.map((spec) => relative(root, resolve(dirname(file), spec)).replace(/\.tsx?$/, ""));
}

const layerOf = (module: string): "pure" | "state" | "ui" | "components" | "other" => {
  if (PURE.includes(module)) return "pure";
  if (STATE.includes(module)) return "state";
  if (module.startsWith("components/ui")) return "ui";
  if (module.startsWith("components/")) return "components";
  return "other";
};

const files = sources(root).map((f) => ({ module: relative(root, f).replace(/\.tsx?$/, ""), file: f }));

describe("the frontend's layers", () => {
  it("know every module", () => {
    const unplaced = files.map((f) => f.module).filter((m) => layerOf(m) === "other" && m !== "main");
    expect(unplaced, "add new modules to a layer in layers.test.ts").toEqual([]);
  });

  it.each([
    ["pure", ["pure"]],
    ["state", ["pure", "state"]],
    ["ui", ["ui"]],
  ] as const)("%s modules import only from %j", (layer, allowed) => {
    const breaks = files
      .filter((f) => layerOf(f.module) === layer)
      .flatMap((f) =>
        importsOf(f.file)
          .filter((target) => !target.includes("generated"))
          .filter((target) => !(allowed as readonly string[]).includes(layerOf(target)))
          .map((target) => `${f.module} → ${target}`),
      );
    expect(breaks).toEqual([]);
  });

  it("reach the widgets only through components/ui, never a file inside it", () => {
    const breaks = files
      .filter((f) => layerOf(f.module) === "components")
      .flatMap((f) => importsOf(f.file).map((target) => ({ from: f.module, target })))
      .filter(({ target }) => target.startsWith("components/ui/"))
      .map(({ from, target }) => `${from} → ${target}`);
    expect(breaks).toEqual([]);
  });
});
