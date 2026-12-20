import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { api } from "../api";
import {
  answeredShare,
  formatBytes,
  formatCount,
  formatKbps,
  formatMegabytes,
  formatMs,
  formatUptime,
} from "../format";
import { sparkPoints } from "../history";
import {
  advance,
  CPU_WARN_PERCENT,
  cpuText,
  heartbeatsFailing,
  LOOP_LAG_WARN_MS,
  mediaTotals,
  NO_SERIES,
  type Series,
  secondsAhead,
  totalDropped,
  verdict,
} from "../stats";
import type { Stats as Reading } from "../types";
import { usePolling } from "../usePolling";
import { Banner } from "./ui";

const POLL_MS = 1000;
const SPARK_W = 96;
const SPARK_H = 28;

/** A number with its name, and the last minute of it when there is a history. */
function Stat({
  label,
  value,
  history,
  warn,
}: {
  label: string;
  value: string;
  history?: number[];
  warn?: boolean;
}) {
  const points = history ? sparkPoints(history, SPARK_W, SPARK_H) : "";
  return (
    <div class={`stat${warn ? " warn" : ""}`}>
      <span class="stat-label md-label-medium">{label}</span>
      <span class="stat-value md-title-large">{value}</span>
      {points && (
        <svg
          class="spark"
          viewBox={`0 0 ${SPARK_W} ${SPARK_H}`}
          width={SPARK_W}
          height={SPARK_H}
          aria-hidden="true"
        >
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
function Section({
  title,
  summary,
  children,
  open,
}: {
  title: string;
  summary: string;
  children: ComponentChildren;
  open?: boolean;
}) {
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

/** Follow the numbers: one reading a second, while the screen is open and visible. */
function useReadings() {
  const [reading, setReading] = useState<Reading | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [series, setSeries] = useState<Series>(NO_SERIES);

  usePolling(async (wanted) => {
    const began = performance.now();
    try {
      const next = await api.stats();
      if (!wanted()) return;
      const took = performance.now() - began;
      setReading(next);
      setError(null);
      setSeries((old) => advance(old, next, took));
    } catch (e) {
      if (wanted()) setError(e instanceof Error ? e.message : "could not read the statistics");
    }
  }, POLL_MS);

  return { reading, error, series };
}

type Panel = { r: Reading };

function Latency({ r, roundTrip }: Panel & { roundTrip: number | null }) {
  const l = r.latency;
  const link = l.media_kind === "voice" ? "Voice" : "Stream";
  return (
    <Section title="Latency" summary={`remote ${formatMs(roundTrip)}`}>
      <Row label="This remote (HTTP round trip)" value={formatMs(roundTrip)} />
      <Row label="Discord gateway" value={formatMs(l.gateway_ms)} />
      <Row label={`${link} connection, now`} value={formatMs(l.media_ms)} />
      <Row label={`${link} connection, average`} value={formatMs(l.media_average_ms)} />
      <Row label={`${link} connection, worst`} value={formatMs(l.media_worst_ms)} />
      <Row
        label="Heartbeats answered"
        value={l.heartbeats_sent ? `${l.heartbeats_acked} / ${l.heartbeats_sent}` : "–"}
        warn={heartbeatsFailing(r)}
      />
    </Section>
  );
}

function StreamPanel({ r }: Panel) {
  const s = r.stream;
  return (
    <Section title="Stream" summary={s ? `${s.width}×${s.height} ${s.codec}` : "not streaming"}>
      <Row label="Sent as" value={s ? `${s.width}×${s.height} @ ${s.fps}` : "–"} />
      <Row label="Codec" value={s?.codec ?? "–"} />
      <Row label="Target bitrate" value={formatKbps(s?.bitrate_kbps)} />
      <Row label="Video" value={mediaTotals(r.video)} />
      <Row label="Audio" value={mediaTotals(r.audio)} />
      <Row label="Audio rate" value={formatKbps(r.streaming ? r.audio.kbps : null)} />
    </Section>
  );
}

function Recovery({ r }: Panel) {
  const f = r.feedback;
  return (
    <Section title="Loss and recovery" summary={`${f.nack_messages} NACK, ${f.pli} PLI`}>
      <Row label="NACK requests" value={formatCount(f.nack_messages)} warn={f.nack_messages > 0} />
      <Row label="Packets asked for again" value={formatCount(f.nack_requested)} />
      <Row label="Of those, answered" value={answeredShare(f.nack_answered, f.nack_requested)} />
      <Row label="Retransmitted (RTX)" value={formatCount(f.rtx_resent)} />
      <Row label="PLI (picture loss)" value={formatCount(f.pli)} warn={f.pli > 0} />
      <Row label="FIR (full intra)" value={formatCount(f.fir)} />
      <Row label="Other feedback" value={formatCount(f.other)} />
    </Section>
  );
}

function Drops({ r }: Panel) {
  const d = r.drops;
  const total = totalDropped(r);
  return (
    <Section title="Drops" summary={total === 0 ? "none" : `${formatCount(total)} total`}>
      <Row label="Video frames dropped" value={formatCount(d.source_video)} warn={d.source_video > 0} />
      <Row label="Audio packets dropped" value={formatCount(d.source_audio)} warn={d.source_audio > 0} />
      <Row label="Sender slips" value={formatCount(d.slips)} warn={d.slips > 0} />
      <Row label="Buffering screens" value={formatCount(d.stalls)} warn={d.stalls > 0} />
    </Section>
  );
}

function BufferPanel({ r }: Panel) {
  const b = r.buffer;
  return (
    <Section
      title="Buffer"
      summary={b.seconds_ahead === null ? "–" : `${secondsAhead(b.seconds_ahead)} ahead`}
    >
      <Row label="Ready ahead" value={secondsAhead(b.seconds_ahead)} />
      <Row label="Waiting to send" value={b.bytes_ahead === null ? "–" : formatBytes(b.bytes_ahead)} />
      <Row label="Filling at" value={formatKbps(b.fill_kbps)} />
    </Section>
  );
}

function ServerPanel({ r }: Panel) {
  const p = r.process;
  return (
    <Section title="Server" summary={`CPU ${cpuText(p.cpu_percent)}`}>
      <Row
        label="CPU (this process)"
        value={cpuText(p.cpu_percent)}
        warn={p.cpu_percent > CPU_WARN_PERCENT}
      />
      {p.busiest_threads.map((t) => (
        <Row key={t.name} label={`Thread ${t.name}`} value={`${t.cpu_percent.toFixed(0)}% of a core`} />
      ))}
      {p.cores.length > 0 && (
        <Row
          label="Every core (whole machine)"
          value={p.cores.map((load) => `${load.toFixed(0)}%`).join(" · ")}
        />
      )}
      <Row label="Event loop lag" value={formatMs(p.loop_lag_ms)} warn={p.loop_lag_ms > LOOP_LAG_WARN_MS} />
      <Row label="Memory" value={p.memory_mb === null ? "–" : formatMegabytes(p.memory_mb)} />
      <Row label="Threads" value={String(p.threads)} />
      <Row label="Up for" value={formatUptime(r.uptime_seconds)} />
    </Section>
  );
}

function Readouts({ r, series }: Panel & { series: Series }) {
  const link = r.latency.media_kind === "voice" ? "Voice" : "Stream";
  return (
    <Grid>
      <Stat label="Discord gateway" value={formatMs(r.latency.gateway_ms)} history={series.gateway} />
      <Stat label={`${link} connection`} value={formatMs(r.latency.media_ms)} history={series.media} />
      <Stat
        label="Frames per second"
        value={r.streaming ? r.video.fps.toFixed(1) : "–"}
        history={series.videoFps}
      />
      <Stat
        label="Video rate"
        value={formatKbps(r.streaming ? r.video.kbps : null)}
        history={series.videoKbps}
      />
    </Grid>
  );
}

export function Stats() {
  const { reading: r, error, series } = useReadings();
  if (!r) {
    return (
      <section class="screen stats">
        <p class="note md-body-medium" role="status">
          {error ?? "Reading…"}
        </p>
      </section>
    );
  }
  const v = verdict(r);
  const roundTrip = series.roundTrip[series.roundTrip.length - 1] ?? null;
  return (
    <section class="screen stats" aria-label="Statistics">
      {error && <Banner icon="cloud_off">Can’t read the statistics: {error}</Banner>}
      <p class={`stat-health md-title-medium${v.ok ? "" : " bad"}`} role="status">
        {v.text}
      </p>
      <Readouts r={r} series={series} />
      <Latency r={r} roundTrip={roundTrip} />
      <StreamPanel r={r} />
      <Recovery r={r} />
      <Drops r={r} />
      <BufferPanel r={r} />
      <ServerPanel r={r} />
      <p class="note md-body-small">Updates every second while this screen is open.</p>
    </section>
  );
}
