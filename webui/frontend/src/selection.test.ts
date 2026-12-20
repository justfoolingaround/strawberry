import { describe, expect, it } from "vitest";
import listing from "./fixtures/listing.json";
import {
  batchRequest,
  choiceLabel,
  itemCount,
  queueTitle,
  selectAll,
  selectionLabel,
  toggle,
} from "./selection";

describe("choosing entries", () => {
  it("starts with everything and can reset to none", () => {
    expect([...selectAll(4).checked]).toEqual([0, 1, 2, 3]);
    expect(selectAll(4, false).checked.size).toBe(0);
    expect(selectAll(0).checked.size).toBe(0);
  });
  it("extends a check backwards and an uncheck forwards from the last anchor", () => {
    const empty = selectAll(5, false);
    const start = toggle(empty, 3, true);
    const range = toggle(start, 0, true);
    expect(range.checked).toEqual(new Set([0, 1, 2, 3]));
    expect(range.anchor).toBe(3);
    expect(toggle(toggle(range, 1), 3, true).checked).toEqual(new Set([0]));
    expect(empty.checked.size).toBe(0);
  });
  it("keeps listing order, repeated links and nullable metadata", () => {
    const entries = listing.entries.concat(listing.entries.slice(0, 1));
    const picks = toggle(toggle(toggle(selectAll(5, false), 4), 2), 0);
    expect(batchRequest({ ...listing, entries }, true, picks)).toEqual({
      items: [entries[0], entries[2], entries[4]],
      play_next: true,
      title: listing.title,
    });
    expect(batchRequest(listing, false).items).toEqual(listing.entries);
  });
  it("limits titles without splitting unicode characters", () => {
    const long = "🎶".repeat(201);
    expect(queueTitle(long)).toBe("🎶".repeat(200));
    expect(batchRequest({ ...listing, title: long }, false).title).toBe(queueTitle(long));
  });
  it("labels the count and selection", () => {
    expect(itemCount(1)).toBe("1 item");
    expect(itemCount(4)).toBe("4 items");
    expect(selectionLabel(0)).toBe("Add selected (0)");
    expect(selectionLabel(3)).toBe("Add selected (3)");
  });
});

it("distinguishes repeated titles and names untitled choices", () => {
  expect(choiceLabel(0, "Intro", "link")).toBe("1. Intro");
  expect(choiceLabel(1, "Intro", "link")).toBe("2. Intro");
  expect(choiceLabel(2, null, "link")).toBe("3. link");
});
