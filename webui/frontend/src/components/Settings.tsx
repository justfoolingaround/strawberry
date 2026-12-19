import { useEffect, useRef, useState } from "preact/hooks";
import type { ComponentChildren } from "preact";
import { api } from "../api";
import { sentence } from "../format";
import { act, developerTools, info, logout, notifications, setDeveloperTools, setNotifications, setTheme, state, theme, toast } from "../store";
import type { Theme } from "../store";
import type { FrameRate, Mode, Profile, Resolution, SettingsUpdate } from "../types";
import { Button, Dialog, Group, Icon, IconButton, Loading, Segmented, Select, SwitchRow } from "./ui";
import type { Option } from "./ui";

/** One setting: its name, what it does, and the control. */
function Setting({ label, supporting, children }: { label: string; supporting: string; children: ComponentChildren }) {
  return (
    <div class="setting">
      <div class="setting-text">
        <span class="md-title-medium">{label}</span>
        <span class="md-body-medium li-supporting">{supporting}</span>
      </div>
      {children}
    </div>
  );
}

const LOOKS: Option<Theme>[] = [
  { value: "auto", label: "Auto", icon: "brightness_auto" },
  { value: "light", label: "Light", icon: "light_mode" },
  { value: "dark", label: "Dark", icon: "dark_mode" },
  { value: "amoled", label: "AMOLED", icon: "contrast" },
];

const asOptions = <T extends string>(values: readonly T[], label: (v: T) => string): Option<T>[] =>
  values.map((v) => ({ value: v, label: label(v) }));

export function Settings() {
  const s = state.value;
  const inf = info.value;
  const [about, setAbout] = useState(false);
  const [signOut, setSignOut] = useState(false);
  const [restarting, setRestarting] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  if (!s) return null;
  const st = s.settings;

  /** Apply a change; say so when it touches a running stream. */
  const change = (patch: SettingsUpdate, effect: "restart" | "quality" | "none") => {
    void act(() => api.settings(patch)).then((ok) => {
      if (!ok || !s.live || effect === "none") return;
      const text = effect === "restart" ? "Restarting the stream" : "Changing the stream quality";
      toast(`${text}…`, "info");
      setRestarting(text);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setRestarting(null), 4000);
    });
  };

  const word = (v: string) => (v === "auto" ? "Auto" : /^\d+$/.test(v) ? `${v} fps` : sentence(v));
  const resolutions = asOptions<Resolution>(inf?.resolutions ?? [st.resolution], (v) => (v === "auto" ? "Auto (best available)" : v));
  const rates = asOptions<string>((inf?.frame_rates ?? [st.fps]).map(String), (v) => (v === "auto" ? "Auto (the video's own)" : word(v)));
  const modes = asOptions<Mode>(inf?.modes ?? [st.mode], (v) => (v === "go_live" ? "Go Live" : sentence(v)));
  const codecs = asOptions<string>(inf?.codecs ?? [st.codec], (v) => (v === "auto" ? "Auto" : v));
  const profiles = asOptions<Profile>((inf?.profiles ?? [st.profile]) as Profile[], sentence);

  return (
    <section class="settings" aria-label="Settings">
      <Group title="Stream quality"
        action={<IconButton icon="info" label="About stream quality" onClick={() => setAbout(true)} />}>
        <Setting label="Resolution" supporting="Auto uses the best the video has, up to 1080p.">
          <Select label="Resolution" value={st.resolution} options={resolutions}
            onChange={(v) => change({ resolution: v }, "quality")} />
        </Setting>
        <Setting label="Frame rate" supporting="Auto follows the video, up to 60.">
          <Select label="Frame rate" value={String(st.fps)} options={rates}
            onChange={(v) => change({ fps: (v === "auto" ? "auto" : Number(v)) as FrameRate }, "quality")} />
        </Setting>
        {restarting && restarting.startsWith("Changing") && (
          <p class="note md-body-medium" role="status"><Loading small /> {restarting}…</p>
        )}
      </Group>

      <Group title="Stream">
        <Setting label="Mode" supporting="Share as a Go Live stream, as a camera, or play sound only.">
          <Segmented<Mode> label="Mode" value={st.mode} options={modes} onChange={(v) => change({ mode: v }, "restart")} />
        </Setting>
        <Setting label="Codec" supporting="The video format. Auto lets Strawberry choose.">
          {codecs.length <= 4
            ? <Segmented label="Codec" value={st.codec} options={codecs} onChange={(v) => change({ codec: v }, "restart")} />
            : <Select label="Codec" value={st.codec} options={codecs} onChange={(v) => change({ codec: v }, "restart")} />}
        </Setting>
        <Setting label="Profile" supporting="Fast uses the least processing; High looks best.">
          <Segmented<Profile> label="Profile" value={st.profile} options={profiles} onChange={(v) => change({ profile: v }, "restart")} />
        </Setting>
        <p class="note md-body-medium" role="status">
          {restarting && restarting.startsWith("Restarting")
            ? <><Loading small /> {restarting}…</>
            : <><Icon name="info" /> Changing the mode, codec or profile restarts the stream once.</>}
        </p>
        <SwitchRow checked={st.keep_open} onChange={(on) => change({ keep_open: on }, "none")}
          label="Keep the stream open when idle" supporting="Viewers see a status screen between videos instead of the stream ending." />
      </Group>

      <Group title="Appearance">
        <Setting label="Theme" supporting="AMOLED is pure black. Kept on this device.">
          <Segmented<Theme> label="Theme" value={theme.value} options={LOOKS} onChange={setTheme} />
        </Setting>
      </Group>

      <Group title="Notifications">
        <SwitchRow checked={notifications.value} onChange={setNotifications} label="Show notifications"
          supporting="“Up next”, “Added to the queue” and similar. Errors still show in the player. Kept on this device." />
      </Group>

      {info.value?.developer_tools && (
        <Group title="Developer">
          <SwitchRow checked={developerTools.value} onChange={setDeveloperTools} label="Developer tools"
            supporting="Adds a Statistics screen: latency, frames sent and dropped, retransmissions and what the server costs. Kept on this device." />
        </Group>
      )}

      <Group title="Account">
        <div class="li">
          <span class="avatar" aria-hidden="true"><Icon name="person" /></span>
          <span class="li-text">
            <span class="md-body-large">Signed in</span>
            <span class="li-supporting md-body-medium">Strawberry remote</span>
          </span>
          <Button danger icon="logout" onClick={() => setSignOut(true)}>Log out</Button>
        </div>
      </Group>

      <Dialog open={about} onClose={() => setAbout(false)} title="About stream quality" icon="info"
        actions={<Button onClick={() => setAbout(false)}>Got it</Button>}>
        <p>Auto plays each video at the best quality it has, up to 1080p at 60 frames a second, which is the most Discord carries.</p>
        <p>Pick a lower setting if someone watching has a poor connection. Bigger videos are scaled down to fit, never stretched, and the bitrate (and what is downloaded) drops with it.</p>
        <p>Quality changes apply live: the stream stays up and what is playing carries on from where it was.</p>
      </Dialog>

      <Dialog open={signOut} onClose={() => setSignOut(false)} title="Log out?" icon="logout" danger
        actions={<>
          <Button onClick={() => setSignOut(false)}>Cancel</Button>
          <Button danger onClick={() => { setSignOut(false); void logout(); }}>Log out</Button>
        </>}>
        You will need the password to use this remote again. Whatever is playing keeps playing.
      </Dialog>
    </section>
  );
}
