import type { Diagnostics, ProbeResultOut } from "./types";

/** What each encoder and decoder is, in words. */
const NAMES: Record<string, string> = {
  software: "CPU",
  h264_v4l2m2m: "Raspberry Pi VideoCore",
  h264_nvenc: "NVIDIA NVENC",
  h264_qsv: "Intel Quick Sync",
  h264_cuvid: "NVIDIA NVDEC",
};

/** Encoders run by the system's own FFmpeg carry this prefix. */
const SYSTEM_PREFIX = "ffmpeg:";

export function engineName(name: string): string {
  if (name.startsWith(SYSTEM_PREFIX)) {
    return `${engineName(name.slice(SYSTEM_PREFIX.length))} (system FFmpeg)`;
  }
  return NAMES[name] ?? name;
}

export type Tone = "ok" | "warn" | "error" | "busy";

export interface ResultLine {
  title: string;
  /** the outcome in a word or two, so it never rests on colour or an icon alone */
  verdict: string;
  detail: string;
  tone: Tone;
}

const size = (r: ProbeResultOut): string => `${r.job.height}p${r.job.fps}`;

const VERDICTS: Record<ProbeResultOut["status"], string> = {
  ok: "Works",
  unavailable: "Not on this machine",
  failed: "Failed",
  timeout: "Timed out",
  invalid: "Wrong output",
};

function titleOf(r: ProbeResultOut): string {
  const job = r.job;
  switch (job.kind) {
    case "encode":
      return `Encode on ${engineName(job.encoder)}, ${size(r)}`;
    case "decode":
      return `Decode on ${engineName(job.decoder)}, ${size(r)}`;
    case "pipeline":
      return `${engineName(job.decoder)} → ${engineName(job.encoder)}, ${size(r)}`;
    default:
      return `Test clip, ${size(r)}`;
  }
}

/** How much faster than real time a pipeline must run for the server to use it:
 * the backend's HEADROOM (strawberry/core/media/probe/constants.py). */
export const HEADROOM = 1.25;

/** One probe as a row: what ran, and how it went or why it did not. A pipeline
 * only works when it runs with the headroom the server asks for; one that barely
 * keeps up is not used, and one slower than real time cannot keep up at all. */
export function resultLine(r: ProbeResultOut): ResultLine {
  const job = r.job;
  const title = titleOf(r);
  if (r.status === "ok") {
    if (job.kind === "pipeline") {
      const speed = `${r.realtime.toFixed(2)}× real time on ${r.cores.toFixed(1)} cores`;
      if (r.realtime >= HEADROOM) return { title, verdict: "Works", detail: speed, tone: "ok" };
      if (r.realtime < 1) return { title, verdict: "Too slow", detail: speed, tone: "warn" };
      const detail = `${speed}; it needs ${HEADROOM.toFixed(2)}× to be used`;
      return { title, verdict: "No headroom", detail, tone: "warn" };
    }
    const detail =
      job.kind === "fixture" ? "Made" : `${Math.round(r.fps)} fps on ${r.cores.toFixed(1)} cores`;
    return { title, verdict: "Works", detail, tone: "ok" };
  }
  const why = r.explanation || r.reason || r.status;
  const detail = r.remedy ? `${why}. Fix: ${r.remedy}` : why;
  return { title, verdict: VERDICTS[r.status], detail, tone: r.status === "unavailable" ? "warn" : "error" };
}

/** A key that tells any two probes of one survey apart. */
export const probeKey = (r: ProbeResultOut, index: number): string => {
  const j = r.job;
  return `${index}:${j.kind}:${j.encoder}:${j.decoder}:${j.width}x${j.height}@${j.fps}:${j.scale}`;
};

/** The probes worth showing: the saved survey's once one is done, else the latest
 * attempt's (while it runs, and after it failed or was stopped, when nothing it
 * measured was kept); a test clip only when making it failed, since then it
 * explains why nothing else ran. */
export const shownResults = (d: Diagnostics): ProbeResultOut[] => {
  const results = d.state === "done" && d.survey ? d.survey.results : d.results;
  return results.filter((r) => r.job.kind !== "fixture" || r.status !== "ok");
};

export interface Advice {
  encoder: string;
  decoder: string;
  keeps: string;
}

/** The last survey's advice in one line each, or null before there is a survey. */
export function adviceOf(d: Diagnostics): Advice | null {
  const advice = d.survey?.recommendation;
  if (!advice) return null;
  const decoder = advice.decoders.map(([, name]) => engineName(name)).join(", ") || "CPU";
  const keeps = advice.qualified.map((q) => `${q.point.height}p${q.point.fps}`).join(", ");
  return { encoder: engineName(advice.encoder), decoder, keeps: keeps || "nothing it measured" };
}

/** When the survey was made, as a date; empty for one saved before surveys had dates. */
export const testedOn = (madeAt: number, locale?: string): string =>
  madeAt > 0 ? new Date(madeAt * 1000).toLocaleDateString(locale, { dateStyle: "medium" }) : "";

/** What the status line under the buttons says. */
export function surveyStatus(d: Diagnostics): string {
  switch (d.state) {
    case "running":
      return d.stopping
        ? "Stopping after the current test finishes…"
        : `Testing… ${d.results.length} ${d.results.length === 1 ? "test" : "tests"} done`;
    case "failed":
      return `The test failed: ${d.error ?? "no reason given"}`;
    case "cancelled":
      return "The test was stopped; nothing it measured was kept.";
    case "idle":
      return "Not tested yet: everything runs on the CPU, at the quality you choose.";
    default: {
      if (!d.survey) return "Tested.";
      const on = testedOn(d.survey.made_at);
      return `Tested${on ? ` on ${on}` : ""}: ${d.survey.machine}, ${d.survey.cpus} cores.`;
    }
  }
}

/** What is copied for a support request: everything the server said, the latest
 * attempt (and why it failed) beside the saved survey and its advice. */
export const supportReport = (d: Diagnostics): string => JSON.stringify(d, null, 1);

/** The heading over the probes: whose they are. */
export function resultsHeading(d: Diagnostics): string {
  switch (d.state) {
    case "running":
      return "This test so far";
    case "failed":
      return "The test that failed";
    case "cancelled":
      return "The test that was stopped";
    default:
      return "Every test";
  }
}
