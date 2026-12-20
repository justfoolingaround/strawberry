import { signal } from "@preact/signals";
import { api } from "./api";
import { itemCount, queueTitle } from "./selection";
import { act, reportError, tryAct, wsStatus } from "./session";
import { toast } from "./toasts";
import type { EnqueueManyRequest, LinkListing } from "./types";

type Pending = { url: string; playNext: boolean } & (
  | { kind: "reading"; controller: AbortController }
  | {
      kind: "choosing";
      listing: LinkListing;
      finish: (added: boolean) => void;
      saving: boolean;
      error: string | null;
    }
);

const adding = new Set<string>();

export const pendingLink = signal<Pending | null>(null);

export function cancelLink() {
  const pending = pendingLink.value;
  if (pending?.kind === "reading") pending.controller.abort();
  else pending?.finish(false);
  pendingLink.value = null;
}

export async function addChosen(request: EnqueueManyRequest) {
  const pending = pendingLink.value;
  if (pending?.kind !== "choosing" || pending.saving || !request.items.length) return;
  const saving = { ...pending, saving: true, error: null };
  pendingLink.value = saving;
  const error = await tryAct(() => api.enqueueMany(request));
  // A dismissed sheet must never close a newer one when its POST completes.
  if (pendingLink.value !== saving) {
    if (error) toast(error, "error");
    return;
  }
  if (error === undefined) return cancelLink();
  if (error) {
    pendingLink.value = { ...pending, error };
    return;
  }
  // The socket normally supplies the one notice for the entire batch.
  if (wsStatus.value !== "open") toast(`Added ${itemCount(request.items.length)}`);
  pendingLink.value = null;
  pending.finish(true);
}

/** Resolve only once the link has actually been added or dismissed. */
export async function addLink(
  url: string,
  { playNext = false, title }: { playNext?: boolean; title?: string } = {},
): Promise<boolean> {
  if (adding.has(url)) return false;
  const current = pendingLink.value;
  if (current) {
    if (current.kind === "choosing" || current.url === url) return false;
    cancelLink();
  }
  const controller = new AbortController();
  pendingLink.value = { kind: "reading", url, playNext, controller };
  try {
    const listing = await api.listing(url, controller.signal);
    if (controller.signal.aborted) return false;
    if (!listing.multiple) {
      pendingLink.value = null;
      adding.add(url);
      return act(() =>
        api.enqueue({ url, play_next: playNext, ...(title ? { title: queueTitle(title) } : {}) }),
      ).finally(() => adding.delete(url));
    }
    return new Promise<boolean>((finish) => {
      pendingLink.value = { kind: "choosing", url, playNext, listing, finish, saving: false, error: null };
    });
  } catch (error) {
    if (!controller.signal.aborted) {
      pendingLink.value = null;
      reportError(error);
    }
    return false;
  }
}
