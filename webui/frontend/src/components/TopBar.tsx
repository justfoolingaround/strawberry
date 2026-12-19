import { useState } from "preact/hooks";
import { api } from "../api";
import { connection } from "../format";
import { act, channelOpen, state, wsStatus } from "../store";
import type { Tab } from "../store";
import { Button, Chip, Dialog, Icon, MenuButton } from "./ui";

/** The link to the server and to Discord: an icon and a word. */
export function ConnectionStatus() {
  const c = connection(wsStatus.value, state.value?.ready);
  const icon = c.kind === "connected" ? "check_circle" : c.kind === "connecting" ? "sync" : "cloud_off";
  return (
    <span class={`conn conn-${c.kind} md-label-large`} role="status">
      <Icon name={icon} /> <span>{c.label}</span>
    </span>
  );
}

/** The channel as a chip; its menu changes it or leaves it. */
function ChannelChip() {
  const ch = state.value?.channel;
  const [confirm, setConfirm] = useState(false);
  if (!ch) {
    return <Chip icon="group" class="channel-chip" onClick={() => (channelOpen.value = true)}>Join a channel</Chip>;
  }
  const name = ch.channel_name ?? ch.channel_id;
  const full = ch.guild_name ? `${ch.guild_name} · ${name}` : name;
  return (
    <>
      <MenuButton label="Channel" entries={[
        { label: "Change channel", icon: "swap_horiz", onSelect: () => (channelOpen.value = true) },
        { label: "Leave channel", icon: "call_end", danger: true, onSelect: () => setConfirm(true) },
      ]} render={(props) => (
        <Chip icon={ch.guild_id ? "graphic_eq" : "chat"} trailing="arrow_drop_down" class="channel-chip"
          title={`${full}: change or leave`} aria-label={`Channel: ${full}. Change or leave`} {...props}>
          {full}
        </Chip>
      )} />
      <Dialog open={confirm} onClose={() => setConfirm(false)} title="Leave the channel?" icon="call_end" danger
        actions={<>
          <Button onClick={() => setConfirm(false)}>Stay</Button>
          <Button danger onClick={() => { setConfirm(false); void act(api.leave); }}>Leave</Button>
        </>}>
        The stream stops and {full} no longer sees it. Your queue is kept.
      </Dialog>
    </>
  );
}

export function TopBar({ screen }: { screen: Tab }) {
  return (
    <header class="topbar">
      {screen === "remote"
        ? <><h1 class="sr-only">Remote</h1><ChannelChip /></>
        : <h1 class="md-title-large">{screen === "stats" ? "Statistics" : "Settings"}</h1>}
      <ConnectionStatus />
    </header>
  );
}
