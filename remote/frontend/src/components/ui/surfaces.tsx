import clsx from "clsx";
import type { ComponentChildren } from "preact";
import { useEffect, useLayoutEffect, useRef } from "preact/hooks";
import { IconButton } from "./buttons";
import { Icon, type IconName } from "./icons";

/** Restore focus if the browser lost the opener when dialog contents unmounted. */
export function showDialog<T extends object>(
  dialog: Pick<HTMLDialogElement, "showModal" | "close">,
  page: { readonly activeElement: T | null; readonly body: T },
) {
  const opener = page.activeElement;
  dialog.showModal();
  return () => {
    dialog.close();
    if (opener instanceof HTMLElement && page.activeElement === page.body) opener.focus();
  };
}

/** Mount content only while open so each form starts fresh. */
export function Modal({
  open,
  onClose,
  className,
  label,
  children,
}: {
  open: boolean;
  onClose: () => void;
  className: string;
  label: string;
  children: ComponentChildren;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const d = ref.current;
    if (d && open) return showDialog(d, document);
    return;
  }, [open]);

  const latest = useRef(onClose);
  latest.current = onClose;
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    const outside = (e: MouseEvent) => {
      if (e.target === d) latest.current();
    };
    d.addEventListener("click", outside);
    return () => d.removeEventListener("click", outside);
  }, []);
  return (
    <dialog
      ref={ref}
      class={className}
      aria-label={label}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      {open && children}
    </dialog>
  );
}

export function Dialog({
  open,
  onClose,
  title,
  icon,
  children,
  actions,
  danger,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  icon?: IconName;
  children?: ComponentChildren;
  actions: ComponentChildren;
  danger?: boolean;
}) {
  return (
    <Modal open={open} onClose={onClose} className={clsx("dialog", danger && "danger")} label={title}>
      {icon && <Icon name={icon} class="dialog-icon" />}
      <h2 class="md-headline-small dialog-title">{title}</h2>
      <div class="dialog-body md-body-medium">{children}</div>
      <div class="dialog-actions">{actions}</div>
    </Modal>
  );
}

/** A modal bottom sheet on a phone, a side sheet where there is room. */
export function Sheet({
  open,
  onClose,
  title,
  children,
  back,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ComponentChildren;
  /** a way back to the step before, shown beside the title */
  back?: { label: string; onClick: () => void } | undefined;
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
