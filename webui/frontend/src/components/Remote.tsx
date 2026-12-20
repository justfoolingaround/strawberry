import { state } from "../session";
import { windowClass } from "../window";
import { NowPlaying } from "./NowPlaying";
import { QueueList } from "./Queue";
import { QueueSheet } from "./QueueSheet";

/** The remote: the player, and the queue beside it, under it, or as a sheet. */
export function Remote() {
  if (!state.value) return null;
  return (
    <div class="remote">
      <div class="pane-now">
        <NowPlaying />
      </div>
      {windowClass.value === "compact" ? (
        <QueueSheet />
      ) : (
        <aside class="pane-queue" aria-label="Queue">
          <QueueList />
        </aside>
      )}
    </div>
  );
}
