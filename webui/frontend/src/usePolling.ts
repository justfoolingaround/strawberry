import { useEffect, useRef } from "preact/hooks";

/** Run `task` now and then every `ms` while the page is visible, until the
 * component goes away. The task is given a way to ask whether it is still wanted. */
export function usePolling(task: (wanted: () => boolean) => Promise<void>, ms: number): void {
  const latest = useRef(task);
  latest.current = task;
  useEffect(() => {
    let wanted = true;
    const run = () => {
      if (!document.hidden) void latest.current(() => wanted);
    };
    run();
    const timer = window.setInterval(run, ms);
    return () => {
      wanted = false;
      window.clearInterval(timer);
    };
  }, [ms]);
}
