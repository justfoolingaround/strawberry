import { useEffect, useState } from "preact/hooks";
import { api } from "../api";
import { formatBytes } from "../format";
import { act, reportError } from "../session";
import type { Listing } from "../types";
import { Icon, Loading } from "./ui";

const join = (base: string, name: string) => (base ? `${base}/${name}` : name);

/** The server's media folder: open folders, tap a file to queue it. */
export function Library() {
  const [path, setPath] = useState("");
  const [listing, setListing] = useState<Listing | null>(null);
  const [loading, setLoading] = useState(true);
  const [added, setAdded] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setLoading(true);
    api
      .files(path)
      .then((l) => {
        if (live) setListing(l);
      })
      .catch(reportError)
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [path]);

  async function add(name: string) {
    const file = join(listing?.path ?? path, name);
    if (await act(() => api.enqueue({ file, title: name }))) setAdded(name);
  }

  const crumbs = path ? path.split("/") : [];
  return (
    <div class="library">
      <nav class="crumbs md-label-large" aria-label="Folder path">
        <button type="button" class="crumb state" onClick={() => setPath("")}>
          Media
        </button>
        {crumbs.map((c, i) => (
          <>
            <Icon name="arrow_drop_down" class="crumb-sep" />
            <button
              key={i}
              type="button"
              class="crumb state"
              onClick={() => setPath(crumbs.slice(0, i + 1).join("/"))}
            >
              {c}
            </button>
          </>
        ))}
      </nav>

      {loading && (
        <div class="library-busy">
          <Loading label="Loading folder" />
        </div>
      )}
      <ul class="list" aria-busy={loading}>
        {listing?.parent != null && (
          <li>
            <button type="button" class="li li-action state" onClick={() => setPath(listing.parent ?? "")}>
              <Icon name="arrow_back" class="li-lead" />
              <span class="li-text">
                <span class="md-body-large">Up one folder</span>
              </span>
            </button>
          </li>
        )}
        {listing?.entries.map((e) => (
          <li key={e.name}>
            {e.kind === "dir" ? (
              <button
                type="button"
                class="li li-action state"
                onClick={() => setPath(join(listing.path, e.name))}
              >
                <Icon name="folder" class="li-lead" />
                <span class="li-text">
                  <span class="md-body-large">{e.name}</span>
                </span>
              </button>
            ) : (
              <button
                type="button"
                class="li li-action state"
                aria-label={`Add ${e.name} to the queue`}
                onClick={() => add(e.name)}
              >
                <Icon name={added === e.name ? "check" : "description"} class="li-lead" />
                <span class="li-text">
                  <span class="md-body-large">{e.name}</span>
                  <span class="li-supporting md-body-medium">
                    {added === e.name ? "Added to the queue" : e.size === null ? "" : formatBytes(e.size)}
                  </span>
                </span>
                <Icon name="add" />
              </button>
            )}
          </li>
        ))}
      </ul>
      {!loading && listing && listing.entries.length === 0 && (
        <p class="md-body-medium library-empty">This folder is empty.</p>
      )}
    </div>
  );
}
