import { readFileSync } from "node:fs";
import * as v from "valibot";
import { describe, expect, it } from "vitest";
import { type Field, fieldsOf, patchOf, problemsOf, readNumber, shownValue } from "./extensionSettings";
import { type SettingsForm, SettingsFormSchema } from "./types";

/** The test extension's settings as the server sends them: a bounded whole number,
 * a choice, and a secret that is set. */
const toy: SettingsForm = v.parse(
  SettingsFormSchema,
  JSON.parse(readFileSync(new URL("./fixtures/extension-settings.json", import.meta.url), "utf8")),
);

const form = (properties: Record<string, unknown>, values = {}, secrets = {}): SettingsForm => ({
  schema: { type: "object", properties } as SettingsForm["schema"],
  values,
  secrets,
});

const only = (f: SettingsForm): Field => {
  const [field] = fieldsOf(f);
  if (!field) throw new Error("no field");
  return field;
};

describe("reading an extension's schema", () => {
  it("lists the settings in their order with what each is", () => {
    expect(fieldsOf(toy)).toEqual([
      {
        name: "delay",
        title: "Delay",
        description: "",
        kind: "number",
        min: 1,
        max: 4,
        whole: true,
        unit: null,
      },
      { name: "mood", title: "Mood", description: "", kind: "choice", options: ["calm", "loud"] },
      { name: "key", title: "Key", description: "", kind: "secret", set: true },
    ]);
  });

  it("reads switches, text, units, and makes a title from the key when there is none", () => {
    expect(only(form({ cut_ads: { type: "boolean" } }))).toMatchObject({ kind: "switch", title: "Cut ads" });
    expect(only(form({ name: { type: "string", title: "Name" } }))).toMatchObject({ kind: "text" });
    expect(only(form({ wait: { type: "number", unit: "seconds" } }))).toMatchObject({
      kind: "number",
      whole: false,
      unit: "seconds",
      min: null,
    });
  });

  it("reads an optional value as its type, and shows what it cannot edit as such", () => {
    const optional = { anyOf: [{ type: "integer" }, { type: "null" }], title: "Port" };
    expect(only(form({ port: optional }))).toMatchObject({ kind: "number", title: "Port" });
    const either = { anyOf: [{ type: "integer" }, { type: "string" }] };
    expect(only(form({ odd: either })).kind).toBe("unsupported");
    expect(only(form({ list: { type: "array" } })).kind).toBe("unsupported");
    expect(fieldsOf(form({}))).toEqual([]);
  });

  it("knows a secret that is not set from one that is", () => {
    const unset = form({ key: { type: "string" } }, {}, { key: false });
    expect(only(unset)).toMatchObject({ kind: "secret", set: false });
  });
});

describe("what a field shows", () => {
  const [delay, mood, key] = fieldsOf(toy) as [Field, Field, Field];

  it("is the saved value until it is edited", () => {
    expect(shownValue(delay, toy, {})).toBe("3");
    expect(shownValue(delay, toy, { delay: "4" })).toBe("4");
    expect(shownValue(mood, toy, {})).toBe("calm");
  });

  it("never shows a secret, only what is being typed", () => {
    expect(shownValue(key, toy, {})).toBe("");
    expect(shownValue(key, toy, { key: "abc" })).toBe("abc");
  });
});

describe("saving", () => {
  const fields = fieldsOf(toy);
  const delay = fields[0] as Extract<Field, { kind: "number" }>;

  it("sends only what was changed, numbers as numbers", () => {
    expect(patchOf(fields, { delay: "4", mood: "loud" })).toStrictEqual({
      patch: { delay: 4, mood: "loud" },
      problems: {},
    });
    expect(patchOf(fields, {})).toStrictEqual({ patch: {}, problems: {} });
  });

  it("keeps a secret left empty, sends one typed, and clears one on purpose", () => {
    expect(patchOf(fields, { key: "" }).patch).toEqual({});
    expect(patchOf(fields, { key: "s3cret" }).patch).toEqual({ key: "s3cret" });
    expect(patchOf(fields, { key: null }).patch).toEqual({ key: null });
  });

  it("refuses a number that is not one, not whole, or out of bounds, saying why", () => {
    expect(readNumber(delay, "")).toEqual({ problem: "Enter a number" });
    expect(readNumber(delay, "two")).toEqual({ problem: "Enter a number" });
    expect(readNumber(delay, "2.5")).toEqual({ problem: "Enter a whole number" });
    expect(readNumber(delay, "0")).toEqual({ problem: "At least 1" });
    expect(readNumber(delay, "5")).toEqual({ problem: "At most 4" });
    expect(readNumber(delay, " 4 ")).toEqual({ value: 4 });
    expect(readNumber(delay, "1")).toEqual({ value: 1 });
    expect(patchOf(fields, { delay: "9", mood: "loud" })).toEqual({
      patch: { mood: "loud" },
      problems: { delay: "At most 4" },
    });
  });

  it("reads the server's reasons by field from a refusal, and nothing else", () => {
    expect(problemsOf('{"problems":{"delay":"too big"}}')).toEqual({ delay: "too big" });
    expect(problemsOf("Not Found")).toBeNull();
    expect(problemsOf('{"other":1}')).toBeNull();
  });
});
