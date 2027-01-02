import { useState } from "preact/hooks";
import { api } from "../api";
import { connection, HEALTH_LABEL } from "../describe";
import { channelOpen, go, statsVisible, type Tab } from "../nav";
import { act, state, wsStatus } from "../session";
import { Button, Chip, Dialog, Icon, MenuButton } from "./ui";

/** The link to the server and to Discord: an icon and a word. */
function ConnectionStatus() {
  const c = connection(wsStatus.value, state.value?.ready);
  const health = c.kind === "connected" ? (state.value?.health ?? null) : null;
  const icon = c.kind === "connected" ? "check_circle" : c.kind === "connecting" ? "sync" : "cloud_off";
  const label = health ? HEALTH_LABEL[health] : c.label;
  const tone = health ? `health-${health}` : `conn-${c.kind}`;
  const body = (
    <>
      <Icon name={icon} /> <span>{label}</span>
    </>
  );
  // a small readout that stays put; with developer tools on it opens Statistics
  return statsVisible() && health ? (
    <button
      type="button"
      class={`conn ${tone} md-label-large state`}
      aria-label={`${label}. Open statistics`}
      onClick={() => go("stats")}
    >
      {body}
    </button>
  ) : (
    <span class={`conn ${tone} md-label-large`} role="status">
      {body}
    </span>
  );
}

/** The channel as a chip; its menu changes it or leaves it. */
function ChannelChip() {
  const ch = state.value?.channel;
  const [confirm, setConfirm] = useState(false);
  if (!ch) {
    return (
      <Chip icon="group" class="channel-chip" onClick={() => (channelOpen.value = true)}>
        Join a channel
      </Chip>
    );
  }
  const name = ch.channel_name ?? ch.channel_id;
  const full = ch.guild_name ? `${ch.guild_name} · ${name}` : name;
  return (
    <>
      <MenuButton
        label="Channel"
        entries={[
          { label: "Change channel", icon: "swap_horiz", onSelect: () => (channelOpen.value = true) },
          { label: "Leave channel", icon: "call_end", danger: true, onSelect: () => setConfirm(true) },
        ]}
        render={(props) => (
          <Chip
            icon={ch.guild_id ? "graphic_eq" : "chat"}
            trailing="arrow_drop_down"
            class="channel-chip"
            title={`${full}: change or leave`}
            aria-label={`Channel: ${full}. Change or leave`}
            {...props}
          >
            {full}
          </Chip>
        )}
      />
      <Dialog
        open={confirm}
        onClose={() => setConfirm(false)}
        title="Leave the channel?"
        icon="call_end"
        danger
        actions={
          <>
            <Button onClick={() => setConfirm(false)}>Stay</Button>
            <Button
              danger
              onClick={() => {
                setConfirm(false);
                void act(api.leave);
              }}
            >
              Leave
            </Button>
          </>
        }
      >
        The stream stops and {full} no longer sees it. Your queue is kept.
      </Dialog>
    </>
  );
}

const TITLES: Record<Exclude<Tab, "remote">, string> = {
  search: "Search",
  library: "Library",
  stats: "Statistics",
  settings: "Settings",
};

/** Shown whenever nothing is being kept, so it is never on by accident. */
function IncognitoMark() {
  if (!state.value?.settings.incognito) return null;
  return (
    <Chip icon="visibility_off" title="Incognito: nothing is kept in the history or the log">
      Incognito
    </Chip>
  );
}

export function TopBar({ screen }: { screen: Tab }) {
  return (
    <header class="topbar">
      {screen === "remote" ? (
        <>
          <h1 class="sr-only">Remote</h1>
          <ChannelChip />
        </>
      ) : (
        <h1 class="md-title-large">{TITLES[screen]}</h1>
      )}
      <IncognitoMark />
      <ConnectionStatus />
    </header>
  );
}
