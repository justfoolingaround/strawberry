import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { WINDOW_MIN } from "./window";

const here = import.meta.dirname;
const css = readFileSync(join(here, "tokens.generated.css"), "utf8");

type Look = "light" | "dark" | "amoled";
const roles: Record<Look, Record<string, string>> = { light: {}, dark: {}, amoled: {} };
for (const [, name, light, dark] of css.matchAll(
  /--(md-(?:sys|ext)-color-[\w-]+): light-dark\((#\w+), (#\w+)\);/g,
)) {
  if (!name || !light || !dark) continue;
  roles.light[name] = light;
  roles.dark[name] = dark;
}
roles.amoled = { ...roles.dark };
const amoled = css.slice(css.indexOf(':root[data-theme="amoled"]'));
for (const [, name, hex] of amoled
  .slice(0, amoled.indexOf("}"))
  .matchAll(/--(md-sys-color-[\w-]+): (#\w+);/g)) {
  if (name && hex) roles.amoled[name] = hex;
}

const channel = (hex: string, at: number) => parseInt(hex.slice(at, at + 2), 16);
const linear = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((at) => linear(channel(hex, at) / 255));
  return 0.2126 * (r ?? 0) + 0.7152 * (g ?? 0) + 0.0722 * (b ?? 0);
}
function contrast(a: string, b: string): number {
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** A role's colour; a role that is missing fails the test by name. */
function pick(look: Record<string, string>, name: string): string {
  const hex = look[name];
  if (hex === undefined) throw new Error(`no colour role ${name}`);
  return hex;
}

const c = (n: string) => `md-sys-color-${n}`;
const SURFACES = [
  "surface",
  "surface-container-lowest",
  "surface-container-low",
  "surface-container",
  "surface-container-high",
  "surface-container-highest",
];
const TEXT_PAIRS: [string, string][] = [
  ...["primary", "secondary", "tertiary", "error"].flatMap((n): [string, string][] => [
    [`on-${n}`, n],
    [`on-${n}-container`, `${n}-container`],
  ]),
  ["inverse-on-surface", "inverse-surface"].map(c) as [string, string],
  ...SURFACES.map((s): [string, string] => ["on-surface", s]),
  ...SURFACES.map((s): [string, string] => ["on-surface-variant", s]),
  // text the app sets in the accent colours straight on a surface
  ...SURFACES.map((s): [string, string] => ["primary", s]),
  ...SURFACES.map((s): [string, string] => ["error", s]),
].map(([a, b]) => [a.startsWith("md-") ? a : c(a), b.startsWith("md-") ? b : c(b)] as [string, string]);

describe.each(["light", "dark", "amoled"] as Look[])("colour roles, %s", (look) => {
  const r = roles[look];
  it("defines every role the app uses", () => {
    expect(Object.keys(r).length).toBeGreaterThanOrEqual(37);
  });
  it.each(TEXT_PAIRS)("text %s on %s is at least 4.5:1", (fg, bg) => {
    expect(
      contrast(pick(r, fg), pick(r, bg)),
      `${fg} ${pick(r, fg)} on ${bg} ${pick(r, bg)}`,
    ).toBeGreaterThanOrEqual(4.5);
  });
  it("keeps status colours readable as text and icons on the surface", () => {
    for (const n of ["md-ext-color-success", "md-ext-color-warning"]) {
      expect(contrast(pick(r, n), pick(r, c("surface"))), n).toBeGreaterThanOrEqual(4.5);
    }
  });
  it("keeps the outline visible (3:1) against surfaces it borders", () => {
    for (const s of ["surface", "surface-container", "surface-container-low"]) {
      expect(contrast(pick(r, c("outline")), pick(r, c(s))), s).toBeGreaterThanOrEqual(3);
    }
  });
});

describe("amoled", () => {
  const r = roles.amoled;
  it("is pure black for the surface only, with containers stepped by tone", () => {
    expect(pick(r, c("surface"))).toBe("#000000");
    expect(pick(r, c("background"))).toBe("#000000");
    const steps = SURFACES.slice(1).map((s) => luminance(pick(r, c(s))));
    expect(steps).toEqual([...steps].sort((a, b) => a - b));
    expect(new Set(steps).size).toBe(steps.length);
    for (const s of SURFACES.slice(1)) expect(pick(r, c(s))).not.toBe("#000000");
  });
  it("tints containers with very little chroma", () => {
    for (const s of SURFACES.slice(1)) {
      const hex = pick(r, c(s));
      const levels = [1, 3, 5].map((at) => channel(hex, at));
      expect(Math.max(...levels) - Math.min(...levels), s).toBeLessThanOrEqual(16);
    }
  });
});

describe("single source of tokens", () => {
  const files = readdirSync(here, { recursive: true, encoding: "utf8" }).filter(
    (f) => /\.(css|tsx?)$/.test(f) && !f.includes("generated") && !f.endsWith(".test.ts"),
  );
  it.each(files)("%s has no hard-coded colour", (f) => {
    const text = readFileSync(join(here, f), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    expect(text.match(/#[0-9a-fA-F]{3,8}\b(?![\w-])/g) ?? []).toEqual([]);
    expect(text.match(/\brgba?\(|\bhsla?\(/g) ?? []).toEqual([]);
  });
  it("sizes text only through the type scale", () => {
    for (const f of files.filter((n) => n.endsWith(".css"))) {
      const text = readFileSync(join(here, f), "utf8");
      expect(text.match(/font-size:\s*\d/g) ?? [], f).toEqual([]);
    }
  });
  it("breaks the layout at the window size class widths", () => {
    const layout = readFileSync(join(here, "layout.css"), "utf8");
    const widths = [...layout.matchAll(/@container app \(min-width: (\d+)px\)/g)].map((m) => Number(m[1]));
    expect(widths).toEqual([WINDOW_MIN.medium, WINDOW_MIN.expanded, WINDOW_MIN.large]);
  });
  it("never draws type smaller than label medium (12px), even on a phone", () => {
    const scale =
      Number(/@media \(max-width: \d+px\) \{\s*:root \{ font-size: ([\d.]+)%; \}/.exec(css)?.[1]) / 100;
    expect(scale).toBeGreaterThan(0.8);
    expect(scale).toBeLessThan(1);
    const sizes = [...css.matchAll(/--md-sys-typescale-[\w-]+-size: ([^;]+);/g)].map((m) => m[1] ?? "");
    expect(sizes).toHaveLength(14);
    const drawn = (value: string, root: number) => {
      const parts = [...value.matchAll(/([\d.]+)(rem|px)/g)].map(
        ([, n, unit]) => Number(n) * (unit === "rem" ? root : 1),
      );
      return value.startsWith("max(") ? Math.max(...parts) : Math.min(...parts);
    };
    for (const root of [16, 16 * scale])
      expect(Math.min(...sizes.map((v) => drawn(v, root))), `root ${root}`).toBe(12);
  });
  it("scales sizes with the root but keeps the touch target and hairlines in px", () => {
    const value = (name: string) => new RegExp(`--${name}: ([^;]+);`).exec(css)?.[1];
    expect([value("md-comp-target"), value("md-comp-outline"), value("md-comp-focus-ring")]).toEqual([
      "48px",
      "1px",
      "3px",
    ]);
    expect([value("md-sys-space-4"), value("md-comp-li"), value("md-sys-shape-corner-large")]).toEqual([
      "1rem",
      "3.5rem",
      "1rem",
    ]);
    expect(css.slice(css.indexOf(":root {"), css.indexOf("@media")).match(/: \d+px;/g)).toHaveLength(8);
  });
});
