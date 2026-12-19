import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { WINDOW_MIN } from "./window";

const here = import.meta.dirname;
const css = readFileSync(join(here, "tokens.generated.css"), "utf8");

type Look = "light" | "dark" | "amoled";
const roles: Record<Look, Record<string, string>> = { light: {}, dark: {}, amoled: {} };
for (const m of css.matchAll(/--(md-(?:sys|ext)-color-[\w-]+): light-dark\((#\w+), (#\w+)\);/g)) {
  roles.light[m[1]] = m[2];
  roles.dark[m[1]] = m[3];
}
roles.amoled = { ...roles.dark };
const amoled = css.slice(css.indexOf(':root[data-theme="amoled"]'));
for (const m of amoled.slice(0, amoled.indexOf("}")).matchAll(/--(md-sys-color-[\w-]+): (#\w+);/g)) roles.amoled[m[1]] = m[2];

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const c = (n: string) => `md-sys-color-${n}`;
const SURFACES = ["surface", "surface-container-lowest", "surface-container-low", "surface-container", "surface-container-high", "surface-container-highest"];
const TEXT_PAIRS: [string, string][] = [
  ...["primary", "secondary", "tertiary", "error"].flatMap((n): [string, string][] => [
    [`on-${n}`, n], [`on-${n}-container`, `${n}-container`],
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
    expect(contrast(r[fg], r[bg]), `${fg} ${r[fg]} on ${bg} ${r[bg]}`).toBeGreaterThanOrEqual(4.5);
  });
  it("keeps status colours readable as text and icons on the surface", () => {
    for (const n of ["md-ext-color-success", "md-ext-color-warning"]) {
      expect(contrast(r[n], r[c("surface")]), n).toBeGreaterThanOrEqual(4.5);
    }
  });
  it("keeps the outline visible (3:1) against surfaces it borders", () => {
    for (const s of ["surface", "surface-container", "surface-container-low"]) {
      expect(contrast(r[c("outline")], r[c(s)]), s).toBeGreaterThanOrEqual(3);
    }
  });
});

describe("amoled", () => {
  const r = roles.amoled;
  it("is pure black for the surface only, with containers stepped by tone", () => {
    expect(r[c("surface")]).toBe("#000000");
    expect(r[c("background")]).toBe("#000000");
    const steps = SURFACES.slice(1).map((s) => luminance(r[c(s)]));
    expect(steps).toEqual([...steps].sort((a, b) => a - b));
    expect(new Set(steps).size).toBe(steps.length);
    for (const s of SURFACES.slice(1)) expect(r[c(s)]).not.toBe("#000000");
  });
  it("tints containers with very little chroma", () => {
    for (const s of SURFACES.slice(1)) {
      const hex = r[c(s)];
      const [R, G, B] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
      expect(Math.max(R, G, B) - Math.min(R, G, B), s).toBeLessThanOrEqual(16);
    }
  });
});

describe("single source of tokens", () => {
  const files = readdirSync(here, { recursive: true, encoding: "utf8" })
    .filter((f) => /\.(css|tsx?)$/.test(f) && !f.includes("generated") && !f.endsWith(".test.ts"));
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
  it("never sets type smaller than label medium (12px)", () => {
    const sizes = [...css.matchAll(/--md-sys-typescale-[\w-]+-size: (\d+)px/g)].map((m) => Number(m[1]));
    expect(Math.min(...sizes)).toBeGreaterThanOrEqual(12);
  });
});
