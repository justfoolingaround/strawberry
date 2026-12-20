import type { TargetedPointerEvent } from "preact";
import { useRef } from "preact/hooks";
import { focusAdd, queueOpen } from "../nav";
import { state } from "../session";
import { QueueList } from "./Queue";
import { Button } from "./ui";

const DRAG_PX = 32;

/** On a phone the queue is a standard bottom sheet: a peek of what is next that
 * you pull up (or tap) to see all of it. */
export function QueueSheet() {
  const s = state.value;
  const open = queueOpen.value;
  const setOpen = (v: boolean) => {
    queueOpen.value = v;
  };
  const from = useRef<number | null>(null);
  const moved = useRef(false);
  if (!s) return null;
  const n = s.queue.length;

  const down = (e: TargetedPointerEvent<HTMLElement>) => {
    from.current = e.clientY;
    moved.current = false;
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const up = (e: PointerEvent) => {
    if (from.current === null) return;
    const dy = e.clientY - from.current;
    from.current = null;
    if (dy < -DRAG_PX) {
      moved.current = true;
      setOpen(true);
    } else if (dy > DRAG_PX) {
      moved.current = true;
      setOpen(false);
    }
  };
  const click = () => {
    if (moved.current) {
      moved.current = false;
      return;
    }
    setOpen(!open);
  };

  return (
    <>
      <section class={`qsheet${open ? " open" : ""}`} aria-label="Queue">
        <button
          type="button"
          class="qsheet-handle state"
          aria-expanded={open}
          aria-controls="qsheet-body"
          onPointerDown={down}
          onPointerUp={up}
          onClick={click}
        >
          <span class="sheet-grip" aria-hidden="true" />
          <span class="qsheet-peek">
            <span class="md-title-medium">Up next</span>
            <span class="count md-label-large">{n}</span>
            <span class="qsheet-next md-body-medium">{n ? s.queue[0]?.title : "Nothing yet"}</span>
          </span>
        </button>
        <div id="qsheet-body" class="qsheet-body" inert={!open}>
          <QueueList />
        </div>
      </section>
      <Button
        variant="filled"
        icon="add"
        class="qsheet-add"
        onClick={() => {
          setOpen(true);
          focusAdd.value += 1;
        }}
      >
        Add
      </Button>
    </>
  );
}
