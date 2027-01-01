import { useEffect, useState } from "preact/hooks";
import {
  deviceSurvey,
  startSurvey,
  stopSurvey,
  surveyCommand,
  surveyProblem,
  watchSurvey,
} from "../deviceSurvey";
import {
  adviceOf,
  probeKey,
  resultLine,
  resultsHeading,
  shownResults,
  supportReport,
  surveyStatus,
  type Tone,
} from "../diagnostics";
import { state } from "../session";
import { toast } from "../toasts";
import type { Diagnostics, ProbeResultOut } from "../types";
import { Button, Group, Icon, type IconName, Loading, Sheet, SwitchRow } from "./ui";

const TONE_ICON: Record<Tone, IconName> = {
  ok: "check_circle",
  warn: "warning",
  error: "error",
  busy: "schedule",
};

type Change = (hardware: "auto" | "off") => void;

const canCopy = (): boolean =>
  typeof navigator !== "undefined" && typeof navigator.clipboard?.writeText === "function";

/** Copy the survey report for a support request; false when the browser will not
 * (a phone on a plain-HTTP address has no clipboard access). */
async function copyReport(text: string): Promise<boolean> {
  if (!canCopy()) return false;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

function Probes({ results }: { results: ProbeResultOut[] }) {
  return (
    <ul class="hw-probes">
      {results.map((r, i) => {
        const line = resultLine(r);
        return (
          <li class={`hw-probe hw-tone-${line.tone}`} key={probeKey(r, i)}>
            <Icon name={TONE_ICON[line.tone]} />
            <span class="hw-probe-text">
              <span class="md-body-medium">{line.title}</span>
              <span class="md-label-medium hw-verdict">{line.verdict}</span>
              <span class="md-body-small hw-probe-detail">{line.detail}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function Details({ found, open, onClose }: { found: Diagnostics; open: boolean; onClose: () => void }) {
  const [manual, setManual] = useState(false);
  const saved = found.survey;
  const report = supportReport(found);
  const running = found.state === "running";
  const results = shownResults(found);
  const copy = async () => {
    if (await copyReport(report)) toast("Test results copied", "info");
    else setManual(true);
  };
  return (
    <Sheet open={open} onClose={onClose} title="Hardware test">
      <div class="hw-details">
        {saved && !running && (
          <section class="hw-section">
            <h3 class="md-title-small">
              {found.state === "done" ? "What it advised" : "What the saved test advised"}
            </h3>
            {saved.recommendation.rationale.map((why) => (
              <p class="md-body-small" key={why}>
                {why}
              </p>
            ))}
          </section>
        )}
        {results.length > 0 && (
          <section class="hw-section">
            <h3 class="md-title-small">{resultsHeading(found)}</h3>
            <Probes results={results} />
          </section>
        )}
        {(saved || found.results.length > 0) && (
          <section class="hw-section">
            <h3 class="md-title-small">For support</h3>
            {running ? (
              <p class="md-body-small">The results can be copied once this test ends.</p>
            ) : manual || !canCopy() ? (
              <textarea
                class="hw-report md-body-small"
                readOnly
                rows={8}
                value={report}
                aria-label="Test results"
              />
            ) : (
              <div class="hw-actions">
                <Button icon="content_paste" onClick={() => void copy()}>
                  Copy test results
                </Button>
              </div>
            )}
          </section>
        )}
      </div>
    </Sheet>
  );
}

async function act(run: () => Promise<string | null>): Promise<void> {
  const why = await run();
  if (why) toast(why, "error");
}

/** What the switch means now: the last test's advice, or the CPU. */
function Advice({ on, found }: { on: boolean; found: Diagnostics | null }) {
  if (!on)
    return <p class="note md-body-medium">CPU only. The last test's hardware results are in Details.</p>;
  const advice = found ? adviceOf(found) : null;
  if (!advice) return null;
  return (
    <div class="hw-advice md-body-medium">
      <span class="md-label-medium hw-verdict">
        {found?.state === "done" ? "The last test recommends" : "The saved test recommends"}
      </span>
      <span>Encoding on {advice.encoder}</span>
      <span>Decoding on {advice.decoder}</span>
      <span>Keeps up with {advice.keeps}</span>
    </div>
  );
}

function StatusLine({ found, problem }: { found: Diagnostics | null; problem: string | null }) {
  const text = found
    ? surveyStatus(found)
    : problem
      ? `Cannot ask the server: ${problem}`
      : "Asking the server…";
  return (
    <>
      <p class="note md-body-medium" role="status">
        {found?.state === "running" ? <Loading small /> : <Icon name="monitoring" />}
        {text}
      </p>
      {found && problem && <p class="note md-body-small">Lost touch with the server: {problem}</p>}
    </>
  );
}

/** Start or stop: one command at a time, and only what the server allows. */
function SurveyButton({ found, pending }: { found: Diagnostics | null; pending: "start" | "stop" | null }) {
  if (found?.state === "running") {
    const stopping = found.stopping || pending === "stop";
    return (
      <Button icon="stop" disabled={stopping || pending !== null} onClick={() => void act(stopSurvey)}>
        {stopping ? "Stopping…" : "Stop test"}
      </Button>
    );
  }
  const label = pending === "start" ? "Starting…" : found?.survey ? "Test again" : "Test this machine";
  return (
    <Button
      icon="refresh"
      variant="tonal"
      disabled={!found?.can_start || pending !== null}
      onClick={() => void act(startSurvey)}
    >
      {label}
    </Button>
  );
}

/** Hardware encoding and decoding: the switch, the test behind it, and its advice. */
export function HardwareGroup({ onChange }: { onChange: Change }) {
  const s = state.value;
  const found = deviceSurvey.value;
  const [details, setDetails] = useState(false);
  useEffect(watchSurvey, []);

  if (!s) return null;
  const on = s.settings.hardware === "auto";
  const blocked = found && !found.can_start && found.state !== "running" ? found.blocked : "";

  return (
    <Group title="Hardware">
      <div class="hw">
        <SwitchRow
          checked={on}
          onChange={(next) => onChange(next ? "auto" : "off")}
          label="Use hardware encoding and decoding"
          supporting="Uses the hardware the last test found, and keeps automatic quality to what it kept up with. Off uses the CPU only. Changing it reopens the stream."
        />
        <Advice on={on} found={found} />
        <StatusLine found={found} problem={surveyProblem.value} />
        <div class="hw-actions">
          <SurveyButton found={found} pending={surveyCommand.value} />
          {found && (found.survey || shownResults(found).length > 0) && (
            <Button icon="info" onClick={() => setDetails(true)}>
              Details
            </Button>
          )}
        </div>
        {blocked && <p class="note md-body-small">Cannot test now: {blocked}.</p>}
      </div>
      {found && <Details found={found} open={details} onClose={() => setDetails(false)} />}
    </Group>
  );
}
