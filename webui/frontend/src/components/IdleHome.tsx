import { api } from "../api";
import { channelOpen } from "../nav";
import { act, state } from "../session";
import { formatTime } from "../time";
import { Recents } from "./Recents";
import { Button, Icon } from "./ui";

/** Nothing is playing and no channel is joined: pick up where you left off, or
 * start something. What was played lately is right here, so the first thing a
 * person decides is what to watch, not where to tap. */
/** How many recent plays the first screen offers; the Library shows them all. */
const RECENT_ON_HOME = 5;

export function IdleHome() {
  const resume = state.value?.resume;
  return (
    <section class="idle" aria-label="Start">
      {resume ? (
        <div class="card resume-card">
          <span class="resume-icon">
            <Icon name="history" />
          </span>
          <div class="resume-text">
            <h2 class="md-title-medium">Pick up where you left off</h2>
            <p class="md-body-medium">
              {resume.title
                ? `“${resume.title}”${resume.position >= 1 ? ` from ${formatTime(resume.position)}` : ""}`
                : "Your queue"}
              {resume.queued > 1 && ` · ${resume.queued - 1} more queued`}
              {` · in ${resume.channel}`}
            </p>
          </div>
          <div class="resume-actions">
            <Button variant="filled" icon="play_arrow" onClick={() => void act(api.resumeSession)}>
              Resume
            </Button>
            <Button onClick={() => (channelOpen.value = true)}>Another channel</Button>
          </div>
        </div>
      ) : (
        <div class="card resume-card">
          <span class="resume-icon">
            <Icon name="group" />
          </span>
          <div class="resume-text">
            <h2 class="md-title-medium">Pick a channel to stream into</h2>
            <p class="md-body-medium">A server voice channel, a direct message or a group call.</p>
          </div>
          <div class="resume-actions">
            <Button variant="filled" icon="call_end" onClick={() => (channelOpen.value = true)}>
              Join a channel
            </Button>
          </div>
        </div>
      )}
      <Recents limit={RECENT_ON_HOME} heading="Recently played" />
    </section>
  );
}
