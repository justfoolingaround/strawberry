import { signal, useSignalEffect } from "@preact/signals";
import { useRef } from "preact/hooks";
import { announcementFor } from "../describe";
import { state } from "../session";

const announcement = signal("");

/** A polite live region for what a screen reader would otherwise miss: the
 * track changing and what the player is doing. It has no visual of its own. */
export function Announcer() {
  const last = useRef<{ track: string | null; status: string | null }>({ track: null, status: null });
  useSignalEffect(() => {
    const s = state.value;
    if (!s) return;
    const said = announcementFor(s, last.current);
    if (said !== null) announcement.value = said;
    last.current = { track: s.current?.id ?? null, status: s.status };
  });
  return (
    <div class="sr-only" role="status" aria-live="polite" aria-atomic="true">
      {announcement.value}
    </div>
  );
}
