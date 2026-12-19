import { useRef, useState } from "preact/hooks";
import { addOpen, state } from "../store";
import { QueueList } from "./Queue";
import { Fab } from "./ui";

const DRAG_PX = 32;

/** On a phone the queue is a standard bottom sheet: a peek of what is next that
 * you pull up (or tap) to see all of it. */
export function QueueSheet() {
  const s = state.value;
  const [open, setOpen] = useState(false);
  const from = useRef<number | null>(null);
  const moved = useRef(false);
  if (!s) return null;
  const n = s.queue.length;

  const down = (e: PointerEvent) => { from.current = e.clientY; moved.current = false; (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); };
  const up = (e: PointerEvent) => {
    if (from.current === null) return;
    const dy = e.clientY - from.current;
    from.current = null;
    if (dy < -DRAG_PX) { moved.current = true; setOpen(true); }
    else if (dy > DRAG_PX) { moved.current = true; setOpen(false); }
  };
  const click = () => { if (moved.current) { moved.current = false; return; } setOpen(!open); };

  return (
    <section class={`qsheet${open ? " open" : ""}`} aria-label="Queue">
      <button type="button" class="qsheet-handle state" aria-expanded={open} aria-controls="qsheet-body"
        onPointerDown={down} onPointerUp={up} onClick={click}>
        <span class="sheet-grip" aria-hidden="true" />
        <span class="qsheet-peek">
          <span class="md-title-medium">Up next</span>
          <span class="count md-label-large">{n}</span>
          <span class="qsheet-next md-body-medium">{n ? s.queue[0].title : "Nothing yet"}</span>
        </span>
      </button>
      <Fab icon="add" label="Add" class="qsheet-fab" onClick={() => (addOpen.value = true)} />
      <div id="qsheet-body" class="qsheet-body" inert={!open}>
        <QueueList />
      </div>
    </section>
  );
}
