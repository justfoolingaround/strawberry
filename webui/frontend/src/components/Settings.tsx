import { useEffect, useRef, useState } from "preact/hooks";
import { api } from "../api";
import { sentence } from "../format";
import { developerTools, setDeveloperTools } from "../nav";
import { act, info, logout, reportError, state } from "../session";
import { codecLabel, modeLabel, parseFrameRate, rateLabel, resolutionLabel } from "../settings";
import { setTheme, type Theme, theme } from "../theme";
import { notifications, setNotifications, toast } from "../toasts";
import type { SettingsUpdate } from "../types";
import { ExtensionsGroup } from "./Extensions";
import { HardwareGroup } from "./Hardware";
import type { Option } from "./ui";
import {
  Button,
  Choice,
  Dialog,
  Group,
  Icon,
  IconButton,
  Loading,
  Segmented,
  Select,
  Setting,
  SwitchRow,
} from "./ui";

const ADULT_OPTIONS: Option<NonNullable<SettingsUpdate["adult"]>>[] = [
  { value: "off", label: "Off", icon: "visibility_off" },
  { value: "blur", label: "Blurred", icon: "blur_on" },
  { value: "show", label: "Shown", icon: "visibility" },
];

const LOOKS: Option<Theme>[] = [
  { value: "auto", label: "Auto", icon: "brightness_auto" },
  { value: "light", label: "Light", icon: "light_mode" },
  { value: "dark", label: "Dark", icon: "dark_mode" },
  { value: "amoled", label: "AMOLED", icon: "contrast" },
];

