export type UrlCheck = "empty" | "valid" | "invalid";

/** Whether `raw` is a link the server can be given. */
export function checkUrl(raw: string): UrlCheck {
  const text = raw.trim();
  if (!text) return "empty";
  try {
    const url = new URL(text);
    if (url.protocol === "magnet:" && url.searchParams.get("xt")) return "valid";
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

/** A video link that also offers a choice of playlist entries. */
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
    return "That does not look like a web link. Paste an http, https or magnet link.";
  }
  return isPlaylistOnly(raw) ? "Choose which videos to add or add them all." : null;
}

/** The listing route treats a watch URL as a single video, even with a list ID. */
export function playlistUrl(raw: string): string {
  const url = new URL(raw);
  const list = url.searchParams.get("list");
  if (!list) return raw;
  if (/(^|\.)youtube\.com$/.test(url.hostname) || url.hostname === "youtu.be") {
    return `https://www.youtube.com/playlist?list=${encodeURIComponent(list)}`;
  }
  url.searchParams.delete("v");
  return url.href;
}
