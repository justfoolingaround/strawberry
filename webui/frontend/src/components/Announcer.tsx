import { useEffect, useRef } from "preact/hooks";
import { announcement, state } from "../store";

/** A polite live region for what a screen reader would otherwise miss: the
 * track changing and what the player is doing. It has no visual of its own. */
export function Announcer() {
  const s = state.value;
  const lastTrack = useRef<string | null>(null);
  const lastStatus = useRef<string | null>(null);
  useEffect(() => {
    if (!s) return;
    const track = s.current?.id ?? null;
    if (track !== lastTrack.current) {
      lastTrack.current = track;
      if (s.current) announcement.value = `Now playing ${s.current.title}`;
    } else if (s.status !== lastStatus.current) {
      announcement.value = s.status === "connecting" ? (s.phase ?? "Connecting") : s.status === "error" && s.error ? `Error: ${s.error}` : `Player ${s.status}`;
    }
    lastStatus.current = s.status;
  }, [s?.current?.id, s?.status, s?.phase]);
  return <div class="sr-only" role="status" aria-live="polite" aria-atomic="true">{announcement.value}</div>;
}
