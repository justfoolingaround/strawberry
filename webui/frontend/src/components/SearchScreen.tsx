import { useSignalEffect } from "@preact/signals";
import { useEffect, useRef, useState } from "preact/hooks";
import { addLink, pendingLink } from "../addLink";
import { blurred } from "../describe";
import { formatLength } from "../format";
import { focusSearch, searchAnswer, searchQuery, searchRequest, searchSource } from "../nav";
import { searchView } from "../search";
import { askSearch, MIN_LETTERS, searchSoon } from "../searching";
import { info, state } from "../session";
import { listKey } from "../shortcuts";
import type { SearchHit, SearchSource } from "../types";
import { EmptyState, Glyph, Icon, IconButton, Loading } from "./ui";
import { useActive } from "./useActive";

function useSearch(source: string, query: string) {
  const text = query.trim();
  useEffect(() => searchSoon(text, source), [text, source]);
  return { ...searchView(searchAnswer.value, source, text), run: () => askSearch(text, source) };
}

function Thumbnail({ hit, source }: { hit: SearchHit; source: SearchSource | undefined }) {
  const [failed, setFailed] = useState(false);
  return (
    <span class={`hit-thumb${blurred(hit, state.value) ? " artwork-blur" : ""}`}>
      {hit.thumbnail && !failed ? (
        <img
          src={hit.thumbnail}
          alt=""
          loading="lazy"
          decoding="async"
          referrerpolicy="no-referrer"
          onError={() => setFailed(true)}
        />
      ) : source?.icon ? (
        <Glyph icon={source.icon} />
      ) : (
        <Icon name="movie" />
      )}
      {hit.live && (
        <span class="hit-live md-label-small">
          <Icon name="sensors" /> LIVE
        </span>
      )}
      {!hit.live && hit.duration !== null && (
        <span class="hit-length md-label-small">{formatLength(hit.duration)}</span>
      )}
    </span>
  );
}

function supporting(hit: SearchHit, added: boolean): string {
  if (added) return "Added to the queue";
  return [hit.channel, hit.detail].filter(Boolean).join(" · ");
}

function Hit(props: {
  hit: SearchHit;
  source: SearchSource | undefined;
  active: boolean;
  added: boolean;
  onActive: () => void;
  onAdd: (next: boolean) => void;
}) {
  const { hit } = props;
  const busy = pendingLink.value?.url === hit.url;
  return (
    <li
      class={`hit${props.active ? " active" : ""}${hit.playable ? "" : " unavailable"}`}
      aria-current={props.active ? "true" : undefined}
      onMouseMove={props.onActive}
    >
      <button
        type="button"
        class="hit-main state"
        disabled={!hit.playable}
        aria-busy={busy}
        onClick={() => props.onAdd(false)}
        aria-label={`Add ${hit.title} to the queue`}
      >
        <Thumbnail hit={hit} source={props.source} />
        <span class="li-text">
          <span class="md-body-large hit-title">{hit.title}</span>
          <span class="li-supporting md-body-medium">
            {busy ? "Reading the link…" : supporting(hit, props.added)}
          </span>
        </span>
      </button>
      <span class="hit-actions">
        <IconButton
          icon="queue_music"
          label={`Play ${hit.title} next`}
          disabled={!hit.playable}
          aria-busy={busy}
          onClick={() => props.onAdd(true)}
        />
        <IconButton
          icon={props.added ? "check" : "add"}
          label={`Add ${hit.title} to the queue`}
          tone={props.added ? "tonal" : "filled"}
          disabled={!hit.playable}
          aria-busy={busy}
          onClick={() => props.onAdd(false)}
        />
      </span>
    </li>
  );
}

