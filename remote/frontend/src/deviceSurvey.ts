import { effect, signal, untracked } from "@preact/signals";
import { ApiError, api } from "./api";
import { failureOf, state, wsStatus } from "./session";
import type { Diagnostics } from "./types";

/** How long after one answer a running survey is asked again. */
export const SURVEY_POLL_MS = 1000;
/** How long a question or a command may go unanswered before it counts as failed. */
export const SURVEY_DEADLINE_MS = 10_000;

/** The device survey as the server last told it, or null before it has. */
export const deviceSurvey = signal<Diagnostics | null>(null);
/** Why the server could not be asked, until it can again. */
export const surveyProblem = signal<string | null>(null);
/** A start or stop the server has not answered yet. */
export const surveyCommand = signal<"start" | "stop" | null>(null);

/** Each question gets a number; an answer to any but the newest is stale. */
let asked = 0;
let inFlight: AbortController | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let watchers = 0;
/** A question wanted while a command was out: asked once the command is answered,
 * so no read can cross a command and land after it. */
let deferred = false;
let unfollow: (() => void) | null = null;

/** The page, where there is one to watch (not in tests under plain Node). */
const page = (): Document | null => (typeof document === "undefined" ? null : document);

/** Ask again in a second while a survey runs, something shows it, and the page is in view. */
function schedule(): void {
  clearTimeout(timer);
  timer = undefined;
  if (watchers > 0 && deviceSurvey.value?.state === "running" && !page()?.hidden) {
    timer = setTimeout(() => void refresh(), SURVEY_POLL_MS);
  }
}

function settle(found: Diagnostics): void {
  deviceSurvey.value = found;
  surveyProblem.value = null;
  schedule();
}

/** `call`, failed when the server has not answered within the deadline. */
function bounded<T>(control: AbortController, call: (signal: AbortSignal) => Promise<T>): Promise<T> {
  let deadline: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, reject) => {
    deadline = setTimeout(() => {
      control.abort();
      reject(new ApiError(0, "The server did not answer in time"));
    }, SURVEY_DEADLINE_MS);
  });
  return Promise.race([call(control.signal), late]).finally(() => clearTimeout(deadline));
}

/** Ask the server where the survey is; a question already out is dropped, and
 * one wanted while a command is out waits for the command's answer. */
export async function refresh(): Promise<void> {
  if (surveyCommand.peek() !== null) {
    deferred = true;
    return;
  }
  inFlight?.abort();
  const mine = ++asked;
  const control = new AbortController();
  inFlight = control;
  try {
    const found = await bounded(control, (signal) => api.diagnostics(signal));
    if (mine === asked) settle(found);
  } catch (e) {
    if (mine !== asked) return; // asked again since, or nobody is watching
    surveyProblem.value = failureOf(e);
    schedule();
  } finally {
    if (inFlight === control) inFlight = null;
  }
}

async function command(which: "start" | "stop"): Promise<string | null> {
  if (surveyCommand.value !== null) return null;
  surveyCommand.value = which;
  // nothing asked before this, or due while it is out, can overwrite its answer
  clearTimeout(timer);
  timer = undefined;
  inFlight?.abort();
  inFlight = null;
  deferred = false;
  const mine = ++asked;
  let found: Diagnostics | null = null;
  let why: string | null = null;
  try {
    found = await bounded(new AbortController(), (signal) =>
      which === "start" ? api.startDiagnostics(signal) : api.cancelDiagnostics(signal),
    );
  } catch (e) {
    why = failureOf(e);
  }
  surveyCommand.value = null;
  const again = deferred;
  deferred = false;
  if (found === null) {
    void refresh(); // the server said no, or did not answer: show where it really is
    return why;
  }
  if (mine === asked) settle(found);
  if (again) void refresh();
  return null;
}

/** Start a survey; the reason it could not, or null. */
export const startSurvey = (): Promise<string | null> => command("start");
/** Stop the running survey after the test in hand; the reason it could not, or null. */
export const stopSurvey = (): Promise<string | null> => command("stop");

function onVisible(): void {
  if (!page()?.hidden) {
    void refresh();
    return;
  }
  clearTimeout(timer); // nobody sees it: no asking until it is shown again
  timer = undefined;
}

/** Whether a survey may start turns on whether something plays, and the server
 * may have moved on while the socket was down: ask again when either changes. */
function followPlayback(): () => void {
  let playing: string | null | undefined;
  let open: boolean | undefined;
  return effect(() => {
    const nowPlaying = state.value?.current?.id ?? null;
    const nowOpen = wsStatus.value === "open";
    const changed = (playing !== undefined && nowPlaying !== playing) || (open === false && nowOpen);
    playing = nowPlaying;
    open = nowOpen;
    if (changed) untracked(() => void refresh());
  });
}

/** Keep the survey fresh while something shows it; returns how to stop. Asks
 * at once, then every second while a survey runs and the page is in view, and
 * again when the page is shown, playback starts or stops, or the socket reconnects. */
export function watchSurvey(): () => void {
  watchers += 1;
  if (watchers === 1) {
    page()?.addEventListener("visibilitychange", onVisible);
    unfollow = followPlayback();
  }
  void refresh();
  return () => {
    watchers -= 1;
    if (watchers > 0) return;
    page()?.removeEventListener("visibilitychange", onVisible);
    unfollow?.();
    unfollow = null;
    clearTimeout(timer);
    timer = undefined;
    inFlight?.abort();
    inFlight = null;
    deferred = false;
    asked += 1; // nothing still out may land after this
  };
}
