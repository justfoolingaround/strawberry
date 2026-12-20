import { useEffect, useRef, useState } from "preact/hooks";
import { addChosen, cancelLink, pendingLink } from "../addLink";
import { formatLength } from "../format";
import { batchRequest, choiceLabel, itemCount, selectAll, selectionLabel, toggle } from "../selection";
import { listKey } from "../shortcuts";
import type { LinkListing } from "../types";
import { Button, Chip, Loading, Sheet, stepIndex } from "./ui";

export function LinkSheet() {
  const pending = pendingLink.value;
  useEffect(() => cancelLink, []);
  const reading = pending?.kind === "reading";
  return (
    <Sheet
      open={!!pending}
      title={reading ? "Reading the link…" : pending?.listing.title || "Choose what to add"}
      onClose={cancelLink}
    >
      {reading && (
        <div class="sheet-note md-body-medium" role="status">
          <Loading small />
          {/^magnet:|\.torrent(?:[?#]|$)/i.test(pending.url)
            ? "Reading the torrent’s file list. This can take up to 45 seconds."
            : "Checking what’s available to play…"}
        </div>
      )}
      {pending?.kind === "choosing" && <Chooser key={pending.url} {...pending} />}
    </Sheet>
  );
}

function Chooser(props: { listing: LinkListing; playNext: boolean; saving: boolean; error: string | null }) {
  const { listing } = props;
  const count = listing.entries.length;
  const [selection, setSelection] = useState(() => selectAll(count));
  const [next, setNext] = useState(props.playNext);
  const { saving: busy, error } = props;
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const all = count === selection.checked.size;

  useEffect(() => {
    if (!busy) list.current?.querySelector<HTMLInputElement>("input[tabindex='0']")?.focus();
  }, [busy]);

  function submit(every = false) {
    return addChosen(batchRequest(listing, next, every ? undefined : selection));
  }

  return (
    <>
      <div class="chooser-tools">
        <span class="md-label-large">{itemCount(count)}</span>
        <Button
          icon="select_all"
          disabled={busy || !count}
          onClick={() => setSelection(selectAll(count, !all))}
        >
          {all ? "Select none" : "Select all"}
        </Button>
        <Chip selected={next} disabled={busy} onClick={() => setNext(!next)}>
          Play next
        </Chip>
      </div>
      {listing.truncated && <p class="sheet-note md-body-small">Showing the first {count}</p>}
      <ul aria-label="Items to add" class="chooser-list" ref={list}>
        {listing.entries.map((entry, i) => (
          <li key={`${i}:${entry.url}`}>
            <label class="chooser-row md-body-large">
              <input
                type="checkbox"
                aria-label={choiceLabel(i, entry.title, entry.url)}
                tabIndex={active === i ? 0 : -1}
                onFocus={() => setActive(i)}
                checked={selection.checked.has(i)}
                disabled={busy}
                onClick={(e) => setSelection(toggle(selection, i, e.shiftKey))}
                onKeyDown={(e) => {
                  if (e.isComposing) return;
                  const target = stepIndex(e.key, i, count);
                  if (target !== null) {
                    e.preventDefault();
                    list.current?.querySelectorAll("input")[target]?.focus();
                  } else if (e.key === "Enter" && listKey(e)) {
                    e.preventDefault();
                    void submit();
                  }
                }}
              />
              <span class="hit-title">{entry.title || entry.url}</span>
              {entry.duration !== null && (
                <span class="sheet-note md-label-medium">{formatLength(entry.duration)}</span>
              )}
            </label>
          </li>
        ))}
      </ul>
      {error && (
        <p role="alert" class="md-body-medium">
          {error}
        </p>
      )}
      <div class="chooser-actions">
        <Button
          variant="tonal"
          icon="playlist_play"
          disabled={!count || busy}
          onClick={() => void submit(true)}
        >
          Play all
        </Button>
        <Button
          variant="filled"
          loading={busy}
          disabled={!selection.checked.size}
          onClick={() => void submit()}
        >
          {selectionLabel(selection.checked.size)}
        </Button>
      </div>
    </>
  );
}
