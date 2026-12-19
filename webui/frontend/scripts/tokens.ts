/**
 * The design tokens: one place, generated into `src/tokens.generated.css` (and
 * the page colours in `src/theme-colors.generated.ts`). Nothing else in the app
 * writes a colour, a type size, a corner radius, a duration or an elevation.
 *
 * Colour is Material 3's: a tonal palette made with HCT (material-color-
 * utilities) from one seed, read out as the `--md-sys-color-*` roles for light
 * and dark, plus an AMOLED variant of dark whose `surface` is #000 and whose
 * containers step up from it in near-black, primary-tinted tones.
 *
 * Run: `npm run tokens`.
 */
import { writeFileSync } from "node:fs";
import {
  Blend,
  Hct,
  MaterialDynamicColors,
  SchemeVibrant,
  TonalPalette,
  argbFromHex,
  hexFromArgb,
} from "@material/material-color-utilities";

/** The accent. Change this and regenerate: every role follows. */
export const SEED = "#e5365a";

// -- colour ------------------------------------------------------------------

const ROLES = [
  "primary", "onPrimary", "primaryContainer", "onPrimaryContainer",
  "secondary", "onSecondary", "secondaryContainer", "onSecondaryContainer",
  "tertiary", "onTertiary", "tertiaryContainer", "onTertiaryContainer",
  "error", "onError", "errorContainer", "onErrorContainer",
  "background", "onBackground",
  "surface", "onSurface", "surfaceVariant", "onSurfaceVariant",
  "surfaceDim", "surfaceBright",
  "surfaceContainerLowest", "surfaceContainerLow", "surfaceContainer",
  "surfaceContainerHigh", "surfaceContainerHighest",
  "surfaceTint", "outline", "outlineVariant", "shadow", "scrim",
  "inverseSurface", "inverseOnSurface", "inversePrimary",
] as const;
type Role = (typeof ROLES)[number];
type Palette = Record<Role, string>;

const kebab = (s: string) => s.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());
const seed = Hct.fromInt(argbFromHex(SEED));
const dyn = new MaterialDynamicColors();

function scheme(dark: boolean): Palette {
  const s = new SchemeVibrant(seed, dark, 0);
  const out = {} as Palette;
  for (const role of ROLES) {
    const color = (dyn as unknown as Record<Role, () => { getArgb(s: SchemeVibrant): number }>)[role]();
    out[role] = hexFromArgb(color.getArgb(s));
  }
  return out;
}

const light = scheme(false);
const dark = scheme(true);

/** Dark, with true black as the surface. The containers climb from it in
 * tones of the primary hue at chroma <= 4: they read as near-black, and lift
 * a card off the page by tone alone (no borders). */
function amoled(): Partial<Palette> {
  const tint = TonalPalette.fromHueAndChroma(seed.hue, 4);
  const at = (tone: number) => hexFromArgb(tint.tone(tone));
  return {
    surface: "#000000",
    background: "#000000",
    surfaceDim: "#000000",
    surfaceBright: at(18),
    surfaceContainerLowest: at(3),
    surfaceContainerLow: at(7),
    surfaceContainer: at(10),
    surfaceContainerHigh: at(13),
    surfaceContainerHighest: at(16),
    surfaceVariant: at(16),
  };
}
const amoledOverrides = amoled();

/** A semantic colour, pulled towards the accent so a green or an amber does not
 * fight a red primary. Roles follow the same tone recipe as M3's own. */
function semantic(name: string, source: string): Record<string, [string, string]> {
  const harmonized = Blend.harmonize(argbFromHex(source), seed.toInt());
  const p = TonalPalette.fromInt(harmonized);
  const pick = (lightTone: number, darkTone: number): [string, string] => [
    hexFromArgb(p.tone(lightTone)),
    hexFromArgb(p.tone(darkTone)),
  ];
  return {
    [name]: pick(40, 80),
    [`on-${name}`]: pick(100, 20),
    [`${name}-container`]: pick(90, 30),
    [`on-${name}-container`]: pick(10, 90),
  };
}
const extended = { ...semantic("success", "#2e9d4f"), ...semantic("warning", "#c98a00") };