/** How long "Restarting the stream…" stays up. */
const RESTART_NOTE_MS = 4000;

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
      timer.current = window.setTimeout(() => setRestarting(null), RESTART_NOTE_MS);
    });
  };

  const rateChoices = inf?.frame_rates ?? [st.fps];
  const resolutions = asOptions(inf?.resolutions ?? [st.resolution], resolutionLabel);
  const rates = asOptions(rateChoices.map(String), rateLabel);
  const modes = asOptions(inf?.modes ?? [st.mode], modeLabel);
  const codecs = asOptions(inf?.codecs ?? [st.codec], codecLabel);
  const profiles = asOptions(inf?.profiles ?? [st.profile], sentence);
  const pickRate = (picked: string) => {
    const fps = parseFrameRate(picked, rateChoices);
    if (fps !== undefined) change({ fps }, "quality");
  };

  return (
    <section class="screen settings" aria-label="Settings">
      <div class="settings-columns">
        <Group
          title="Stream quality"
          action={<IconButton icon="info" label="About stream quality" onClick={() => setAbout(true)} />}
        >
          <Setting label="Resolution" supporting="Auto uses the best the video has, up to 1080p.">
            <Select
              label="Resolution"
              value={st.resolution}
              options={resolutions}
              onChange={(v) => change({ resolution: v }, "quality")}
            />
          </Setting>
          <Setting label="Frame rate" supporting="Auto follows the video, up to 60.">
            <Select label="Frame rate" value={String(st.fps)} options={rates} onChange={pickRate} />
          </Setting>
          {restarting?.startsWith("Changing") && (
            <p class="note md-body-medium" role="status">
              <Loading small /> {restarting}…
            </p>
          )}
        </Group>

        <Group title="Stream">
          <Setting label="Mode" supporting="Share as a Go Live stream, as a camera, or play sound only.">
            <Segmented
              label="Mode"
              value={st.mode}
              options={modes}
              onChange={(v) => change({ mode: v }, "restart")}
            />
          </Setting>
          <Setting label="Codec" supporting="The video format. Auto lets Strawberry choose.">
            <Choice
              label="Codec"
              value={st.codec}
              options={codecs}
              onChange={(v) => change({ codec: v }, "restart")}
            />
          </Setting>
          <Setting label="Profile" supporting="Fast uses the least processing; High looks best.">
            <Segmented
              label="Profile"
              value={st.profile}
              options={profiles}
              onChange={(v) => change({ profile: v }, "restart")}
            />
          </Setting>
          <p class="note md-body-medium" role="status">
            {restarting?.startsWith("Restarting") ? (
              <>
                <Loading small /> {restarting}…
              </>
            ) : (
              <>
                <Icon name="info" /> Changing the mode, codec or profile restarts the stream once.
              </>
            )}
          </p>
          <SwitchRow
            checked={st.keep_open}
            onChange={(on) => change({ keep_open: on }, "none")}
            label="Keep the stream open when idle"
            supporting="Viewers see a status screen between videos instead of the stream ending."
          />
        </Group>

        <HardwareGroup onChange={(hardware) => change({ hardware }, "restart")} />

        <Group title="Playback">
          <SwitchRow
            checked={st.autoplay}
            onChange={(on) => change({ autoplay: on }, "none")}
            label="Autoplay"
            supporting="When the queue runs out, play what comes next: the next episode, YouTube's up next"
          />
          <SwitchRow
            checked={st.subtitles === "auto"}
            onChange={(on) => change({ subtitles: on ? "auto" : "off" }, "none")}
            label="Subtitles"
            supporting={`Show the track in ${st.subtitle_languages.join(", ")} when an item has one. Switch tracks from the player.`}
          />
        </Group>

        <Group title="Privacy">
          <Setting
            label="Adult sources"
            supporting="Off hides them everywhere and refuses their links. Blurred hides their thumbnails until you turn the blur off."
          >
            <Segmented
              label="Adult sources"
              value={st.adult}
              options={ADULT_OPTIONS}
              onChange={(v) => {
                change({ adult: v }, "none");
                void api.info().then((i) => (info.value = i), reportError);
              }}
            />
          </Setting>
          <SwitchRow
            checked={st.incognito}
            onChange={(on) => change({ incognito: on }, "none")}
            label="Incognito"
            supporting="Leave no trace on this machine: nothing goes in the history, the saved session keeps no queue, and titles stay out of the log. It does not hide anything from Discord or from the source."
          />
        </Group>

        <Group
          title="On this device"
          action={<span class="md-body-small group-note">Kept in this browser</span>}
        >
          <Setting label="Theme" supporting="AMOLED is pure black.">
            <Segmented<Theme> label="Theme" value={theme.value} options={LOOKS} onChange={setTheme} />
          </Setting>
          <SwitchRow
            checked={notifications.value}
            onChange={setNotifications}
            label="Show notifications"
            supporting="“Up next”, “Added to the queue” and similar. Errors still show in the player."
          />
          {info.value?.developer_tools && (
            <SwitchRow
              checked={developerTools.value}
              onChange={setDeveloperTools}
              label="Developer tools"
              supporting="Adds a Statistics screen: latency, frames sent and dropped, retransmissions and what the server costs."
            />
          )}
        </Group>

        <ExtensionsGroup />

        <Group title="Account">
          <div class="li">
            <span class="avatar" aria-hidden="true">
              <Icon name="person" />
            </span>
            <span class="li-text">
              <span class="md-body-large">Signed in</span>
              <span class="li-supporting md-body-medium">Strawberry remote</span>
            </span>
            <Button danger icon="logout" onClick={() => setSignOut(true)}>
              Log out
            </Button>
          </div>
        </Group>
      </div>

      <Dialog
        open={about}
        onClose={() => setAbout(false)}
        title="About stream quality"
        icon="info"
        actions={<Button onClick={() => setAbout(false)}>Got it</Button>}
      >
        <p>
          Auto plays each video at the best quality it has, up to 1080p at 60 frames a second, which is the
          most Discord carries.
        </p>
        <p>
          Pick a lower setting if someone watching has a poor connection. Bigger videos are scaled down to
          fit, never stretched, and the bitrate (and what is downloaded) drops with it.
        </p>
        <p>
          Quality changes apply live: the stream stays up and what is playing carries on from where it was.
        </p>
      </Dialog>

      <Dialog
        open={signOut}
        onClose={() => setSignOut(false)}
        title="Log out?"
        icon="logout"
        danger
        actions={
          <>
            <Button onClick={() => setSignOut(false)}>Cancel</Button>
            <Button
              danger
              onClick={() => {
                setSignOut(false);
                void logout();
              }}
            >
              Log out
            </Button>
          </>
        }
      >
        You will need the password to use this remote again. Whatever is playing keeps playing.
      </Dialog>
    </section>
  );
}
