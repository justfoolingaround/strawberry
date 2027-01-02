import * as v from "valibot";
import { endpoint } from "./base";
import { auth, refetchState, setState, wsStatus } from "./session";
import { notify, toast } from "./toasts";
import { type WsMessage, WsMessageSchema } from "./types";

let socket: WebSocket | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let attempt = 0;
let everOpened = false;
let wanted = false;
/** Whether it was already said that the server sends what this page does not know. */
let warned = false;

const BACKOFF_FIRST_MS = 500;
const BACKOFF_MAX_MS = 10_000;
/** The server closes with this when the session is not signed in. */
const CLOSE_UNAUTHORIZED = 4401;
/** What a browser reports for a connection that ended without a close frame. */
const CLOSE_ABNORMAL = 1006;

/** Backoff delay in ms: 0.5s doubling up to 10s. */
export function backoff(n: number): number {
  return Math.min(BACKOFF_MAX_MS, BACKOFF_FIRST_MS * 2 ** n);
}

export function startSocket(): void {
  wanted = true;
  everOpened = false;
  attempt = 0;
  open();
}

export function stopSocket(): void {
  wanted = false;
  clearTimeout(timer);
  socket?.close();
  socket = null;
}

/** A pushed message, or null when it is not one of the documented JSON ones. */
function parseMessage(data: unknown): WsMessage | null {
  if (typeof data !== "string") return null;
  try {
    const parsed = v.safeParse(WsMessageSchema, JSON.parse(data));
    return parsed.success ? parsed.output : null;
  } catch {
    return null; // not JSON
  }
}

/** Act on one pushed message. One this page does not know means the server is
 * newer than the page: said once, not dropped in silence. */
export function receive(data: unknown): void {
  const msg = parseMessage(data);
  if (msg?.type === "state") setState(msg.state);
  else if (msg?.type === "notice") notify(msg);
  else if (!warned) {
    warned = true;
    toast("The server sent an update this page does not know. Reload to update it.", "error");
  }
}

function open(): void {
  if (!wanted) return;
  wsStatus.value = "connecting";
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}${endpoint("/ws")}`);
  socket = ws;
  ws.onopen = () => {
    wsStatus.value = "open";
    attempt = 0;
    // the first message is a fresh state anyway; after a gap, re-fetch to be sure
    if (everOpened) void refetchState();
    everOpened = true;
  };
  ws.onmessage = (ev) => receive(ev.data);
  ws.onclose = (ev) => {
    if (socket !== ws) return;
    socket = null;
    wsStatus.value = "closed";
    if (ev.code === CLOSE_UNAUTHORIZED) {
      auth.value = "out";
      return;
    }
    if (!wanted) return;
    timer = setTimeout(open, backoff(attempt++));
    // A handshake rejected with 401 looks like 1006 to the browser: probing
    // /api/state lets the 401 handler flip us to the login screen.
    if (!everOpened || ev.code === CLOSE_ABNORMAL) void refetchState();
  };
  ws.onerror = () => {
    /* onclose follows */
  };
}