function colorCss(): string {
  const lines: string[] = [];
  for (const role of ROLES)
    lines.push(`  --md-sys-color-${kebab(role)}: light-dark(${light[role]}, ${dark[role]});`);
  for (const [name, [l, d]] of Object.entries(extended))
    lines.push(`  --md-ext-color-${name}: light-dark(${l}, ${d});`);
  return lines.join("\n");
}

function amoledCss(): string {
  return Object.entries(amoledOverrides)
    .map(([role, hex]) => `  --md-sys-color-${kebab(role)}: ${hex};`)
    .join("\n");
}

// -- type --------------------------------------------------------------------

/** Material 3 type scale: [role, size px, line px, weight, tracking px]. Label
 * small (11px) is left out on purpose: nothing in the app is smaller than
 * label medium (12px). */
const TYPE: [string, number, number, number, number][] = [
  ["display-large", 57, 64, 400, -0.25],
  ["display-medium", 45, 52, 400, 0],
  ["display-small", 36, 44, 400, 0],
  ["headline-large", 32, 40, 400, 0],
  ["headline-medium", 28, 36, 400, 0],
  ["headline-small", 24, 32, 400, 0],
  ["title-large", 22, 28, 400, 0],
  ["title-medium", 16, 24, 500, 0.15],
  ["title-small", 14, 20, 500, 0.1],
  ["body-large", 16, 24, 400, 0.5],
  ["body-medium", 14, 20, 400, 0.25],
  ["body-small", 12, 16, 400, 0.4],
  ["label-large", 14, 20, 500, 0.1],
  ["label-medium", 12, 16, 500, 0.5],
];

function typeCss(): string {
  const vars: string[] = [];
  const classes: string[] = [];
  for (const [role, size, line, weight, track] of TYPE) {
    const p = `--md-sys-typescale-${role}`;
    vars.push(
      `  ${p}-size: ${size / 16}rem;`,
      `  ${p}-line-height: ${line / 16}rem;`,
      `  ${p}-weight: ${weight};`,
      `  ${p}-tracking: ${track / 16}rem;`,
    );
    classes.push(
      `.md-${role} { font-family: var(--md-ref-typeface-brand); font-size: var(${p}-size); line-height: var(${p}-line-height); font-weight: var(${p}-weight); letter-spacing: var(${p}-tracking); }`,
    );
  }
  return vars.join("\n") + "\n}\n" + classes.join("\n") + "\n:root {";
}

// -- shape -------------------------------------------------------------------

const SHAPE: [string, string][] = [
  ["none", "0"], ["extra-small", "4px"], ["small", "8px"], ["medium", "12px"],
  ["large", "16px"], ["large-increased", "20px"], ["extra-large", "28px"],
  ["extra-large-increased", "32px"], ["extra-extra-large", "48px"], ["full", "9999px"],
];

// -- elevation ---------------------------------------------------------------

/** Shadows are only for what floats: a FAB, a menu, a sheet. Everything else is
 * lifted by tone. */
const ELEVATION = [
  "none",
  "0 1px 2px color-mix(in srgb, var(--md-sys-color-shadow) 30%, transparent), 0 1px 3px 1px color-mix(in srgb, var(--md-sys-color-shadow) 15%, transparent)",
  "0 1px 2px color-mix(in srgb, var(--md-sys-color-shadow) 30%, transparent), 0 2px 6px 2px color-mix(in srgb, var(--md-sys-color-shadow) 15%, transparent)",
  "0 1px 3px color-mix(in srgb, var(--md-sys-color-shadow) 30%, transparent), 0 4px 8px 3px color-mix(in srgb, var(--md-sys-color-shadow) 15%, transparent)",
  "0 2px 3px color-mix(in srgb, var(--md-sys-color-shadow) 30%, transparent), 0 6px 10px 4px color-mix(in srgb, var(--md-sys-color-shadow) 15%, transparent)",
  "0 4px 4px color-mix(in srgb, var(--md-sys-color-shadow) 30%, transparent), 0 8px 12px 6px color-mix(in srgb, var(--md-sys-color-shadow) 15%, transparent)",
];

