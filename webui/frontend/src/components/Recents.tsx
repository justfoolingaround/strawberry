import { useSignalEffect } from "@preact/signals";
import { useState } from "preact/hooks";
import { api } from "../api";
import { distinctPlays } from "../describe";
import { ago } from "../format";
import { act, reportError, state } from "../session";
import { nowSeconds } from "../time";
import type { Played } from "../types";
import { Icon } from "./ui";

/** What was played lately, newest first, each once: tap one to queue it again. */
export function Recents({ limit, heading, empty }: { limit?: number; heading?: string; empty?: string }) {
  const [plays, setPlays] = useState<Played[] | null>(null);
  const [added, setAdded] = useState<string | null>(null);

  // the list changes when something starts playing, so look again then
  useSignalEffect(() => {
    void state.value?.current?.id;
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
    const ok = await act(() =>
      api.enqueue(p.kind === "url" ? { url: p.source } : { file: p.source, title: p.title }),
    );
    if (ok) setAdded(p.source);
  }

  return (
    <div class="recents-block">
      {heading && <h2 class="md-title-small idle-heading">{heading}</h2>}
      <ul class="list recents" aria-label="Recently played">
        {shown.map((p) => (
          <li key={`${p.kind}:${p.source}`}>
            <button
              type="button"
              class="li li-action state"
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
          </li>
        ))}
      </ul>
    </div>
  );
}
