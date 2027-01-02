import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { searchAnswer } from "./nav";
import { askSearch, DEBOUNCE_MS, searchSoon } from "./searching";
import type { SearchHit } from "./types";

/** A promise the test resolves when it chooses. */
function later<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const hit = { title: "Friends" } as SearchHit;

describe("a search", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    searchAnswer.value = { kind: "idle" };
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("left while loading still lands, so coming back shows it instead of loading for ever", async () => {
    const answer = later<SearchHit[]>();
    const search = vi.spyOn(api, "search").mockReturnValueOnce(answer.promise);
    const leave = searchSoon("friends", "yt"); // the screen, typing
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    expect(searchAnswer.value.kind).toBe("loading");
    leave(); // the screen goes away while the search is out
    answer.resolve([hit]);
    await vi.advanceTimersByTimeAsync(0);
    expect(searchAnswer.value).toEqual({ kind: "done", source: "yt", query: "friends", results: [hit] });
    searchSoon("friends", "yt"); // and comes back to the same words
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    expect(search).toHaveBeenCalledTimes(1);
  });

  it("shows only the newest search's answer", async () => {
    const first = later<SearchHit[]>();
    vi.spyOn(api, "search").mockReturnValueOnce(first.promise).mockResolvedValueOnce([hit]);
    const one = askSearch("frie", "yt");
    await askSearch("friends", "yt");
    first.resolve([]);
    await one;
    expect(searchAnswer.value).toMatchObject({ kind: "done", query: "friends", results: [hit] });
  });

  it("cleared while a search is out stays cleared when its answer lands", async () => {
    const answer = later<SearchHit[]>();
    vi.spyOn(api, "search").mockReturnValueOnce(answer.promise);
    searchSoon("friends", "yt");
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    expect(searchAnswer.value.kind).toBe("loading");
    searchSoon("", "yt"); // the field is cleared
    answer.resolve([hit]);
    await vi.advanceTimersByTimeAsync(0);
    expect(searchAnswer.value).toEqual({ kind: "idle" });
  });

  it("waits for typing to pause, and sends once when asked for at once", async () => {
    const search = vi.spyOn(api, "search").mockResolvedValue([hit]);
    searchSoon("friends", "yt");
    await askSearch("friends", "yt"); // Enter, before the pause is over
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2);
    expect(search).toHaveBeenCalledTimes(1);
  });
});
