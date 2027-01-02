import { readFileSync } from "node:fs";
import * as v from "valibot";
import { describe, expect, it } from "vitest";
import {
  DiagnosticsSchema,
  DirectorySchema,
  EnqueueManySchema,
  ExtensionsSchema,
  InfoSchema,
  LinkListingSchema,
  ListingSchema,
  PlayedSchema,
  SearchSchema,
  SettingsFormSchema,
  StateSchema,
  StatsSchema,
  WsMessageSchema,
} from "./types";

/** Server responses, including example listings for single and collection links.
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
    ["search", SearchSchema],
    ["files", ListingSchema],
    ["listing", LinkListingSchema],
    ["listing-single", LinkListingSchema],
    ["ws-state", WsMessageSchema],
    ["ws-notice", WsMessageSchema],
    ["extensions", ExtensionsSchema],
    ["extension-settings", SettingsFormSchema],
    ["diagnostics", DiagnosticsSchema],
  ] as const)("%s fits its schema", (name, schema) => {
    const result = v.safeParse(schema, fixture(name));
    expect(result.success ? [] : result.issues.map((i) => v.getDotPath(i))).toEqual([]);
  });

  it("requires boolean autoplay settings and queue provenance", () => {
    const state = v.parse(StateSchema, fixture("state"));
    expect(state.settings.autoplay).toBe(false);
    expect(state.queue[0]?.auto).toBe(false);
    for (const invalid of [undefined, "false"]) {
      expect(v.is(StateSchema, { ...state, settings: { ...state.settings, autoplay: invalid } })).toBe(false);
      expect(v.is(StateSchema, { ...state, queue: [{ ...state.queue[0], auto: invalid }] })).toBe(false);
    }
  });

  it("requires the subtitle settings and tracks", () => {
    const state = v.parse(StateSchema, fixture("state"));
    expect(state.subtitles?.tracks.map((t) => t.language)).toEqual(["en", "ru"]);
    expect(v.is(StateSchema, { ...state, subtitles: null })).toBe(true);
    expect(v.is(StateSchema, { ...state, subtitles: { ...state.subtitles, loading: "no" } })).toBe(false);
    expect(v.is(StateSchema, { ...state, settings: { ...state.settings, subtitles: "on" } })).toBe(false);
    const { subtitle_languages: _omitted, ...incomplete } = state.settings;
    expect(v.is(StateSchema, { ...state, settings: incomplete })).toBe(false);
  });

  it("is refused when a field is missing or the wrong kind", () => {
    const state = fixture("state") as Record<string, unknown>;
    expect(v.safeParse(StateSchema, { ...state, queue: "none" }).success).toBe(false);
    expect(v.safeParse(StateSchema, { ...state, rev: undefined }).success).toBe(false);
    expect(v.safeParse(WsMessageSchema, { type: "nope" }).success).toBe(false);
  });
});

describe("what the chooser sends", () => {
  it("accepts listed entries and optional metadata within the batch limits", () => {
    const listing = v.parse(LinkListingSchema, fixture("listing"));
    expect(v.is(EnqueueManySchema, { items: listing.entries, title: listing.title, play_next: true })).toBe(
      true,
    );
    const link = { url: "https://example.org/a" };
    expect(v.is(EnqueueManySchema, { items: Array(500).fill(link) })).toBe(true);
    expect(v.is(EnqueueManySchema, { items: Array(501).fill(link) })).toBe(false);
    expect(v.is(EnqueueManySchema, { items: [] })).toBe(false);
    expect(v.is(EnqueueManySchema, { items: [{ ...link, duration: -1 }] })).toBe(false);
    expect(v.is(EnqueueManySchema, { items: [link], title: "a".repeat(201) })).toBe(false);
  });
});
