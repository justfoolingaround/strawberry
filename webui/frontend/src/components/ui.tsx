import type { ButtonHTMLAttributes, ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";
import { ICON_PATHS } from "../icons.generated";
import type { IconName } from "../icons.generated";

export type { IconName };

export function Icon({ name, class: cls }: { name: IconName; class?: string }) {
  return (
    <svg class={`icon${cls ? ` ${cls}` : ""}`} viewBox="0 -960 960 960" aria-hidden="true" focusable="false">
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

/** Circular indeterminate progress. `label` is what a screen reader hears. */
export function Loading({ label, small }: { label?: string; small?: boolean }) {
  return (
    <svg class={`loading${small ? " small" : ""}`} viewBox="0 0 48 48" role={label ? "progressbar" : undefined}
      aria-label={label} aria-hidden={label ? undefined : true} focusable="false">
      <circle class="loading-arc" cx="24" cy="24" r="18" fill="none" />
    </svg>
  );
}

// -- buttons -----------------------------------------------------------------

type Variant = "filled" | "tonal" | "outlined" | "text";
type ButtonProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "icon"> & {
  variant?: Variant;
  icon?: IconName;
  /** a destructive action: the error colours, never only a colour (it has words) */
  danger?: boolean;
  loading?: boolean;
};

export function Button({ variant = "text", icon, danger, loading, children, class: cls, disabled, ...rest }: ButtonProps) {
  return (
    <button type="button" {...rest} disabled={disabled || loading} aria-busy={loading || undefined}
      class={`btn btn-${variant}${danger ? " danger" : ""} state${cls ? ` ${cls}` : ""}`}>
      {loading ? <Loading small /> : icon ? <Icon name={icon} /> : null}
      <span>{children}</span>
    </button>
  );
}

type IconButtonProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "icon" | "label"> & {
  icon: IconName;
  /** required: an icon on its own has no name */
  label: string;
  tone?: "standard" | "tonal" | "filled";
  danger?: boolean;
  pressed?: boolean;
  size?: "default" | "large";
};

/** A 48dp target around a 40dp (or larger) circle that carries the colour. */
export function IconButton({ icon, label, tone = "standard", danger, pressed, size = "default", class: cls, ...rest }: IconButtonProps) {
  return (
    <button type="button" aria-label={label} title={label} aria-pressed={pressed} {...rest}
      class={`target icon-btn tone-${tone}${danger ? " danger" : ""}${size === "large" ? " large" : ""}${cls ? ` ${cls}` : ""}`}>
      <span class="layer"><Icon name={icon} /></span>
    </button>
  );
}

/** An assist/filter/input chip: a 32dp chip in a 48dp target. */
export function Chip({ icon, trailing, children, selected, class: cls, ...rest }: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "icon"> & {
  icon?: IconName; trailing?: IconName; selected?: boolean;
}) {
  return (
    <button type="button" aria-pressed={selected} {...rest} class={`target chip-target${cls ? ` ${cls}` : ""}`}>
      <span class={`layer chip${selected ? " selected" : ""}`}>
        {selected ? <Icon name="check" /> : icon ? <Icon name={icon} /> : null}
        <span>{children}</span>
        {trailing && <Icon name={trailing} />}
      </span>
    </button>
  );
}

export function Fab({ icon, label, extended = true, ...rest }: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "icon" | "label"> & {
  icon: IconName; label: string; extended?: boolean;
}) {
  return (
    <button type="button" {...rest} aria-label={extended ? undefined : label} title={label}
      class={`fab state${extended ? " extended" : ""}${rest.class ? ` ${rest.class}` : ""}`}>
      <Icon name={icon} />
      {extended && <span>{label}</span>}
    </button>
  );
}

// -- selection ---------------------------------------------------------------

export interface Option<T extends string> { value: T; label: string; icon?: IconName }

/** Segmented buttons for a choice of a few: the selected one shows a check. */
export function Segmented<T extends string>({ label, options, value, onChange, hideCheck }: {
  label: string; options: Option<T>[]; value: T; onChange: (v: T) => void; hideCheck?: boolean;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const key = (e: KeyboardEvent, i: number) => {
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = (i + step + options.length) % options.length;
    refs.current[next]?.focus();
    onChange(options[next].value);
  };
  return (
    <div class="segmented" role="radiogroup" aria-label={label}>
      {options.map((o, i) => {
        const on = o.value === value;
        return (
          <button key={o.value} type="button" role="radio" aria-checked={on} tabIndex={on ? 0 : -1}
            ref={(el) => { refs.current[i] = el; }} class={`seg state${on ? " on" : ""}`}
            onClick={() => onChange(o.value)} onKeyDown={(e) => key(e, i)}>
            {on && !hideCheck ? <Icon name="check" /> : o.icon ? <Icon name={o.icon} /> : null}
            <span>{o.label}</span>
          </button>
        );
      })}
    </div>
  );
}

/** A setting you turn on or off: the headline and its explanation, the switch
 * at the end. The whole row is the control. */
export function SwitchRow({ checked, onChange, label, supporting, disabled }: {
  checked: boolean; onChange: (on: boolean) => void; label: string; supporting?: string; disabled?: boolean;
}) {
  const id = useId();
  return (
    <button type="button" role="switch" aria-checked={checked} aria-labelledby={`${id}-l`}
      aria-describedby={supporting ? `${id}-s` : undefined} disabled={disabled}
      class="li li-action state" onClick={() => onChange(!checked)}>
      <span class="li-text">
        <span id={`${id}-l`} class="md-body-large">{label}</span>
        {supporting && <span id={`${id}-s`} class="md-body-medium li-supporting">{supporting}</span>}
      </span>
      <span class={`switch${checked ? " on" : ""}`} aria-hidden="true">
        <span class="switch-handle">{checked && <Icon name="check" />}</span>
      </span>
    </button>
  );
}

// -- text field --------------------------------------------------------------

export function TextField({ id, label, value, onInput, error, supporting, leading, type = "text", inputMode, placeholder, autoFocus, autoComplete, required }: {
  id: string; label: string; value: string; onInput: (v: string) => void;
  error?: string | null; supporting?: string; leading?: IconName;
  type?: "text" | "url" | "password"; inputMode?: "url" | "text"; placeholder?: string; autoFocus?: boolean; autoComplete?: string; required?: boolean;
}) {
  const note = error ?? supporting;
  return (
    <div class={`field${error ? " invalid" : ""}`}>
      <div class="field-box">
        {leading && <Icon name={leading} class="field-icon" />}
        <input id={id} type={type as "text"} inputMode={inputMode} value={value} placeholder={placeholder ?? " "} autoFocus={autoFocus}
          autoComplete={autoComplete} required={required} aria-invalid={error ? true : undefined}
          aria-describedby={note ? `${id}-note` : undefined}
          onInput={(e) => onInput((e.target as HTMLInputElement).value)} />
        <label for={id}>{label}</label>
        {error && <Icon name="error" class="field-error-icon" />}
      </div>
      {note && <p id={`${id}-note`} class="field-note md-body-small" role={error ? "alert" : undefined}>{note}</p>}
    </div>
  );
}

// -- popups ------------------------------------------------------------------

/** Close a popup on Escape or a press outside it. */
function useDismiss(open: boolean, ref: { current: HTMLElement | null }, close: () => void) {
  useEffect(() => {
    if (!open) return;
    const down = (e: PointerEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) close(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
    document.addEventListener("pointerdown", down);
    document.addEventListener("keydown", key, true);
    return () => { document.removeEventListener("pointerdown", down); document.removeEventListener("keydown", key, true); };
  }, [open]);
}

/** An exposed dropdown menu: the field shows the choice, a menu lists them. */
export function Select<T extends string>({ label, value, options, onChange, supporting }: {
  label: string; value: T; options: Option<T>[]; onChange: (v: T) => void; supporting?: string;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const selected = Math.max(0, options.findIndex((o) => o.value === value));
  useDismiss(open, root, () => setOpen(false));

  const show = () => { setActive(selected); setOpen(true); };
  const pick = (i: number) => { onChange(options[i].value); setOpen(false); button.current?.focus(); };
  const key = (e: KeyboardEvent) => {
    if (!open) {
      if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) { e.preventDefault(); show(); }
      return;
    }
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => (a + 1) % options.length); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => (a - 1 + options.length) % options.length); }
    else if (e.key === "Home") { e.preventDefault(); setActive(0); }
    else if (e.key === "End") { e.preventDefault(); setActive(options.length - 1); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(active); }
    else if (e.key === "Tab") setOpen(false);
  };
  const shown = options[selected];
  return (
    <div class="select" ref={root}>
      <button ref={button} type="button" class={`field select-field${open ? " open" : ""}`} role="combobox"
        aria-haspopup="listbox" aria-expanded={open} aria-controls={`${id}-list`} aria-labelledby={`${id}-l ${id}-v`}
        aria-activedescendant={open ? `${id}-o${active}` : undefined}
        aria-describedby={supporting ? `${id}-s` : undefined}
        onClick={() => (open ? setOpen(false) : show())} onKeyDown={key}>
        <span class="field-box">
          <span id={`${id}-l`} class="select-label">{label}</span>
          <span id={`${id}-v`} class="select-value md-body-large">{shown?.label ?? ""}</span>
          <Icon name="arrow_drop_down" class="select-arrow" />
        </span>
      </button>
      {supporting && <p id={`${id}-s`} class="field-note md-body-small">{supporting}</p>}
      {open && (
        <ul id={`${id}-list`} class="menu" role="listbox" aria-label={label}>
          {options.map((o, i) => (
            <li key={o.value} id={`${id}-o${i}`} role="option" aria-selected={i === selected}
              class={`menu-item state${i === active ? " active" : ""}${i === selected ? " selected" : ""}`}
              onPointerEnter={() => setActive(i)} onClick={() => pick(i)}>
              {i === selected ? <Icon name="check" /> : <span class="menu-gap" />}
              <span class="md-body-large">{o.label}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export interface MenuEntry { label: string; icon?: IconName; danger?: boolean; onSelect: () => void }

/** A menu opened from a trigger; `render` draws the trigger. */
export function MenuButton({ label, entries, render }: {
  label: string; entries: MenuEntry[];
  render: (props: { onClick: () => void; "aria-haspopup": "menu"; "aria-expanded": boolean }) => ComponentChildren;
}) {
  const root = useRef<HTMLDivElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const [open, setOpen] = useState(false);
  // Escape and outside presses close it; focus goes back to what opened it
  const wasOpen = useRef(false);
  useDismiss(open, root, () => setOpen(false));
  useEffect(() => {
    if (open) items.current[0]?.focus();
    else if (wasOpen.current) root.current?.querySelector<HTMLElement>("[aria-haspopup]")?.focus();
    wasOpen.current = open;
  }, [open]);
  const key = (e: KeyboardEvent, i: number) => {
    const n = entries.length;
    if (e.key === "ArrowDown") { e.preventDefault(); items.current[(i + 1) % n]?.focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items.current[(i - 1 + n) % n]?.focus(); }
    else if (e.key === "Tab") setOpen(false);
  };
  return (
    <div class="menu-anchor" ref={root}>
      {render({ onClick: () => setOpen((o) => !o), "aria-haspopup": "menu", "aria-expanded": open })}
      {open && (
        <div class="menu" role="menu" aria-label={label}>
          {entries.map((m, i) => (
            <button key={m.label} type="button" role="menuitem" ref={(el) => { items.current[i] = el; }}
              class={`menu-item state${m.danger ? " danger" : ""}`} onKeyDown={(e) => key(e, i)}
              onClick={() => { setOpen(false); m.onSelect(); }}>
              {m.icon ? <Icon name={m.icon} /> : <span class="menu-gap" />}
              <span class="md-body-large">{m.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// -- dialogs and sheets ------------------------------------------------------

/** A modal surface on the platform's own `<dialog>`: focus is trapped, Escape
 * closes, the page behind is inert. Content is mounted only while open, so a
 * form starts fresh every time. */
function Modal({ open, onClose, className, label, children }: {
  open: boolean; onClose: () => void; className: string; label: string; children: ComponentChildren;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    else if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} class={className} aria-label={label}
      onCancel={(e) => { e.preventDefault(); onClose(); }}
      onClick={(e) => { if (e.target === ref.current) onClose(); }}>
      {open && children}
    </dialog>
  );
}

export function Dialog({ open, onClose, title, icon, children, actions, danger }: {
  open: boolean; onClose: () => void; title: string; icon?: IconName; children?: ComponentChildren;
  actions: ComponentChildren; danger?: boolean;
}) {
  return (
    <Modal open={open} onClose={onClose} className={`dialog${danger ? " danger" : ""}`} label={title}>
      {icon && <Icon name={icon} class="dialog-icon" />}
      <h2 class="md-headline-small dialog-title">{title}</h2>
      <div class="dialog-body md-body-medium">{children}</div>
      <div class="dialog-actions">{actions}</div>
    </Modal>
  );
}

/** A modal bottom sheet on a phone, a side sheet where there is room. */
export function Sheet({ open, onClose, title, children, back }: {
  open: boolean; onClose: () => void; title: string; children: ComponentChildren;
  /** a way back to the step before, shown beside the title */
  back?: { label: string; onClick: () => void };
}) {
  return (
    <Modal open={open} onClose={onClose} className="sheet" label={title}>
      <div class="sheet-grip" aria-hidden="true" />
      <header class="sheet-head">
        {back && <IconButton icon="arrow_back" label={back.label} onClick={back.onClick} />}
        <h2 class="md-title-large">{title}</h2>
        <IconButton icon="close" label="Close" onClick={onClose} />
      </header>
      <div class="sheet-body">{children}</div>
    </Modal>
  );
}

/** A banner under the top bar: something the whole screen depends on. */
export function Banner({ icon, children, tone = "error", action }: {
  icon: IconName; children: ComponentChildren; tone?: "error" | "info"; action?: ComponentChildren;
}) {
  return (
    <div class={`banner banner-${tone}`} role="status">
      <Icon name={icon} />
      <p class="md-body-medium">{children}</p>
      {action}
    </div>
  );
}

/** Icon, headline, supporting text and one next step. */
export function EmptyState({ icon, title, children, action }: {
  icon: IconName; title: string; children: ComponentChildren; action?: ComponentChildren;
}) {
  return (
    <div class="empty-state">
      <span class="empty-icon"><Icon name={icon} /></span>
      <h3 class="md-title-large">{title}</h3>
      <p class="md-body-medium">{children}</p>
      {action}
    </div>
  );
}

/** A server's icon or a person's picture; the initial or a glyph stands in when
 * there is none or it does not load. It sends no referrer: Discord's picture
 * host has no need to learn where this server is. */
export function Avatar({ src, children }: { src?: string | null; children: ComponentChildren }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [src]);
  return (
    <span class="avatar" aria-hidden="true">
      {src && !failed
        ? <img src={src} alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onError={() => setFailed(true)} />
        : children}
    </span>
  );
}

/** A picture of what is playing, over a tonal tile that stands in until there
 * is one (and when there never is). A video's picture is wide, a cover is
 * square: the tile takes the shape of what it shows. */
export function Artwork({ name, class: cls, src }: { name?: string; class?: string; src?: string | null }) {
  const [shape, setShape] = useState<"square" | "wide">("square");
  return (
    <span class={`artwork${cls ? ` ${cls}` : ""}`} data-shape={src ? shape : "square"}
      style={name ? { viewTransitionName: name } : undefined} aria-hidden="true">
      <Icon name="music_note" />
      {src && (
        <img key={src} src={src} alt="" decoding="async"
          onLoad={(e) => {
            const { naturalWidth: w, naturalHeight: h } = e.currentTarget;
            setShape(w > h * 1.2 ? "wide" : "square");
          }} />
      )}
    </span>
  );
}

/** A group of settings under a heading, on one tonal surface. */
export function Group({ title, action, children }: { title: string; action?: ComponentChildren; children: ComponentChildren }) {
  return (
    <section class="group" aria-label={title}>
      <div class="group-head">
        <h2 class="md-title-small">{title}</h2>
        {action}
      </div>
      <div class="group-body">{children}</div>
    </section>
  );
}
