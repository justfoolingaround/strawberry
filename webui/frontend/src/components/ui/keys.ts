const VERTICAL: Record<string, number> = { ArrowDown: 1, ArrowUp: -1 };

/** Where arrow keys, Home and End move a highlight in a list, wrapping at the
 * ends; null for any other key. */
export function stepIndex(key: string, index: number, count: number): number | null {
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  const step = VERTICAL[key];
  return step === undefined ? null : (index + step + count) % count;
}
