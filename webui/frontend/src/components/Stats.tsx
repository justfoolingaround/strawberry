import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { api } from "../api";
import { answeredShare, formatBytes, formatKbps, formatMs, formatUptime } from "../format";
import { pushed, sparkPoints } from "../history";
import type { Stats as Reading } from "../types";
import { Banner } from "./ui";

const POLL_MS = 1000;
const SPARK_W = 96;
const SPARK_H = 28;

type Series = Record<string, number[]>;

/** A number with its name, and the last minute of it when there is a history. */
function Stat({ label, value, history, warn }: { label: string; value: string; history?: number[]; warn?: boolean }) {
  const points = history ? sparkPoints(history, SPARK_W, SPARK_H) : "";
  return (
    <div class={`stat${warn ? " warn" : ""}`}>
      <span class="stat-label md-label-medium">{label}</span>
      <span class="stat-value md-title-large">{value}</span>
      {points && (
        <svg class="spark" viewBox={`0 0 ${SPARK_W} ${SPARK_H}`} width={SPARK_W} height={SPARK_H} aria-hidden="true">
          <polyline points={points} fill="none" />
        </svg>
      )}
    </div>
  );
}

function Grid({ children }: { children: ComponentChildren }) {
  return <div class="stat-grid">{children}</div>;
}

/** A closed-by-default section of plain label/value rows. */
function Section({ title, summary, children, open }: { title: string; summary: string; children: ComponentChildren; open?: boolean }) {
  return (
    <details class="stat-section" open={open}>
      <summary>
        <span class="md-title-small">{title}</span>
        <span class="stat-summary md-body-medium">{summary}</span>
      </summary>
      <dl class="stat-rows md-body-medium">{children}</dl>
    </details>
  );
}