// -- motion ------------------------------------------------------------------

/** M3 Expressive motion scheme: [name, stiffness, damping ratio]. Spatial
 * springs move things (position, size, shape) and may overshoot a little;
 * effects springs change colour and opacity and never do. */
const SPRINGS: [string, number, number][] = [
  ["fast-spatial", 800, 0.6],
  ["default-spatial", 380, 0.8],
  ["slow-spatial", 200, 0.8],
  ["fast-effects", 3800, 1],
  ["default-effects", 1600, 1],
  ["slow-effects", 800, 1],
];

/** Position of a unit-mass damped spring released from 0 towards 1, at time t. */
export function springAt(stiffness: number, damping: number, t: number): number {
  const w0 = Math.sqrt(stiffness);
  if (damping >= 1) return 1 - Math.exp(-w0 * t) * (1 + w0 * t);
  const wd = w0 * Math.sqrt(1 - damping * damping);
  const decay = Math.exp(-damping * w0 * t);
  return 1 - decay * (Math.cos(wd * t) + ((damping * w0) / wd) * Math.sin(wd * t));
}

/** How long until the spring stays within 0.2% of its target. */
export function settleSeconds(stiffness: number, damping: number): number {
  let settled = 0;
  for (let t = 0; t < 4; t += 0.005)
    if (Math.abs(1 - springAt(stiffness, damping, t)) > 0.002) settled = t;
  return settled + 0.005;
}

/** A spring as a CSS `linear()` easing over its settle time. */
export function springEasing(stiffness: number, damping: number, points = 40): { easing: string; ms: number } {
  const T = settleSeconds(stiffness, damping);
  const samples: string[] = [];
  for (let i = 0; i <= points; i++) {
    const v = i === points ? 1 : springAt(stiffness, damping, (T * i) / points);
    samples.push(String(Math.round(v * 10000) / 10000));
  }
  return { easing: `linear(${samples.join(", ")})`, ms: Math.round(T * 1000) };
}

function motionCss(): string {
  const out: string[] = [];
  for (const [name, k, z] of SPRINGS) {
    const { easing, ms } = springEasing(k, z);
    out.push(`  --md-sys-motion-spring-${name}: ${easing};`, `  --md-sys-motion-spring-${name}-duration: ${ms}ms;`);
  }
  out.push(
    "  --md-sys-motion-easing-standard: cubic-bezier(0.2, 0, 0, 1);",
    "  --md-sys-motion-easing-emphasized-decelerate: cubic-bezier(0.05, 0.7, 0.1, 1);",
    "  --md-sys-motion-easing-emphasized-accelerate: cubic-bezier(0.3, 0, 0.8, 0.15);",
  );
  return out.join("\n");
}

function reducedMotionCss(): string {
  const out: string[] = [];
  for (const [name] of SPRINGS)
    out.push(`    --md-sys-motion-spring-${name}: linear(0, 1);`, `    --md-sys-motion-spring-${name}-duration: 1ms;`);
  return out.join("\n");
}

// -- the rest: state layers, spacing, component sizes -------------------------

const SPACE = [0, 4, 8, 12, 16, 20, 24, 32, 40, 48, 56, 64, 72];

