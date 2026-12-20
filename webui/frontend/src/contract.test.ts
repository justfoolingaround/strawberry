import { readFileSync } from "node:fs";
import * as v from "valibot";
import { describe, expect, it } from "vitest";
import {
  DirectorySchema,
  InfoSchema,
  ListingSchema,
  PlayedSchema,
  StateSchema,
  StatsSchema,
  WsMessageSchema,
} from "./types";

/** The fixtures are what the real server answered (captured from it, with a fake Discord).
 * If the server's shapes change, these fail, and so does the page, by design. */
const fixture = (name: string): unknown =>
  JSON.parse(readFileSync(new URL(`./fixtures/${name}.json`, import.meta.url), "utf8"));

describe("what the server sends", () => {
  it.each([
    ["state", StateSchema],
    ["info", InfoSchema],
    ["stats", StatsSchema],
    ["directory", DirectorySchema],
    ["history", PlayedSchema],
    ["files", ListingSchema],
    ["ws-state", WsMessageSchema],
    ["ws-notice", WsMessageSchema],
  ] as const)("%s fits its schema", (name, schema) => {
    const result = v.safeParse(schema, fixture(name));
    expect(result.success ? [] : result.issues.map((i) => v.getDotPath(i))).toEqual([]);
  });

  it("is refused when a field is missing or the wrong kind", () => {
    const state = fixture("state") as Record<string, unknown>;
    expect(v.safeParse(StateSchema, { ...state, queue: "none" }).success).toBe(false);
    expect(v.safeParse(StateSchema, { ...state, rev: undefined }).success).toBe(false);
    expect(v.safeParse(WsMessageSchema, { type: "nope" }).success).toBe(false);
  });
});
