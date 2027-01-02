import clsx from "clsx";
import { useId, useRef, useState } from "preact/hooks";
import { Icon, type IconName } from "./icons";
import { stepIndex } from "./keys";
import { useDismiss } from "./menu";

export interface Option<T extends string> {
  value: T;
  label: string;
  icon?: IconName;
}

/** Segmented buttons for a choice of a few: the selected one shows a check.
 * Native radios, so the arrow keys and focus behave as the platform's do. */
export function Segmented<T extends string>({
  label,
  options,
  value,
  onChange,
  hideCheck,
}: {
  label: string;
  options: Option<T>[];
  value: T;
  onChange: (v: T) => void;
  hideCheck?: boolean;
}) {
  const group = useId();
  return (
    <fieldset class={clsx("segmented", options.length > FEW && "many")}>
      <legend class="sr-only">{label}</legend>
      {options.map((o) => {
        const on = o.value === value;
        return (
          <label key={o.value} class={clsx("seg state", on && "on")}>
            <input
              type="radio"
              class="sr-only"
              name={group}
              value={o.value}
              checked={on}
              onChange={() => onChange(o.value)}
            />
            {on && !hideCheck ? <Icon name="check" /> : o.icon ? <Icon name={o.icon} /> : null}
            <span>{o.label}</span>
          </label>
        );
      })}
    </fieldset>
  );
}

/** A setting you turn on or off: the headline and its explanation, the switch
 * at the end. The whole row is the control. */
export function SwitchRow({
  checked,
  onChange,
  label,
  supporting,
  disabled,
}: {
  checked: boolean;
  onChange: (on: boolean) => void;
  label: string;
  supporting?: string;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-labelledby={`${id}-l`}
      aria-describedby={supporting ? `${id}-s` : undefined}
      disabled={disabled}
      class="li li-action state"
      onClick={() => onChange(!checked)}
    >
      <span class="li-text">
        <span id={`${id}-l`} class="md-body-large">
          {label}
        </span>
        {supporting && (
          <span id={`${id}-s`} class="md-body-medium li-supporting">
            {supporting}
          </span>
        )}
      </span>
      <span class={clsx("switch", checked && "on")} aria-hidden="true">
        <span class="switch-handle">{checked && <Icon name="check" />}</span>
      </span>
    </button>
  );
}

/** More options than this and a narrow control drops its decorative icons. */
const FEW = 3;

const OPENING_KEYS = ["ArrowDown", "ArrowUp", "Enter", " "];

/** An exposed dropdown menu: the field shows the choice, a menu lists them. */
export function Select<T extends string>({
  label,
  value,
  options,
  onChange,
  supporting,
}: {
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (v: T) => void;
  supporting?: string;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const selected = Math.max(
    0,
    options.findIndex((o) => o.value === value),
  );
  useDismiss(open, root, () => setOpen(false));

  const show = () => {
    setActive(selected);
    setOpen(true);
  };
  const pick = (i: number) => {
    const chosen = options[i];
    if (chosen) onChange(chosen.value);
    setOpen(false);
    button.current?.focus();
  };
  const key = (e: KeyboardEvent) => {
    if (!open) {
      if (!OPENING_KEYS.includes(e.key)) return;
      e.preventDefault();
      show();
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      pick(active);
    } else if (e.key === "Tab") {
      setOpen(false);
    } else {
      const to = stepIndex(e.key, active, options.length);
      if (to === null) return;
      e.preventDefault();
      setActive(to);
    }
  };

  return (
    <div class="select" ref={root}>
      <button
        ref={button}
        type="button"
        class={clsx("field select-field", open && "open")}
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-labelledby={`${id}-l ${id}-v`}
        aria-activedescendant={open ? `${id}-o${active}` : undefined}
        aria-describedby={supporting ? `${id}-s` : undefined}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={key}
      >
        <span class="field-box">
          <span id={`${id}-l`} class="select-label">
            {label}
          </span>
          <span id={`${id}-v`} class="select-value md-body-large">
            {options[selected]?.label ?? ""}
          </span>
          <Icon name="arrow_drop_down" class="select-arrow" />
        </span>
      </button>
      {supporting && (
        <p id={`${id}-s`} class="field-note md-body-small">
          {supporting}
        </p>
      )}
      {open && (
        <div id={`${id}-list`} class="menu" role="listbox" aria-label={label}>
          {options.map((o, i) => (
            <button
              key={o.value}
              id={`${id}-o${i}`}
              type="button"
              role="option"
              tabIndex={-1}
              aria-selected={i === selected}
              class={clsx("menu-item state", i === active && "active", i === selected && "selected")}
              onPointerEnter={() => setActive(i)}
              onClick={() => pick(i)}
            >
              {i === selected ? <Icon name="check" /> : <span class="menu-gap" />}
              <span class="md-body-large">{o.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Up to this many choices sit side by side; more go in a dropdown. */
const SEGMENTED_MAX = 4;

/** Segmented buttons for a few options, a dropdown for many. */
export function Choice<T extends string>(props: {
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (v: T) => void;
}) {
  return props.options.length <= SEGMENTED_MAX ? <Segmented {...props} /> : <Select {...props} />;
}
