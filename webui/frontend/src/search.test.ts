import { parse } from "valibot";
import { expect, it } from "vitest";
import hits from "./fixtures/search.json";
import { needsAsking, type SearchPhase, searchView } from "./search";
import { SearchSchema } from "./types";

it("hides old hits on failure, retry or a different search", () => {
  const request = { source: "youtube", query: "music" };
  const results = parse(SearchSchema, hits);
  const answer = { kind: "done", ...request, results } as const;
  expect(searchView(answer, "youtube", "music")).toMatchObject({ current: true, results });
  for (const view of [
    searchView(answer, "twitch", "music"),
    searchView(answer, "youtube", "radio"),
    searchView({ kind: "loading", ...request }, "youtube", "music"),
    searchView({ kind: "failed", ...request, message: "offline" }, "youtube", "music"),
  ])
    expect(view).toMatchObject({ current: false, results: [] });
});

const done: SearchPhase = { kind: "done", source: "yt", query: "friends", results: [] };
it.each([
  [{ kind: "idle" }, "yt", "friends", true],
  [done, "yt", "friends", false],
  [done, "yt", "friend", true],
  [done, "twitch", "friends", true],
  [{ kind: "loading", source: "yt", query: "friends" }, "yt", "friends", false],
  [{ kind: "failed", source: "yt", query: "friends", message: "no" }, "yt", "friends", false],
] as [SearchPhase, string, string, boolean][])("%j for %s %s is %s", (answer, source, query, asks) => {
  expect(needsAsking(answer, source, query)).toBe(asks);
});
