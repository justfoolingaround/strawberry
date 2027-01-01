import { signal } from "@preact/signals";
import { api } from "./api";
import { failureOf } from "./session";
import type { Diagnostics } from "./types";

/** How long after one answer a running survey is asked again. */
export const SURVEY_POLL_MS = 1000;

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

function settle(found: Diagnostics): void {
  deviceSurvey.value = found;
  surveyProblem.value = null;
  clearTimeout(timer);
  timer = undefined;
  if (found.state === "running" && watchers > 0) {
    timer = setTimeout(() => void refresh(), SURVEY_POLL_MS);
  }
}

/** Ask the server where the survey is; a question already out is dropped. */
export async function refresh(): Promise<void> {
  inFlight?.abort();
  const mine = ++asked;
  const control = new AbortController();
  inFlight = control;
  try {
    const found = await api.diagnostics(control.signal);
    if (mine === asked) settle(found);
  } catch (e) {
    if (mine !== asked) return; // asked again since, or nobody is watching
    surveyProblem.value = failureOf(e);
    clearTimeout(timer);
    timer = undefined;
    if (deviceSurvey.value?.state === "running" && watchers > 0) {
      timer = setTimeout(() => void refresh(), SURVEY_POLL_MS);
    }
  } finally {
    if (inFlight === control) inFlight = null;
  }
}

async function command(which: "start" | "stop"): Promise<string | null> {
  if (surveyCommand.value !== null) return null;
  surveyCommand.value = which;
  inFlight?.abort();
  const mine = ++asked; // whatever was asked before this cannot overwrite it
  try {
    const found = await (which === "start" ? api.startDiagnostics() : api.cancelDiagnostics());
    if (mine === asked) settle(found);
    return null;
  } catch (e) {
    void refresh(); // the server said no: show where it really is
    return failureOf(e);
  } finally {
    surveyCommand.value = null;
  }
}

/** Start a survey; the reason it could not, or null. */
export const startSurvey = (): Promise<string | null> => command("start");
/** Stop the running survey after the test in hand; the reason it could not, or null. */
export const stopSurvey = (): Promise<string | null> => command("stop");

function onVisible(): void {
  if (!document.hidden) void refresh();
}

/** The page, where there is one to watch (not in tests under plain Node). */
const page = (): Document | null => (typeof document === "undefined" ? null : document);

/** Keep the survey fresh while something shows it; returns how to stop. Asks
 * at once, then every second while a survey runs, and again when the page is
 * shown after being hidden. */
export function watchSurvey(): () => void {
  watchers += 1;
  if (watchers === 1) page()?.addEventListener("visibilitychange", onVisible);
  void refresh();
  return () => {
    watchers -= 1;
    if (watchers > 0) return;
    page()?.removeEventListener("visibilitychange", onVisible);
    clearTimeout(timer);
    timer = undefined;
    inFlight?.abort();
    inFlight = null;
    asked += 1; // nothing still out may land after this
  };
}
