import { addOpen, state } from "../store";
import { windowClass } from "../window";
import { NowPlaying } from "./NowPlaying";
import { QueueList } from "./Queue";
import { QueueSheet } from "./QueueSheet";
import { Fab } from "./ui";

/** The remote: the player, and the queue beside it, under it, or as a sheet. */
export function Remote() {
  if (!state.value) return null;
  return (
    <div class="remote">
      <div class="pane-now"><NowPlaying /></div>
      {windowClass.value === "compact" ? (
        <QueueSheet />
      ) : (
        <aside class="pane-queue" aria-label="Queue">
          <QueueList />
          {/* with nothing queued the empty state carries this action */}
          {state.value.queue.length > 0 && (
            <Fab icon="add" label="Add to queue" class="pane-fab" onClick={() => (addOpen.value = true)} />
          )}
        </aside>
      )}
    </div>
  );
}
