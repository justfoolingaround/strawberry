import { formatBytes, formatCount } from "./format";
import { pushed } from "./history";
import type { MediaRates, Stats } from "./types";

/** An event loop this far behind, or a CPU this busy, is worth flagging. */
export const LOOP_LAG_WARN_MS = 100;
export const CPU_WARN_PERCENT = 90;
/** More unanswered heartbeats than this means Discord has stopped answering. */
const HEARTBEATS_LOST_OK = 1;

/** The last minute of each number that is drawn as a sparkline. */
export interface Series {
  roundTrip: number[];
  gateway: number[];
  media: number[];
  videoFps: number[];
  videoKbps: number[];
  audioKbps: number[];
  cpu: number[];
  lag: number[];
  ahead: number[];
}

export const NO_SERIES: Series = {
  roundTrip: [],
  gateway: [],
  media: [],
  videoFps: [],
  videoKbps: [],
  audioKbps: [],
  cpu: [],
  lag: [],
  ahead: [],
};

/** The series after one more reading. Rates only count while streaming. */
export function advance(old: Series, r: Stats, roundTripMs: number): Series {
  const rate = (value: number) => (r.streaming ? value : null);
  return {
    roundTrip: pushed(old.roundTrip, roundTripMs),
    gateway: pushed(old.gateway, r.latency.gateway_ms),
    media: pushed(old.media, r.latency.media_ms),
    videoFps: pushed(old.videoFps, rate(r.video.fps)),
    videoKbps: pushed(old.videoKbps, rate(r.video.kbps)),
    audioKbps: pushed(old.audioKbps, rate(r.audio.kbps)),
    cpu: pushed(old.cpu, r.process.cpu_percent),
    lag: pushed(old.lag, r.process.loop_lag_ms),
    ahead: pushed(old.ahead, r.buffer.seconds_ahead),
  };
}

/** Discord has stopped answering: more than one is outstanding. */
export const heartbeatsFailing = (r: Stats): boolean => heartbeatsLost(r) > HEARTBEATS_LOST_OK;

export const heartbeatsLost = (r: Stats): number => r.latency.heartbeats_sent - r.latency.heartbeats_acked;

export interface Verdict {
  ok: boolean;
  text: string;
}

/** One sentence on whether the stream is fine, and the first thing that is not. */
export function verdict(r: Stats): Verdict {
  if (!r.connected) return { ok: false, text: "Not in a channel." };
  if (!r.streaming) return { ok: true, text: "Connected. Nothing is streaming." };
  if (heartbeatsFailing(r)) return { ok: false, text: "Discord is not answering heartbeats." };
  const { stalls, source_video, source_audio } = r.drops;
  if (stalls > 0) {
    return { ok: false, text: `Ran out of buffered video ${stalls} time${stalls === 1 ? "" : "s"}.` };
  }
  const dropped = source_video + source_audio;
  if (dropped > 0) return { ok: false, text: `${formatCount(dropped)} frames or packets dropped.` };
  if (r.process.loop_lag_ms > LOOP_LAG_WARN_MS)
    return { ok: false, text: "This server is struggling to keep up." };
  return { ok: true, text: "Streaming normally." };
}

/** Everything dropped on the way: frames, packets and sender slips. */
export const totalDropped = (r: Stats): number => r.drops.source_video + r.drops.source_audio + r.drops.slips;

/** `120 frames, 480 packets, 1.4 MB` */
export function mediaTotals(m: MediaRates): string {
  return `${formatCount(m.frames)} frames, ${formatCount(m.packets)} packets, ${formatBytes(m.bytes)}`;
}

/** `4.2 s`, or a dash when nothing is buffering. */
export const secondsAhead = (seconds: number | null): string =>
  seconds === null ? "–" : `${seconds.toFixed(1)} s`;

const PERCENT_PER_CORE = 100;

/** CPU as the system counts it, 100 being one whole core, and so in cores when it is more:
 * "193% (1.9 cores)" is two cores nearly busy, not a fault in the number. */
export function cpuText(percent: number): string {
  const text = `${percent.toFixed(0)}%`;
  return percent > PERCENT_PER_CORE ? `${text} (${(percent / PERCENT_PER_CORE).toFixed(1)} cores)` : text;
}
