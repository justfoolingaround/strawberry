import { type EnqueueManyRequest, type LinkListing, QUEUE_TITLE_LIMIT } from "./types";

interface Selection {
  checked: ReadonlySet<number>;
  anchor: number | null;
}

export function selectAll(count: number, all = true): Selection {
  return { checked: new Set(Array.from({ length: all ? count : 0 }, (_, i) => i)), anchor: null };
}

/** Shift extends the last change, including when that change unchecked a row. */
export function toggle(selection: Selection, index: number, shift = false): Selection {
  const checked = new Set(selection.checked);
  const extend = shift && selection.anchor !== null;
  const anchor = shift ? (selection.anchor ?? index) : index;
  const check = extend ? checked.has(anchor) : !checked.has(index);
  for (let i = Math.min(anchor, index); i <= Math.max(anchor, index); i++) {
    if (check) checked.add(i);
    else checked.delete(i);
  }
  return { checked, anchor };
}

export function choiceLabel(index: number, title: string | null, url: string) {
  return `${index + 1}. ${title || url}`;
}

export const selectionLabel = (n: number) => `Add selected (${n})`;
export const itemCount = (n: number) => `${n} item${n === 1 ? "" : "s"}`;

/** Listing titles have no length limit, but queue requests allow 200 characters. */
export function queueTitle(title: string): string {
  return Array.from(title).slice(0, QUEUE_TITLE_LIMIT).join("");
}

export function batchRequest(
  listing: LinkListing,
  playNext: boolean,
  selection?: Selection,
): EnqueueManyRequest {
  return {
    title: listing.title && queueTitle(listing.title),
    play_next: playNext,
    items: listing.entries
      .filter((_, i) => !selection || selection.checked.has(i))
      .map(({ url, title, duration }) => ({ url, title: title && queueTitle(title), duration })),
  };
}
