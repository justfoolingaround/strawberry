import clsx from "clsx";
import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Icon, type IconName } from "./icons";
import { stepIndex } from "./keys";

/** Close a popup on Escape or a press outside it. */
export function useDismiss(
  open: boolean,
  ref: { readonly current: HTMLElement | null },
  close: () => void,
): void {
  const latest = useRef(close);
  latest.current = close;
  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => {
      if (e.target instanceof Node && !ref.current?.contains(e.target)) latest.current();
    };
    const onEscape = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      latest.current();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", onEscape, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", onEscape, true);
    };
  }, [open, ref]);
}

export interface MenuEntry {
  label: string;
  icon?: IconName;
  danger?: boolean;
  onSelect: () => void;
}

interface TriggerProps {
  onClick: () => void;
  "aria-haspopup": "menu";
  "aria-expanded": boolean;
}

/** A menu opened from a trigger; `render` draws the trigger. */
export function MenuButton({
  label,
  entries,
  render,
  align = "start",
  placement = "below",
}: {
  /** which edge of the trigger the menu lines up with: `end` for a trigger at the right edge */
  align?: "start" | "end";
  /** `above` for a trigger near the bottom of the screen */
  placement?: "below" | "above";
  label: string;
  entries: MenuEntry[];
  render: (props: TriggerProps) => ComponentChildren;
}) {
  const root = useRef<HTMLDivElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const wasOpen = useRef(false);
  const [open, setOpen] = useState(false);
  useDismiss(open, root, () => setOpen(false));

  // focus moves into the menu when it opens, and back to its trigger when it closes
  useEffect(() => {
    if (open) items.current[0]?.focus();
    else if (wasOpen.current) root.current?.querySelector<HTMLElement>("[aria-haspopup]")?.focus();
    wasOpen.current = open;
  }, [open]);

  const key = (e: KeyboardEvent, i: number) => {
    const to = stepIndex(e.key, i, entries.length);
    if (to !== null) {
      e.preventDefault();
      items.current[to]?.focus();
    } else if (e.key === "Tab") {
      setOpen(false);
    }
  };

  return (
    <div class="menu-anchor" ref={root}>
      {render({ onClick: () => setOpen((o) => !o), "aria-haspopup": "menu", "aria-expanded": open })}
      {open && (
        <div
          class={clsx("menu", align === "end" && "menu-end", placement === "above" && "menu-above")}
          role="menu"
          aria-label={label}
        >
          {entries.map((m, i) => (
            <button
              key={m.label}
              type="button"
              role="menuitem"
              ref={(el) => {
                items.current[i] = el;
              }}
              class={clsx("menu-item state", m.danger && "danger")}
              onKeyDown={(e) => key(e, i)}
              onClick={() => {
                setOpen(false);
                m.onSelect();
              }}
            >
              {m.icon ? <Icon name={m.icon} /> : <span class="menu-gap" />}
              <span class="md-body-large">{m.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
