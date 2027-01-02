import type { SearchHit } from "./types";

export type SearchPhase =
  | { kind: "idle" }
  | ({ source: string; query: string } & (
      | { kind: "loading" }
      | { kind: "failed"; message: string }
      | { kind: "done"; results: SearchHit[] }
    ));

/** Only results for the field's current source and words can be queued. */
export function searchView(answer: SearchPhase, source: string, query: string) {
  const phase: SearchPhase =
    answer.kind !== "idle" && answer.source === source && answer.query === query ? answer : { kind: "idle" };
  return { phase, current: phase.kind === "done", results: phase.kind === "done" ? phase.results : [] };
}

/** Whether the words still have to be sent: not when this very question already has
 * an answer, or is being answered (coming back to the screen keeps what it found). */
export function needsAsking(answer: SearchPhase, source: string, query: string): boolean {
  return searchView(answer, source, query).phase.kind === "idle";
}
