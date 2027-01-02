import * as v from "valibot";
import { sentence } from "./format";
import type { Json, SettingsForm } from "./types";

/** What every setting shows: its key, a name and what it does. */
interface Common {
  name: string;
  title: string;
  description: string;
}

/** One setting of an extension, as the form shows it. */
export type Field = Common &
  (
    | { kind: "switch" }
    | { kind: "number"; min: number | null; max: number | null; whole: boolean; unit: string | null }
    | { kind: "choice"; options: string[] }
    | { kind: "text" }
    | { kind: "secret"; set: boolean }
    | { kind: "unsupported" }
  );

/** The parts of a JSON Schema property the form reads; the rest is ignored. */
const Property = v.looseObject({
  title: v.optional(v.string()),
  description: v.optional(v.string()),
  type: v.optional(v.string()),
  enum: v.optional(v.array(v.string())),
  minimum: v.optional(v.number()),
  maximum: v.optional(v.number()),
  format: v.optional(v.string()),
  unit: v.optional(v.string()),
  anyOf: v.optional(v.array(v.looseObject({ type: v.optional(v.string()) }))),
});
type Property = v.InferOutput<typeof Property>;

const Properties = v.looseObject({ properties: v.record(v.string(), v.unknown()) });

/** "ad_break_wait" → "Ad break wait": for a setting that gave no title. */
const titleOf = (name: string) => sentence(name.replace(/_/g, " "));

/** An optional value (`X | None`) is read as X; any other union is not shown. */
function plainOf(property: Property): Property | null {
  if (!property.anyOf) return property;
  const real = property.anyOf.filter((p) => p.type !== "null");
  const only = real.length === 1 ? v.safeParse(Property, real[0]) : null;
  return only?.success ? { ...only.output, ...property, anyOf: undefined, type: only.output.type } : null;
}

function fieldOf(name: string, raw: unknown, secrets: Record<string, boolean>): Field {
  const parsed = v.safeParse(Property, raw);
  const outer = parsed.success ? parsed.output : {};
  const common = { name, title: outer.title ?? titleOf(name), description: outer.description ?? "" };
  const p = parsed.success ? plainOf(parsed.output) : null;
  if (name in secrets) return { ...common, kind: "secret", set: secrets[name] === true };
  if (!p) return { ...common, kind: "unsupported" };
  if (p.enum) return { ...common, kind: "choice", options: p.enum };
  switch (p.type) {
    case "boolean":
      return { ...common, kind: "switch" };
    case "integer":
    case "number":
      return {
        ...common,
        kind: "number",
        min: p.minimum ?? null,
        max: p.maximum ?? null,
        whole: p.type === "integer",
        unit: p.unit ?? null,
      };
    case "string":
      return { ...common, kind: "text" };
    default:
      return { ...common, kind: "unsupported" };
  }
}

/** The settings in the order the extension declares them. */
export function fieldsOf(form: SettingsForm): Field[] {
  const parsed = v.safeParse(Properties, form.schema);
  if (!parsed.success) return [];
  return Object.entries(parsed.output.properties).map(([name, raw]) => fieldOf(name, raw, form.secrets));
}

/** What has been changed and not saved: a switch or choice as itself, a number or
 * text as typed, a secret as typed (null: to be cleared; empty: kept). */
export type Draft = Record<string, string | boolean | null>;

/** What a field shows: the unsaved edit, else the saved value. A secret shows only
 * what is being typed: the server never sends its value. */
export function shownValue(field: Field, form: SettingsForm, draft: Draft): string | boolean {
  const edited = draft[field.name];
  if (edited !== undefined && edited !== null) return edited;
  const saved = form.values[field.name];
  if (typeof saved === "boolean") return saved;
  return saved === null || saved === undefined ? "" : String(saved);
}

/** Text typed into a number field as a number, or what is wrong with it. */
export function readNumber(
  field: Extract<Field, { kind: "number" }>,
  text: string,
): { value: number } | { problem: string } {
  const value = Number(text.trim());
  if (text.trim() === "" || !Number.isFinite(value)) return { problem: "Enter a number" };
  if (field.whole && !Number.isInteger(value)) return { problem: "Enter a whole number" };
  if (field.min !== null && value < field.min) return { problem: `At least ${field.min}` };
  if (field.max !== null && value > field.max) return { problem: `At most ${field.max}` };
  return { value };
}

/** The values to send for what was changed, or, by field, why some cannot be. */
export function patchOf(
  fields: Field[],
  draft: Draft,
): { patch: Record<string, Json>; problems: Record<string, string> } {
  const patch: Record<string, Json> = {};
  const problems: Record<string, string> = {};
  for (const field of fields) {
    const edited = draft[field.name];
    if (edited === undefined) continue;
    if (field.kind === "number" && typeof edited === "string") {
      const read = readNumber(field, edited);
      if ("problem" in read) problems[field.name] = read.problem;
      else patch[field.name] = read.value;
    } else if (field.kind === "secret") {
      if (edited !== "") patch[field.name] = edited; // left empty: kept as it is
    } else if (field.kind !== "unsupported") {
      patch[field.name] = edited;
    }
  }
  return { patch, problems };
}

const Refusal = v.object({ problems: v.record(v.string(), v.string()) });

/** The server's reasons, by field, from a refused save (its `detail`); null when
 * the failure was not about the values. */
export function problemsOf(detail: string): Record<string, string> | null {
  try {
    const parsed = v.safeParse(Refusal, JSON.parse(detail));
    return parsed.success ? parsed.output.problems : null;
  } catch {
    return null; // not JSON: a plain message, not one about the values
  }
}