const COMPONENT = `
  --md-comp-target: 48px;
  --md-comp-icon: 24px;
  --md-comp-icon-small: 18px;
  --md-comp-thumb: 56px;
  --md-comp-top-bar: 64px;
  --md-comp-nav-bar: 80px;
  --md-comp-rail: 80px;
  --md-comp-fab: 56px;
  --md-comp-button: 40px;
  --md-comp-field: 56px;
  --md-comp-chip: 32px;
  --md-comp-switch-w: 52px;
  --md-comp-switch-h: 32px;
  --md-comp-switch-handle: 24px;
  --md-comp-switch-handle-on: 24px;
  --md-comp-switch-handle-pressed: 28px;
  --md-comp-seg: 40px;
  --md-comp-play: 80px;
  --md-comp-transport: 56px;
  --md-comp-mini: 72px;
  --md-comp-peek: 80px;
  --md-comp-slider-track: 16px;
  --md-comp-slider-handle: 4px;
  --md-comp-slider-handle-h: 44px;
  --md-comp-slider-gap: 6px;
  --md-comp-wave-length: 40px;
  --md-comp-wave-amp: 3px;
  --md-comp-snack-max: 600px;
  --md-comp-menu-w: 280px;
  --md-comp-sheet-side: 400px;
  --md-comp-pane-side: 440px;
  --md-comp-content-max: 1040px;
  --md-comp-progress: 4px;
  --md-comp-outline: 1px;
  --md-comp-outline-focus: 2px;
  --md-comp-focus-ring: 3px;
  --md-comp-icon-btn: 40px;
  --md-comp-icon-btn-large: 56px;
  --md-comp-transport: 48px;
  --md-comp-transport-large: 56px;
  --md-comp-hero-icon: 96px;
  --md-comp-hero-max: 360px;
  --md-comp-hero-max-large: 440px;
  --md-comp-empty: 72px;
  --md-comp-empty-icon: 36px;
  --md-comp-play-icon: 36px;
  --md-comp-loading: 48px;
  --md-comp-loading-small: 20px;
  --md-comp-li: 56px;
  --md-comp-wave-stroke: 8px;
  --md-comp-switch-handle-off: 16px;
  --md-comp-grip-w: 32px;
  --md-comp-grip-h: 4px;
  --md-comp-avatar: 40px;
  --md-comp-dialog-max: 560px;
  --md-comp-sheet-max: 640px;
  --md-comp-login-max: 400px;
  --md-comp-menu-max-h: 280px;
  --md-comp-field-gap: 4px;
  --md-comp-queue-pane: 440px;
`;

// -- assemble ----------------------------------------------------------------

const css = `/* GENERATED by scripts/tokens.ts: do not edit. Seed ${SEED}. */
:root {
  color-scheme: light dark;
${colorCss()}

  --md-ref-typeface-brand: "Roboto Flex Variable", Roboto, system-ui, -apple-system, "Segoe UI", sans-serif;
${typeCss()}

${SHAPE.map(([n, v]) => `  --md-sys-shape-corner-${n}: ${v};`).join("\n")}

${ELEVATION.map((v, i) => `  --md-sys-elevation-${i}: ${v};`).join("\n")}

  --md-sys-state-hover: 0.08;
  --md-sys-state-focus: 0.1;
  --md-sys-state-pressed: 0.1;
  --md-sys-state-dragged: 0.16;
  --md-sys-state-disabled-content: 0.38;
  --md-sys-state-disabled-container: 0.12;

${motionCss()}

${SPACE.map((v, i) => `  --md-sys-space-${i}: ${v}px;`).join("\n")}
${COMPONENT}}

:root[data-theme="light"] { color-scheme: light; }
:root[data-theme="dark"] { color-scheme: dark; }
:root[data-theme="amoled"] {
  color-scheme: dark;
${amoledCss()}
}

@media (prefers-reduced-motion: reduce) {
  :root {
${reducedMotionCss()}
  }
}
`;
writeFileSync(new URL("../src/tokens.generated.css", import.meta.url), css);

const colors = {
  light: light.surface,
  dark: dark.surface,
  amoled: amoledOverrides.surface as string,
};
writeFileSync(
  new URL("../src/theme-colors.generated.ts", import.meta.url),
  `// GENERATED by scripts/tokens.ts: do not edit.\n/** The page's own surface colour in each look: the browser bar matches it. */\nexport const THEME_COLOR = ${JSON.stringify(colors, null, 2)} as const;\n`,
);
console.log(`tokens: seed ${SEED}, hue ${seed.hue.toFixed(0)}, ${ROLES.length} roles x 3 looks`);
