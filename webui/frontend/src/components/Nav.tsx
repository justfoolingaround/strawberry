import { go, statsVisible, type Tab, tab } from "../nav";
import type { IconName } from "./ui";
import { Icon } from "./ui";

const REMOTE = { id: "remote", label: "Remote", icon: "cast" } as const;
const SEARCH = { id: "search", label: "Search", icon: "search" } as const;
const LIBRARY = { id: "library", label: "Library", icon: "library_music" } as const;
const STATS = { id: "stats", label: "Stats", icon: "monitoring" } as const;
const SETTINGS = { id: "settings", label: "Settings", icon: "settings" } as const;

function destinations(): { id: Tab; label: string; icon: IconName }[] {
  return statsVisible() ? [REMOTE, SEARCH, LIBRARY, STATS, SETTINGS] : [REMOTE, SEARCH, LIBRARY, SETTINGS];
}

/** A navigation bar on a phone, a rail where there is room (the CSS decides). */
export function Nav() {
  return (
    <nav class="nav" aria-label="Sections">
      {destinations().map((d) => (
        <button
          key={d.id}
          type="button"
          class="nav-item"
          aria-current={tab.value === d.id ? "page" : undefined}
          onClick={() => go(d.id)}
        >
          <span class="nav-pill state">
            <Icon name={d.icon} />
          </span>
          <span class="nav-label md-label-medium">{d.label}</span>
        </button>
      ))}
    </nav>
  );
}