function Row({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <div class={`stat-row${warn ? " warn" : ""}`}>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** One sentence on whether the stream is fine, and the first thing that is not. */
function health(r: Reading): { ok: boolean; text: string } {
  if (!r.connected) return { ok: false, text: "Not in a channel." };
  if (!r.streaming) return { ok: true, text: "Connected. Nothing is streaming." };
  const lost = r.latency.heartbeats_sent - r.latency.heartbeats_acked;
  if (lost > 1) return { ok: false, text: "Discord is not answering heartbeats." };
  if (r.drops.stalls > 0) return { ok: false, text: `Ran out of buffered video ${r.drops.stalls} time${r.drops.stalls === 1 ? "" : "s"}.` };
  const dropped = r.drops.source_video + r.drops.source_audio;
  if (dropped > 0) return { ok: false, text: `${dropped.toLocaleString()} frames or packets dropped.` };
  if (r.process.loop_lag_ms > 100) return { ok: false, text: "This server is struggling to keep up." };
  return { ok: true, text: "Streaming normally." };
}

/** Follow the numbers: one reading a second, while the screen is open and visible. */
function useReadings() {
  const [reading, setReading] = useState<Reading | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [series, setSeries] = useState<Series>({});
  const roundTrip = useRef<number[]>([]);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const take = async () => {
      if (document.hidden) return;
      const began = performance.now();
      try {
        const next = await api.stats();
        const took = performance.now() - began;
        if (!alive) return;
        roundTrip.current = pushed(roundTrip.current, took);
        setReading(next);
        setError(null);
        setSeries((old) => ({
          ...old,
          roundTrip: roundTrip.current,
          gateway: pushed(old.gateway ?? [], next.latency.gateway_ms),
          media: pushed(old.media ?? [], next.latency.media_ms),
          videoFps: pushed(old.videoFps ?? [], next.streaming ? next.video.fps : null),
          videoKbps: pushed(old.videoKbps ?? [], next.streaming ? next.video.kbps : null),
          audioKbps: pushed(old.audioKbps ?? [], next.streaming ? next.audio.kbps : null),
          cpu: pushed(old.cpu ?? [], next.process.cpu_percent),
          lag: pushed(old.lag ?? [], next.process.loop_lag_ms),
          ahead: pushed(old.ahead ?? [], next.buffer.seconds_ahead),
        }));
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : "could not read the statistics");
      }
    };
    void take();
    timer = window.setInterval(() => void take(), POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  return { reading, error, series, roundTrip: roundTrip.current };
}

export function Stats() {
  const { reading: r, error, series, roundTrip } = useReadings();
  if (!r) return <section class="screen stats"><p class="note md-body-medium" role="status">{error ?? "Reading…"}</p></section>;

  const l = r.latency;
  const f = r.feedback;
  const d = r.drops;
  const dropped = d.source_video + d.source_audio + d.slips;
  const link = l.media_kind === "voice" ? "Voice" : "Stream";
  const h = health(r);
  const rtt = roundTrip[roundTrip.length - 1];
  return (
    <section class="screen stats" aria-label="Statistics">
      {error && <Banner icon="cloud_off">Can’t read the statistics: {error}</Banner>}

      <p class={`stat-health md-title-medium${h.ok ? "" : " bad"}`} role="status">{h.text}</p>

      <Grid>
        <Stat label="Discord gateway" value={formatMs(l.gateway_ms)} history={series.gateway} />
        <Stat label={`${link} connection`} value={formatMs(l.media_ms)} history={series.media} />
        <Stat label="Frames per second" value={r.streaming ? r.video.fps.toFixed(1) : "–"} history={series.videoFps} />
        <Stat label="Video rate" value={formatKbps(r.streaming ? r.video.kbps : null)} history={series.videoKbps} />
      </Grid>

      <Section title="Latency" summary={`remote ${formatMs(rtt)}`}>
        <Row label="This remote (HTTP round trip)" value={formatMs(rtt)} />
        <Row label="Discord gateway" value={formatMs(l.gateway_ms)} />
        <Row label={`${link} connection, now`} value={formatMs(l.media_ms)} />
        <Row label={`${link} connection, average`} value={formatMs(l.media_average_ms)} />
        <Row label={`${link} connection, worst`} value={formatMs(l.media_worst_ms)} />
        <Row label="Heartbeats answered" value={l.heartbeats_sent ? `${l.heartbeats_acked} / ${l.heartbeats_sent}` : "–"} warn={l.heartbeats_sent - l.heartbeats_acked > 1} />
      </Section>

      <Section title="Stream" summary={r.stream ? `${r.stream.width}×${r.stream.height} ${r.stream.codec}` : "not streaming"}>
        <Row label="Sent as" value={r.stream ? `${r.stream.width}×${r.stream.height} @ ${r.stream.fps}` : "–"} />
        <Row label="Codec" value={r.stream?.codec ?? "–"} />
        <Row label="Target bitrate" value={formatKbps(r.stream?.bitrate_kbps)} />
        <Row label="Video" value={`${r.video.frames.toLocaleString()} frames, ${r.video.packets.toLocaleString()} packets, ${formatBytes(r.video.bytes)}`} />
        <Row label="Audio" value={`${r.audio.frames.toLocaleString()} frames, ${r.audio.packets.toLocaleString()} packets, ${formatBytes(r.audio.bytes)}`} />
        <Row label="Audio rate" value={formatKbps(r.streaming ? r.audio.kbps : null)} />
      </Section>

      <Section title="Loss and recovery" summary={`${f.nack_messages} NACK, ${f.pli} PLI`}>
        <Row label="NACK requests" value={f.nack_messages.toLocaleString()} warn={f.nack_messages > 0} />
        <Row label="Packets asked for again" value={f.nack_requested.toLocaleString()} />
        <Row label="Of those, answered" value={answeredShare(f.nack_answered, f.nack_requested)} />
        <Row label="Retransmitted (RTX)" value={f.rtx_resent.toLocaleString()} />
        <Row label="PLI (picture loss)" value={f.pli.toLocaleString()} warn={f.pli > 0} />
        <Row label="FIR (full intra)" value={f.fir.toLocaleString()} />
        <Row label="Other feedback" value={f.other.toLocaleString()} />
      </Section>

      <Section title="Drops" summary={dropped === 0 ? "none" : `${dropped.toLocaleString()} total`}>
        <Row label="Video frames dropped" value={d.source_video.toLocaleString()} warn={d.source_video > 0} />
        <Row label="Audio packets dropped" value={d.source_audio.toLocaleString()} warn={d.source_audio > 0} />
        <Row label="Sender slips" value={d.slips.toLocaleString()} warn={d.slips > 0} />
        <Row label="Buffering screens" value={d.stalls.toLocaleString()} warn={d.stalls > 0} />
      </Section>

      <Section title="Buffer" summary={r.buffer.seconds_ahead === null ? "–" : `${r.buffer.seconds_ahead.toFixed(1)} s ahead`}>
        <Row label="Ready ahead" value={r.buffer.seconds_ahead === null ? "–" : `${r.buffer.seconds_ahead.toFixed(1)} s`} />
        <Row label="Waiting to send" value={r.buffer.bytes_ahead === null ? "–" : formatBytes(r.buffer.bytes_ahead)} />
        <Row label="Filling at" value={formatKbps(r.buffer.fill_kbps)} />
      </Section>

      <Section title="Server" summary={`CPU ${r.process.cpu_percent.toFixed(0)}%`}>
        <Row label="CPU (this process)" value={`${r.process.cpu_percent.toFixed(0)}%`} warn={r.process.cpu_percent > 90} />
        <Row label="Event loop lag" value={formatMs(r.process.loop_lag_ms)} warn={r.process.loop_lag_ms > 100} />
        <Row label="Memory" value={r.process.memory_mb === null ? "–" : formatBytes(r.process.memory_mb * 1024 * 1024)} />
        <Row label="Threads" value={String(r.process.threads)} />
        <Row label="Up for" value={formatUptime(r.uptime_seconds)} />
      </Section>
      <p class="note md-body-small">Updates every second while this screen is open.</p>
    </section>
  );
}
