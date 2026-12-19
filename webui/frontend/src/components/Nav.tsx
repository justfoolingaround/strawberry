import { go, statsVisible, tab } from "../store";
import type { Tab } from "../store";
import { Icon } from "./ui";
import type { IconName } from "./ui";

const REMOTE = { id: "remote", label: "Remote", icon: "cast" } as const;
const STATS = { id: "stats", label: "Stats", icon: "monitoring" } as const;
const SETTINGS = { id: "settings", label: "Settings", icon: "settings" } as const;

function destinations(): { id: Tab; label: string; icon: IconName }[] {
  return statsVisible() ? [REMOTE, STATS, SETTINGS] : [REMOTE, SETTINGS];
}

/** A navigation bar on a phone, a rail where there is room (the CSS decides). */
export function Nav() {
  return (
    <nav class="nav" aria-label="Sections">
      {destinations().map((d) => (
        <button key={d.id} type="button" class="nav-item" aria-current={tab.value === d.id ? "page" : undefined}
          onClick={() => go(d.id)}>
          <span class="nav-pill state"><Icon name={d.icon} /></span>
          <span class="nav-label md-label-medium">{d.label}</span>
        </button>
      ))}
    </nav>
  );
}
