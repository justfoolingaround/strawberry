import clsx from "clsx";
import type { IconName } from "../../icons.generated";
import { ICON_PATHS } from "../../icons.generated";

export type { IconName };

export function Icon({ name, class: cls }: { name: IconName; class?: string }) {
  return (
    <svg class={clsx("icon", cls)} viewBox="0 -960 960 960" aria-hidden="true" focusable="false">
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

/** An icon an extension brought: its path data, in the box it was drawn for. The
 * server only sends path commands, and it is painted in the page's own colour. */
export function Glyph({ icon, class: cls }: { icon: { path: string; viewbox: string }; class?: string }) {
  return (
    <svg class={clsx("icon", cls)} viewBox={icon.viewbox} aria-hidden="true" focusable="false">
      <path d={icon.path} />
    </svg>
  );
}

/** Circular indeterminate progress. `label` is what a screen reader hears. */
export function Loading({ label, small }: { label?: string; small?: boolean }) {
  return (
    <svg
      class={clsx("loading", small && "small")}
      viewBox="0 0 48 48"
      role={label ? "progressbar" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      focusable="false"
    >
      <circle class="loading-arc" cx="24" cy="24" r="18" fill="none" />
    </svg>
  );
}
