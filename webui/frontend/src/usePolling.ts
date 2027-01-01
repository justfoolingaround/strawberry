import { useEffect, useRef } from "preact/hooks";

type Task = (wanted: () => boolean) => Promise<void>;

const hidden = (): boolean => typeof document !== "undefined" && document.hidden;

/** Run `task` now, and again `ms` after each run has finished, skipping the runs
 * due while the page is hidden; returns how to stop. A run never starts while the
 * one before it is out, so a slow answer cannot land after a newer one. The task
 * handles its own failures, and is given a way to ask whether it is still wanted. */
export function poll(task: Task, ms: number): () => void {
  let wanted = true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const run = (): void => {
    const done = hidden() ? Promise.resolve() : task(() => wanted);
    void done.finally(() => {
      if (wanted) timer = setTimeout(run, ms);
    });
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
