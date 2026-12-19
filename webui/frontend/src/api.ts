import { endpoint } from "./base";
import type { Directory, Info, Listing, SettingsUpdate, State, Stats } from "./types";

export class ApiError extends Error {
  constructor(public status: number, public detail: string) {
    super(detail);
    this.name = "ApiError";
  }
}

let unauthorizedHandler: () => void = () => {};
export function setUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(endpoint(path), {
      method,
      credentials: "same-origin",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Network error: cannot reach the server");
  }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`.trim();
    try {
      const j = await res.json();
      if (j && typeof j.detail === "string") detail = j.detail;
      else if (j && j.detail !== undefined) detail = JSON.stringify(j.detail);
    } catch {
      /* non-JSON error body */
    }
    // A wrong password on /login is also 401; the login form shows its own error.
    if (res.status === 401 && path !== "/login") unauthorizedHandler();
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const post = <T = State>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
const enc = encodeURIComponent;

/** The picture of what is playing, or null if there is none. Never throws:
 * artwork is a nicety, and a miss is not worth an error toast. */
async function artwork(): Promise<Blob | null> {
  try {
    const res = await fetch(endpoint("/artwork.jpg"), { credentials: "same-origin", cache: "no-store" });
    if (res.status === 401) unauthorizedHandler();
    if (res.status !== 200) return null;
    return await res.blob();
  } catch {
    return null;
  }
}

export const api = {
  artwork,
  login: (password: string) => post<void>("/login", { password }),
  logout: () => post<void>("/logout"),
  info: () => request<Info>("GET", "/info"),
  stats: () => request<Stats>("GET", "/stats"),
  state: () => request<State>("GET", "/state"),
  directory: () => request<Directory>("GET", "/directory"),
  files: (path: string) => request<Listing>("GET", `/files?path=${enc(path)}`),
  /** A DM or group chat has no guild: leave it out. */
  join: (channel_id: string, guild_id?: string | null) =>
    post("/voice/join", { channel_id, guild_id: guild_id ?? null }),
  leave: () => post("/voice/leave"),
  /** go back to the channel of the last session and carry on with its queue */
  resumeSession: () => post("/session/resume"),
  settings: (s: SettingsUpdate) => post("/settings", s),
  enqueue: (req: { url?: string; file?: string; title?: string; play_next?: boolean; playlist?: boolean }) =>
    post("/queue", req),
  remove: (id: string) => request<State>("DELETE", `/queue/${enc(id)}`),
  move: (id: string, to: number) => post(`/queue/${enc(id)}/move`, { to }),
  clear: () => post("/queue/clear"),
  play: () => post("/player/play"),
  pause: () => post("/player/pause"),
  resume: () => post("/player/resume"),
  stop: () => post("/player/stop"),
  skip: () => post("/player/skip"),
  seek: (b: { position: number } | { delta: number }) => post("/player/seek", b),
};
