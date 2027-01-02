import { api } from "./api";
import { searchAnswer } from "./nav";
import { needsAsking } from "./search";

/** Typing pauses this long before the search is sent. */
export const DEBOUNCE_MS = 350;
/** Fewer letters than this is not worth asking about. */
export const MIN_LETTERS = 2;

/** Each search sent gets a number; only the newest one's answer is shown. It lives
 * here with the answer, not in the screen, so leaving the screen while a search is
 * out cannot strand the answer at "loading". */
let asked = 0;
let pending: ReturnType<typeof setTimeout> | undefined;

/** Send the search now; an answer to an older one is dropped. */
export async function askSearch(words: string, where: string): Promise<void> {
  clearTimeout(pending);
  if (words.length < MIN_LETTERS || !where) return;
  const mine = ++asked;
  const request = { source: where, query: words };
  searchAnswer.value = { kind: "loading", ...request };
  try {
    const found = await api.search(words, where);
    if (mine === asked) searchAnswer.value = { kind: "done", ...request, results: found };
  } catch (e) {
    if (mine === asked)
      searchAnswer.value = {
        kind: "failed",
        ...request,
        message: e instanceof Error ? e.message : String(e),
      };
  }
}

/** What the field's words call for: nothing under two letters, nothing when this very
 * search is answered or on its way, else a search once typing pauses. Returns how to
 * call off the wait; a search already sent still lands. */
export function searchSoon(words: string, where: string): () => void {
  clearTimeout(pending);
  if (words.length < MIN_LETTERS) {
    asked++; // an answer still out would land over the cleared field
    searchAnswer.value = { kind: "idle" };
    return () => {};
  }
  if (!needsAsking(searchAnswer.peek(), where, words)) return () => {};
  const wait = setTimeout(() => void askSearch(words, where), DEBOUNCE_MS);
  pending = wait;
  return () => clearTimeout(wait);
}
