import { useEffect, useRef } from "preact/hooks";
import { dismissToast, holdToast, type Toast, toasts } from "../toasts";
import type { IconName } from "./ui";
import { Icon, IconButton } from "./ui";

function iconOf(t: Toast): IconName {
  switch (t.kind) {
    case "upnext":
      return "skip_next";
    case "playlist":
      return "queue_music";
    case "queued":
    case "success":
      return "check_circle";
    case "error":
    case "warning":
      return "error";
    default:
      return "info";
  }
}

function Body({ t }: { t: Toast }) {
  if (t.kind === "playlist") {
    return (
      <>
        <strong class="snack-title md-label-large">
          <span class="snack-count" key={t.count}>
            {t.count}
          </span>{" "}
          {t.count === 1 ? "item" : "items"} added to the queue
        </strong>
        <span class="snack-text md-body-medium">{t.message}</span>
      </>
    );
  }
  return (
    <>
      {t.title && <strong class="snack-title md-label-large">{t.title}</strong>}
      <span class="snack-text md-body-medium">{t.message}</span>
    </>
  );
}

/** Snackbars: short messages that arrive, wait, and leave on their own. */
export function Toasts() {
  // a popover lives in the top layer, so a snackbar shows over an open sheet
  const root = useRef<HTMLElement>(null);
  useEffect(() => {
    root.current?.showPopover?.();
  }, []);
  return (
    <section ref={root} class="snacks" popover="manual" aria-label="Messages" aria-live="polite">
      {toasts.value.map((t) => (
        <div key={t.id} class={`snack-wrap${t.leaving ? " leaving" : ""}`}>
          <article
            aria-label={t.title ?? t.message}
            class={`snack snack-${t.level} snack-kind-${t.kind}`}
            onMouseEnter={() => holdToast(t.id, true)}
            onMouseLeave={() => holdToast(t.id, false)}
            onFocusIn={() => holdToast(t.id, true)}
            onFocusOut={() => holdToast(t.id, false)}
          >
            <Icon name={iconOf(t)} class="snack-icon" />
            <div class="snack-body">
              <Body t={t} />
            </div>
            <IconButton
              icon="close"
              label={`Dismiss: ${t.title ?? t.message}`}
              class="snack-close"
              onClick={() => dismissToast(t.id)}
            />
          </article>
        </div>
      ))}
    </section>
  );
}
