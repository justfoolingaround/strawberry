/** Matching what was typed against a name, the way a command palette does:
 * every word typed has to be found in the name, as a run of letters if it can
 * be and as scattered letters if not; the nearer the start of a word and the
 * more in a row, the better. */

export interface Match {
  score: number;
  /** which characters of the text matched, for highlighting */
  indexes: number[];
}

const PREFIX_BONUS = 12;
const WORD_START_BONUS = 8;
const RUN_BONUS = 4;
const SUBSTRING_BONUS = 10;
const GAP_PENALTY = 1;

const isWordStart = (text: string, at: number): boolean =>
  at === 0 || /[\s\-_·:./]/.test(text.charAt(at - 1));

/** One word: where it sits in `text`, or null. */
function findWord(word: string, text: string): Match | null {
  const at = text.indexOf(word);
  if (at >= 0) {
    const run = [...word].map((_, i) => at + i);
    const bonus = at === 0 ? PREFIX_BONUS : isWordStart(text, at) ? WORD_START_BONUS : 0;
    return { score: SUBSTRING_BONUS + bonus + word.length * RUN_BONUS, indexes: run };
  }
  const indexes: number[] = [];
  let score = 0;
  let from = 0;
  for (const letter of word) {
    const found = text.indexOf(letter, from);
    if (found < 0) return null;
    const previous = indexes[indexes.length - 1];
    score += previous !== undefined && found === previous + 1 ? RUN_BONUS : -GAP_PENALTY * (found - from);
    if (isWordStart(text, found)) score += WORD_START_BONUS;
    indexes.push(found);
    from = found + 1;
  }
  return { score, indexes };
}

/** How well `query` matches `text`, or null if it does not. Nothing typed matches everything. */
export function fuzzyMatch(query: string, text: string): Match | null {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return { score: 0, indexes: [] };
  const lower = text.toLowerCase();
  let score = 0;
  const indexes = new Set<number>();
  for (const word of words) {
    const found = findWord(word, lower);
    if (!found) return null;
    score += found.score;
    for (const i of found.indexes) indexes.add(i);
  }
  return { score, indexes: [...indexes].sort((a, b) => a - b) };
}

export interface Ranked<T> {
  item: T;
  match: Match;
}

/** The items that match, best first; ties keep their order. */
export function rank<T>(items: readonly T[], query: string, textOf: (item: T) => string): Ranked<T>[] {
  const found: (Ranked<T> & { at: number })[] = [];
  items.forEach((item, at) => {
    const match = fuzzyMatch(query, textOf(item));
    if (match) found.push({ item, match, at });
  });
  return found
    .sort((a, b) => b.match.score - a.match.score || a.at - b.at)
    .map(({ item, match }) => ({ item, match }));
}
