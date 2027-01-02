import type { ButtonHTMLAttributes } from "preact";

/** A native button's attributes, with `class` as plain text and `icon`/`label` ours to define. */
type NativeButton = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "class" | "icon" | "label"> & {
  class?: string;
};

import clsx from "clsx";
import { Icon, type IconName, Loading } from "./icons";

type Variant = "filled" | "tonal" | "outlined" | "text";
type ButtonProps = NativeButton & {
  variant?: Variant;
  icon?: IconName;
  /** a destructive action: the error colours, never only a colour (it has words) */
  danger?: boolean;
  loading?: boolean;
};

export function Button({
  variant = "text",
  icon,
  danger,
  loading,
  children,
  class: cls,
  disabled,
  ...rest
}: ButtonProps) {
  return (
    <button
      type="button"
      {...rest}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      class={clsx("btn", `btn-${variant}`, danger && "danger", "state", cls)}
    >
      {loading ? <Loading small /> : icon ? <Icon name={icon} /> : null}
      <span>{children}</span>
    </button>
  );
}

type IconButtonProps = NativeButton & {
  icon: IconName;
  /** required: an icon on its own has no name */
  label: string;
  tone?: "standard" | "tonal" | "filled";
  danger?: boolean;
  pressed?: boolean;
  size?: "default" | "large";
};

/** A 48dp target around a 40dp (or larger) circle that carries the colour. */
export function IconButton({
  icon,
  label,
  tone = "standard",
  danger,
  pressed,
  size = "default",
  class: cls,
  ...rest
}: IconButtonProps) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={pressed}
      {...rest}
      class={clsx("target icon-btn", `tone-${tone}`, danger && "danger", size === "large" && "large", cls)}
    >
      <span class="layer">
        <Icon name={icon} />
      </span>
    </button>
  );
}

type ChipProps = NativeButton & {
  icon?: IconName;
  trailing?: IconName;
  selected?: boolean;
};

/** An assist/filter/input chip: a 32dp chip in a 48dp target. */
export function Chip({ icon, trailing, children, selected, class: cls, ...rest }: ChipProps) {
  return (
    <button type="button" aria-pressed={selected} {...rest} class={clsx("target chip-target", cls)}>
      <span class={clsx("layer chip", selected && "selected")}>
        {selected ? <Icon name="check" /> : icon ? <Icon name={icon} /> : null}
        <span>{children}</span>
        {trailing && <Icon name={trailing} />}
      </span>
    </button>
  );
}