/** Search the places the server offers (each an extension), and queue what is found. */
export function SearchScreen() {
  const sources = info.value?.search ?? [];
  const input = useRef<HTMLInputElement>(null);
  const source = searchSource.value || (sources[0]?.id ?? "");
  const setSource = (id: string) => {
    searchSource.value = id;
  };
  const query = searchQuery.value;
  const setQuery = (text: string) => {
    searchQuery.value = text;
  };
  const [added, setAdded] = useState<ReadonlySet<string>>(new Set());
  const chosen = sources.find((s) => s.id === source) ?? sources[0];
  const search = useSearch(chosen?.id ?? "", query);
  const list = useActive(search.results.length, `${chosen?.id}\n${query}`);

  // a search asked for from the palette or the keyboard
  useSignalEffect(() => {
    const asked = searchRequest.value;
    if (!asked) return;
    searchRequest.value = null;
    if (asked.query) setQuery(asked.query);
    if (asked.source && sources.some((s) => s.id === asked.source)) setSource(asked.source);
  });
  useSignalEffect(() => {
    if (focusSearch.value === 0) return;
    window.setTimeout(() => input.current?.focus(), 0);
  });
  useEffect(() => input.current?.focus(), []);

  async function add(hit: SearchHit, next: boolean) {
    if (!hit.playable) return;
    const ok = await addLink(hit.url, { title: hit.title, playNext: next });
    if (ok) setAdded((now) => new Set(now).add(hit.url));
  }

  const onKey = (e: KeyboardEvent) => {
    if (!listKey(e)) return;
    if (list.move(e.key)) return e.preventDefault();
    if (e.key !== "Enter") return;
    e.preventDefault();
    const hit = search.results[list.active];
    if (search.current && hit) void add(hit, e.shiftKey);
    else void search.run();
  };

  const typed = query.trim().length >= MIN_LETTERS;
  return (
    <section class="screen search-screen" aria-label="Search">
      {sources.length > 1 && (
        <fieldset class="source-tabs">
          <legend class="sr-only">Search in</legend>
          {sources.map((s) => (
            <button
              key={s.id}
              type="button"
              class="source-tab state md-label-large"
              aria-pressed={s.id === chosen?.id}
              onClick={() => {
                setSource(s.id);
                input.current?.focus();
              }}
            >
              {s.icon ? <Glyph icon={s.icon} /> : <Icon name="search" />}
              {s.label}
            </button>
          ))}
        </fieldset>
      )}
      <div class="addbar search-bar">
        <Icon name="search" class="addbar-icon" />
        <input
          ref={input}
          type="text"
          autoComplete="off"
          enterKeyHint="search"
          value={query}
          placeholder={chosen?.hint ?? "Search"}
          aria-label={chosen?.hint ?? "Search"}
          onInput={(e) => setQuery(e.currentTarget.value)}
          onKeyDown={onKey}
        />
        {query && (
          <IconButton
            icon="close"
            label="Clear the search"
            onClick={() => {
              setQuery("");
              input.current?.focus();
            }}
          />
        )}
      </div>

      {search.phase.kind === "loading" && (
        <div class="search-status" role="status">
          <Loading label="Searching" />
        </div>
      )}
      {search.phase.kind === "failed" && (
        <EmptyState
          icon="cloud_off"
          title="The search did not work"
          action={
            <button type="button" class="btn btn-tonal state" onClick={() => void search.run()}>
              <Icon name="refresh" />
              <span>Try again</span>
            </button>
          }
        >
          {search.phase.message}
        </EmptyState>
      )}
      {search.phase.kind === "done" && search.results.length === 0 && (
        <EmptyState icon="search" title="Nothing found">
          Nothing matched “{query.trim()}”. Try other words.
        </EmptyState>
      )}
      {!typed && search.phase.kind === "idle" && (
        <EmptyState icon="search" title={chosen ? chosen.hint : "Search"}>
          Type to search. Press <kbd>/</kbd> anywhere to come here, <kbd>↑</kbd> <kbd>↓</kbd> to choose,{" "}
          <kbd>Enter</kbd> to add and <kbd>Shift</kbd>+<kbd>Enter</kbd> to play next.
        </EmptyState>
      )}
      {search.results.length > 0 && (
        <ul class="hits" aria-label="Results">
          {search.results.map((hit, i) => (
            <Hit
              key={hit.url}
              hit={hit}
              source={sources.find((s) => s.id === hit.source)}
              active={i === list.active}
              added={added.has(hit.url)}
              onActive={() => list.setActive(i)}
              onAdd={(next) => void add(hit, next)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}
