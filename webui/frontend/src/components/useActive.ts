import { useState } from "preact/hooks";
import { stepIndex } from "./ui";

/** Which row of a list is highlighted while the focus stays in the field above
 * it: the arrow keys move it, wrapping. It is the first row again whenever
 * `listKey` changes (a new search, new words). */
export function useActive(count: number, listKey: string) {
  const [picked, setPicked] = useState({ listKey, index: 0 });
  const index = picked.listKey === listKey ? Math.min(picked.index, Math.max(count - 1, 0)) : 0;
  const setActive = (next: number) => setPicked({ listKey, index: next });
  const move = (key: string): boolean => {
    if (count === 0) return false;
    const next = stepIndex(key, index, count);
    if (next === null) return false;
    setActive(next);
    return true;
  };
  return { active: index, setActive, move };
}
