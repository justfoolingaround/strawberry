import clsx from "clsx";
import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Icon, type IconName } from "./icons";

/** A banner under the top bar: something the whole screen depends on. */
export function Banner({
  icon,
  children,
  tone = "error",
  action,
}: {
  icon: IconName;
  children: ComponentChildren;
  tone?: "error" | "info";
  action?: ComponentChildren;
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
export function EmptyState({
  icon,
  title,
  children,
  action,
}: {
  icon: IconName;
  title: string;
  children: ComponentChildren;
  action?: ComponentChildren;
}) {
  return (
    <div class="empty-state">
      <span class="empty-icon">
        <Icon name={icon} />
      </span>
      <h3 class="md-title-large">{title}</h3>
      <p class="md-body-medium">{children}</p>
      {action}
    </div>
  );
}

function AvatarImage({ src, fallback }: { src: string; fallback: ComponentChildren }) {
  const [failed, setFailed] = useState(false);
  return failed ? (
    fallback
  ) : (
    <img
      src={src}
      alt=""
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      onError={() => setFailed(true)}
    />
  );
}

/** A server's icon or a person's picture; the initial or a glyph stands in when
 * there is none or it does not load. It sends no referrer: Discord's picture
 * host has no need to learn where this server is. */
export function Avatar({ src, children }: { src?: string | null; children: ComponentChildren }) {
  return (
    <span class="avatar" aria-hidden="true">
      {src ? <AvatarImage key={src} src={src} fallback={children} /> : children}
    </span>
  );
}

/** A video's picture is wide, a cover is square: the tile takes the shape of what it shows. */
const WIDE_FROM = 1.2;

/** A picture of what is playing, over a tonal tile that stands in until there
 * is one (and when there never is). */
export function Artwork({
  name,
  class: cls,
  src,
  blur,
}: {
  name?: string | undefined;
  class?: string;
  src?: string | null;
  /** hide the picture behind a blur: it is from an adult source */
  blur?: boolean;
}) {
  const [shape, setShape] = useState<"square" | "wide">("square");
  return (
    <span
      class={clsx("artwork", cls, blur && "artwork-blur")}
      data-shape={src ? shape : "square"}
      style={name ? { viewTransitionName: name } : undefined}
      aria-hidden="true"
    >
      <Icon name="music_note" />
      {src && (
        <img
          key={src}
          src={src}
          alt=""
          decoding="async"
          onLoad={(e) => {
            const { naturalWidth: w, naturalHeight: h } = e.currentTarget;
            setShape(w > h * WIDE_FROM ? "wide" : "square");
          }}
        />
      )}
    </span>
  );
}

/** A group of settings under a heading, on one tonal surface. */
export function Group({
  title,
  action,
  children,
}: {
  title: string;
  action?: ComponentChildren;
  children: ComponentChildren;
}) {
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

/** One setting: its name, what it does, and the control. */
export function Setting({
  label,
  supporting,
  children,
}: {
  label: string;
  supporting: string;
  children: ComponentChildren;
}) {
  return (
    <div class="setting">
      <div class="setting-text">
        <span class="md-title-medium">{label}</span>
        <span class="md-body-medium li-supporting">{supporting}</span>
      </div>
      {children}
    </div>
  );
}
