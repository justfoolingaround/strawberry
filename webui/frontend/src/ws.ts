import { endpoint } from "./base";
import { auth, refetchState, setState, notify, wsStatus } from "./store";
import type { WsMessage } from "./types";

let socket: WebSocket | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let attempt = 0;
let everOpened = false;
let wanted = false;

/** Backoff delay in ms: 0.5s doubling up to 10s. */
export function backoff(n: number): number {
  return Math.min(10000, 500 * 2 ** n);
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
  ws.onmessage = (ev) => {
    let msg: WsMessage;
    try {
      msg = JSON.parse(ev.data as string) as WsMessage;
    } catch {
      return;
    }
    if (msg.type === "state") setState(msg.state);
    else if (msg.type === "notice") notify(msg);
  };
  ws.onclose = (ev) => {
    if (socket !== ws) return;
    socket = null;
    wsStatus.value = "closed";
    if (ev.code === 4401) {
      auth.value = "out";
      return;
    }
    if (!wanted) return;
    timer = setTimeout(open, backoff(attempt++));
    // A handshake rejected with 401 looks like 1006 to the browser: probing
    // /api/state lets the 401 handler flip us to the login screen.
    if (!everOpened || ev.code === 1006) void refetchState();
  };
  ws.onerror = () => {
    /* onclose follows */
  };
}
