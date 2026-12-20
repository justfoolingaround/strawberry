export type UrlCheck = "empty" | "valid" | "invalid";

/** Whether `raw` is a web link the server can be given. */
export function checkUrl(raw: string): UrlCheck {
  const text = raw.trim();
  if (!text) return "empty";
  try {
    const url = new URL(text);
    const web = url.protocol === "http:" || url.protocol === "https:";
    return web && url.hostname.length > 0 ? "valid" : "invalid";
  } catch {
    return "invalid";
  }
}

function params(raw: string): URLSearchParams | null {
  try {
    return new URL(raw.trim()).searchParams;
  } catch {
    return null;
  }
}

/** A video link that also names a playlist: the one case where adding the
 * whole playlist is a choice (a link that is only a playlist is added whole). */
export function isVideoInPlaylist(raw: string): boolean {
  const p = params(raw);
  return p?.has("list") === true && p.has("v");
}

export function isPlaylistOnly(raw: string): boolean {
  const p = params(raw);
  return p?.has("list") === true && !p.has("v");
}

/** One line under the link field about what was typed, or null when all is well. */
export function linkNote(raw: string): string | null {
  if (checkUrl(raw) === "invalid" && raw.trim().length > 0) {
    return "That does not look like a web link. It should start with https://";
  }
  return isPlaylistOnly(raw) ? "A playlist: every video in it will be added." : null;
}
