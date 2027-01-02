import { useSignal, useSignalEffect } from "@preact/signals";
import { useState } from "preact/hooks";
import { addLink, pendingLink } from "../addLink";
import { api } from "../api";
import { distinctPlays } from "../describe";
import { ago } from "../format";
import { act, reportError, state } from "../session";
import { nowSeconds } from "../time";
import type { Played } from "../types";
import { Button, Dialog, Icon, IconButton } from "./ui";

/** What was played lately, newest first, each once: tap one to queue it again. */
export function Recents({
  limit,
  heading,
  empty,
  clearable,
}: {
  limit?: number;
  heading?: string;
  empty?: string;
  /** offer to wipe the whole list, with a question first */
  clearable?: boolean;
}) {
  const [plays, setPlays] = useState<Played[] | null>(null);
  const [added, setAdded] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  /** bumped after a change here, so the list is looked at again (a signal, so the
   * effect below sees it change; a plain state would not rerun it) */
  const version = useSignal(0);

  // look again when something starts playing, and after the list is changed here
  useSignalEffect(() => {
    void state.value?.current?.id;
    void version.value;
    let live = true;
    api
      .history()
      .then((p) => {
        if (live) setPlays(distinctPlays(p));
      })
      .catch(reportError);
    return () => {
      live = false;
    };
  });

  if (!plays) return null;
  if (plays.length === 0) return empty ? <p class="note md-body-medium">{empty}</p> : null;
  const shown = limit ? plays.slice(0, limit) : plays;
  const now = nowSeconds();

  async function again(p: Played) {
    const ok =
      p.kind === "url"
        ? await addLink(p.source)
        : await act(() => api.enqueue({ file: p.source, title: p.title }));
    if (ok) setAdded(p.source);
  }

  /** Run a change to the history, show what it took out at once, then look at the
   * list again. */
  async function change(call: () => Promise<void>, gone: (p: Played) => boolean) {
    try {
      await call();
      setPlays((now) => now?.filter((p) => !gone(p)) ?? null);
      version.value += 1;
    } catch (e) {
      reportError(e);
    }
  }

  return (
    <div class="recents-block">
      {heading && <h2 class="md-title-small idle-heading">{heading}</h2>}
      <ul class="list recents" aria-label="Recently played">
        {shown.map((p) => (
          <li key={`${p.kind}:${p.source}`} class="recent">
            <button
              type="button"
              class="li li-action state"
              aria-busy={pendingLink.value?.url === p.source}
              aria-label={`Queue ${p.title} again`}
              onClick={() => again(p)}
            >
              <Icon name={p.kind === "url" ? "link" : "description"} class="li-lead" />
              <span class="li-text">
                <span class="md-body-large">{p.title}</span>
                <span class="li-supporting md-body-medium">
                  {added === p.source
                    ? "Added to the queue"
                    : [ago(p.started_at, now), p.channel].filter(Boolean).join(" · ")}
                </span>
              </span>
              <Icon name={added === p.source ? "check" : "add"} />
            </button>
            <IconButton
              icon="close"
              label={`Remove ${p.title} from the history`}
              onClick={() =>
                change(
                  () => api.forgetPlay(p),
                  (q) => q.kind === p.kind && q.detail === p.detail,
                )
              }
            />
          </li>
        ))}
      </ul>
      {clearable && <Button onClick={() => setAsking(true)}>Clear history</Button>}
      <Dialog
        open={asking}
        onClose={() => setAsking(false)}
        title="Clear the history?"
        icon="delete"
        actions={
          <>
            <Button onClick={() => setAsking(false)}>Cancel</Button>
            <Button
              danger
              onClick={() => {
                setAsking(false);
                void change(api.clearHistory, () => true);
              }}
            >
              Clear history
            </Button>
          </>
        }
      >
        Everything played so far is taken off this list. Nothing in the queue changes, and nothing is deleted
        from disk.
      </Dialog>
    </div>
  );
}
