import { useEffect, useRef } from "preact/hooks";

type Task = (wanted: () => boolean) => Promise<void>;

const hidden = (): boolean => typeof document !== "undefined" && document.hidden;

/** How long one run may take before the next is started anyway: an answer that
 * never comes must not stop the polling. */
const POLL_DEADLINE_MS = 15_000;

/** Run `task` now, and again `ms` after each run has finished (or passed its
 * deadline), skipping runs due while the page is hidden; returns how to stop. The
 * task asks `wanted()` before using an answer: false once stopped or overtaken. */
export function poll(task: Task, ms: number, deadline = POLL_DEADLINE_MS): () => void {
  let wanted = true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let runs = 0;
  const run = (): void => {
    const mine = ++runs;
    let over = false;
    const next = (): void => {
      if (over) return;
      over = true;
      clearTimeout(cutoff);
      if (wanted && mine === runs) timer = setTimeout(run, ms);
    };
    const cutoff = setTimeout(next, deadline);
    const done = hidden() ? Promise.resolve() : task(() => wanted && mine === runs);
    void done.finally(next);
  };
  run();
  return () => {
    wanted = false;
    clearTimeout(timer);
  };
}

/** Poll `task` (see `poll`) while the component is shown. */
export function usePolling(task: Task, ms: number): void {
  const latest = useRef(task);
  latest.current = task;
  useEffect(() => poll((wanted) => latest.current(wanted), ms), [ms]);
}
