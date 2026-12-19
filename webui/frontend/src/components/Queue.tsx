import { useRef, useState } from "preact/hooks";
import { api } from "../api";
import { sourceLabel } from "../format";
import { act, addOpen, state, toast } from "../store";
import { moveTarget, reorderIndex } from "../time";
import type { Item } from "../types";
import { Artwork, Button, Dialog, EmptyState, IconButton, Icon } from "./ui";

const SWIPE_FRACTION = 0.4;

/** One queue item: thumbnail, title, where it is from, a handle to reorder and
 * a button to remove. A swipe sideways removes it too. */
function Row({ item, index, count, dragging, over, onGrip }: {
  item: Item; index: number; count: number; dragging: boolean; over: boolean;
  onGrip: { down: (e: PointerEvent, i: number) => void; move: (e: PointerEvent) => void; up: (item: Item) => void; cancel: () => void };
}) {
  const row = useRef<HTMLLIElement>(null);
  const start = useRef<{ x: number; y: number; id: number } | null>(null);
  const [dx, setDx] = useState(0);
  const [swiping, setSwiping] = useState(false);
  const [gone, setGone] = useState(false);
  const up = moveTarget(index, -1, count);
  const down = moveTarget(index, 1, count);

  const remove = () => {
    setGone(true);
    window.setTimeout(() => void act(() => api.remove(item.id)).then((ok) => ok && toast(`Removed ${item.title}`)), 180);
  };
  const press = (e: PointerEvent) => {
    if ((e.target as HTMLElement).closest("button")) return;
    start.current = { x: e.clientX, y: e.clientY, id: e.pointerId };
  };
  const drag = (e: PointerEvent) => {
    const s0 = start.current;
    if (!s0) return;
    const mx = e.clientX - s0.x;
    const my = e.clientY - s0.y;
    if (!swiping) {
      if (Math.abs(mx) < 10 || Math.abs(mx) < Math.abs(my)) return;
      row.current?.setPointerCapture(s0.id);
      setSwiping(true);
    }
    setDx(mx);
  };
  const release = () => {
    const width = row.current?.getBoundingClientRect().width ?? 1;
    const far = Math.abs(dx) > width * SWIPE_FRACTION;
    start.current = null;
    setSwiping(false);
    if (far) {
      setDx(dx > 0 ? width : -width);
      remove();
    } else setDx(0);
  };
  const handleKey = (e: KeyboardEvent) => {
    const to = e.key === "ArrowUp" ? up : e.key === "ArrowDown" ? down : null;
    if (to === null) return;
    e.preventDefault();
    void act(() => api.move(item.id, to));
  };

  return (
    <li ref={row} data-index={index} data-swiping={swiping || Math.abs(dx) > 0} class={`qrow${dragging ? " dragging" : ""}${over ? " drop" : ""}${gone ? " gone" : ""}`}
      onPointerDown={press} onPointerMove={drag} onPointerUp={release} onPointerCancel={() => { start.current = null; setSwiping(false); setDx(0); }}>
      <span class="qrow-behind" aria-hidden="true"><Icon name="delete" /></span>
      <div class={`qrow-front${swiping ? " swiping" : ""}`} style={{ transform: `translateX(${dx}px)` }}>
        <Artwork class="thumb" />
        <div class="li-text">
          <span class="qrow-title md-body-large">{item.title}</span>
          <span class="li-supporting md-body-medium">{sourceLabel(item)}</span>
        </div>
        <button type="button" class="target icon-btn tone-standard grip" aria-label={`Reorder ${item.title}. Use the up and down arrow keys, or drag.`}
          onKeyDown={handleKey} onPointerDown={(e) => onGrip.down(e, index)} onPointerMove={onGrip.move}
          onPointerUp={() => onGrip.up(item)} onPointerCancel={onGrip.cancel}>
          <span class="layer"><Icon name="drag_handle" /></span>
        </button>
        <IconButton icon="close" label={`Remove ${item.title}`} onClick={remove} />
      </div>
    </li>
  );
}

/** The list of what is next, with its empty state and a confirmed Clear. */
export function QueueList() {
  const s = state.value;
  const list = useRef<HTMLUListElement>(null);
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [dragOver, setDragOver] = useState<number | null>(null);
  const [confirm, setConfirm] = useState(false);
  if (!s) return null;
  const q = s.queue;

  const rowAt = (x: number, y: number): number | null => {
    const el = document.elementFromPoint(x, y)?.closest<HTMLElement>("[data-index]");
    return el && list.current?.contains(el) ? Number(el.dataset.index) : null;
  };
  const grip = {
    down: (e: PointerEvent, i: number) => {
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      setDragFrom(i);
      setDragOver(i);
    },
    move: (e: PointerEvent) => {
      if (dragFrom === null) return;
      const r = rowAt(e.clientX, e.clientY);
      if (r !== null) setDragOver(r);
    },
    up: (item: Item) => {
      if (dragFrom === null) return;
      const to = reorderIndex(dragFrom, dragOver ?? dragFrom, q.length);
      setDragFrom(null);
      setDragOver(null);
      if (to !== null) void act(() => api.move(item.id, to));
    },
    cancel: () => { setDragFrom(null); setDragOver(null); },
  };

  return (
    <div class="queue">
      <div class="queue-head">
        <h2 class="md-title-medium">Up next <span class="count">{q.length}</span></h2>
        <Button variant="text" disabled={!q.length} onClick={() => setConfirm(true)}>Clear</Button>
      </div>

      {q.length === 0 ? (
        <EmptyState icon="queue_music" title="Nothing up next"
          action={<Button variant="tonal" icon="add" onClick={() => (addOpen.value = true)}>Add to queue</Button>}>
          Add a link or a file and it will play here, in order.
        </EmptyState>
      ) : (
        <ul class="qlist" ref={list} aria-label="Up next">
          {q.map((item, i) => (
            <Row key={item.id} item={item} index={i} count={q.length} dragging={dragFrom === i}
              over={dragFrom !== null && dragOver === i && dragFrom !== i} onGrip={grip} />
          ))}
        </ul>
      )}

      <Dialog open={confirm} onClose={() => setConfirm(false)} title="Clear the queue?" icon="delete"
        actions={<>
          <Button onClick={() => setConfirm(false)}>Cancel</Button>
          <Button danger onClick={() => { setConfirm(false); void act(api.clear); }}>Clear queue</Button>
        </>}>
        {q.length === 1 ? "The one item" : `All ${q.length} items`} waiting will be removed. What is playing now is not affected.
      </Dialog>
    </div>
  );
}
