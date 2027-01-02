import * as v from "valibot";
import { endpoint } from "./base";
import {
  DiagnosticsSchema,
  DirectorySchema,
  type EnqueueManyRequest,
  ExtensionsSchema,
  InfoSchema,
  type Json,
  LinkListingSchema,
  ListingSchema,
  type Played,
  PlayedSchema,
  SearchSchema,
  SettingsFormSchema,
  type SettingsUpdate,
  StateSchema,
  StatsSchema,
} from "./types";

/** The HTTP status for "sign in first". */
export const UNAUTHORIZED = 401;
const OK = 200;
/** Not the server's status: what this page reports when an answer has the wrong shape. */
const BAD_ANSWER = 502;
const DEFAULT_HISTORY = 50;

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

let unauthorizedHandler: () => void = () => {};
export function setUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

async function send(method: string, path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  const init: RequestInit = { method, credentials: "same-origin" };
  if (signal) init.signal = signal;
  if (body !== undefined) {
    init.headers = JSON_HEADERS;
    init.body = JSON.stringify(body);
  }
  try {
    return await fetch(endpoint(path), init);
  } catch {
    throw new ApiError(0, "Network error: cannot reach the server");
  }
}

/** The `detail` the server gave for a failure, in words. */
function detailOf(body: unknown): string | null {
  if (typeof body !== "object" || body === null || !("detail" in body)) return null;
  const { detail } = body;
  if (typeof detail === "string") return detail;
  return detail === undefined ? null : JSON.stringify(detail);
}

/** Why a request failed: the server's own words, or the status line when it gave none. */
async function failureOf(res: Response): Promise<string> {
  try {
    return detailOf(await res.json()) ?? statusLine(res);
  } catch {
    return statusLine(res); // not a JSON body
  }
}

const statusLine = (res: Response) => `${res.status} ${res.statusText}`.trim();

/** Send a request and return the response, or throw why it failed. */
async function checked(method: string, path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  const res = await send(method, path, body, signal);
  if (!res.ok) {
    // A wrong password on /login is also 401; the login form shows its own error.
    if (res.status === UNAUTHORIZED && path !== "/login") unauthorizedHandler();
    throw new ApiError(res.status, await failureOf(res));
  }
  return res;
}

/** The answer, checked against the shape the server documents. */
async function request<S extends v.GenericSchema>(
  schema: S,
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<v.InferOutput<S>> {
  const parsed = v.safeParse(schema, await (await checked(method, path, body, signal)).json());
  if (!parsed.success)
    throw new ApiError(
      BAD_ANSWER,
      "The server answered in a way this page does not know. Reload to update it.",
    );
  return parsed.output;
}

async function requestEmpty(method: string, path: string, body?: unknown): Promise<void> {
  await checked(method, path, body);
}

const postEmpty = (path: string, body?: unknown) => requestEmpty("POST", path, body ?? {});
const post = (path: string, body?: unknown) => request(StateSchema, "POST", path, body ?? {});
const enc = encodeURIComponent;

/** The picture of what is playing, or null if there is none. Never throws:
 * artwork is a nicety, and a miss is not worth an error toast. */
async function artwork(): Promise<Blob | null> {
  try {
    const res = await fetch(endpoint("/artwork.jpg"), { credentials: "same-origin", cache: "no-store" });
    if (res.status === UNAUTHORIZED) unauthorizedHandler();
    if (res.status !== OK) return null;
    return await res.blob();
  } catch {
    return null;
  }
}

export const api = {
  artwork,
  login: (password: string) => postEmpty("/login", { password }),
  logout: () => postEmpty("/logout"),
  info: () => request(InfoSchema, "GET", "/info"),
  extensions: () => request(ExtensionsSchema, "GET", "/extensions"),
  extensionSettings: (id: string) => request(SettingsFormSchema, "GET", `/extensions/${enc(id)}/settings`),
  saveExtensionSettings: (id: string, values: Record<string, Json>) =>
    request(SettingsFormSchema, "PUT", `/extensions/${enc(id)}/settings`, { values }),
  stats: () => request(StatsSchema, "GET", "/stats"),
  diagnostics: (signal?: AbortSignal) => request(DiagnosticsSchema, "GET", "/diagnostics", undefined, signal),
  /** Survey this machine's encoders and decoders (refused while playing). */
  startDiagnostics: (signal?: AbortSignal) => request(DiagnosticsSchema, "POST", "/diagnostics", {}, signal),
  cancelDiagnostics: (signal?: AbortSignal) =>
    request(DiagnosticsSchema, "DELETE", "/diagnostics", undefined, signal),
  history: (limit = DEFAULT_HISTORY) => request(PlayedSchema, "GET", `/history?limit=${limit}`),
  /** Take one thing out of the history: every time it was played. */
  forgetPlay: (p: Pick<Played, "kind" | "detail">) =>
    requestEmpty("POST", "/history/forget", { kind: p.kind, detail: p.detail }),
  clearHistory: () => requestEmpty("DELETE", "/history"),
  state: () => request(StateSchema, "GET", "/state"),
  search: (query: string, source: string) =>
    request(SearchSchema, "GET", `/search?q=${enc(query)}&source=${enc(source)}`),
  directory: () => request(DirectorySchema, "GET", "/directory"),
  listing: (url: string, signal?: AbortSignal) =>
    request(LinkListingSchema, "GET", `/listing?url=${enc(url)}`, undefined, signal),
  enqueueMany: (req: EnqueueManyRequest) => post("/queue/many", req),
  files: (path: string) => request(ListingSchema, "GET", `/files?path=${enc(path)}`),
  /** A DM or group chat has no guild: leave it out. */
  join: (channel_id: string, guild_id?: string | null) =>
    post("/voice/join", { channel_id, guild_id: guild_id ?? null }),
  leave: () => post("/voice/leave"),
  /** go back to the channel of the last session and carry on with its queue */
  resumeSession: () => post("/session/resume"),
  settings: (s: SettingsUpdate) => post("/settings", s),
  /** `auto`, `off` or a track id of the item playing */
  subtitles: (track: string) => post("/subtitles", { track }),
  enqueue: (req: { url?: string; file?: string; title?: string; play_next?: boolean }) => post("/queue", req),
  remove: (id: string) => request(StateSchema, "DELETE", `/queue/${enc(id)}`),
  move: (id: string, to: number) => post(`/queue/${enc(id)}/move`, { to }),
  clear: () => post("/queue/clear"),
  play: () => post("/player/play"),
  pause: () => post("/player/pause"),
  resume: () => post("/player/resume"),
  stop: () => post("/player/stop"),
  skip: () => post("/player/skip"),
  live: () => post("/player/live"),
  seek: (b: { position: number } | { delta: number }) => post("/player/seek", b),
};
