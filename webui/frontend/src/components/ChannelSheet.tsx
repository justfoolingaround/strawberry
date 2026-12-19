import { useEffect, useState } from "preact/hooks";
import { api } from "../api";
import { act, channelOpen, reportError, state } from "../store";
import type { Directory } from "../types";
import { Avatar, Button, Icon, Loading, Sheet, TextField } from "./ui";

/** The place for "direct messages and group chats" (they have no server). */
const DIRECT = "@dm";
/** A list this long gets a filter box. */
const FILTER_FROM = 8;

const matches = (name: string, query: string) => name.toLowerCase().includes(query.trim().toLowerCase());

/** Where the stream goes: a server's voice channel, a DM, or a group chat.
 * Two plain steps, both lists that scroll in the sheet: pick a server or chat
 * list, then pick the channel (or the chat) in it. */
export function ChannelSheet() {
  const s = state.value;
  const open = channelOpen.value;
  const [dir, setDir] = useState<Directory | null>(null);
  const [where, setWhere] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setLoading(true);
    void api.directory().then((d) => {
      setDir(d);
      // start where you are; with only one place to look, go straight in
      const ch = state.value?.channel;
      const places = (d.direct.length > 0 ? 1 : 0) + d.guilds.length;
      setWhere(ch ? (ch.guild_id ?? DIRECT) : places === 1 ? (d.direct.length > 0 ? DIRECT : d.guilds[0].id) : null);
    }).catch(reportError).finally(() => setLoading(false));
  }, [open]);

  const close = () => { channelOpen.value = false; };
  const ch = s?.channel;
  const join = async (id: string, guildId: string | null) => { if (await act(() => api.join(id, guildId))) close(); };
  const go = (next: string | null) => { setWhere(next); setQuery(""); };

  const guilds = dir?.guilds ?? [];
  const direct = dir?.direct ?? [];
  const guild = guilds.find((g) => g.id === where) ?? null;
  const places = (direct.length > 0 ? 1 : 0) + guilds.length;
  const canGoBack = where !== null && places > 1;
  const title = where === null ? (ch ? "Change channel" : "Join a channel") : where === DIRECT ? "Direct messages" : (guild?.name ?? "Server");

  const filter = (count: number) => count >= FILTER_FROM && (
    <TextField id="channel-filter" label="Filter" leading="search" value={query} onInput={setQuery} />
  );

  return (
    <Sheet open={open} onClose={close} title={title}
      back={canGoBack ? { label: "Back to servers and chats", onClick: () => go(null) } : undefined}>
      {loading && <div class="library-busy"><Loading label="Loading channels" /></div>}

      {!loading && where === null && (
        <>
          {filter(places)}
          <ul class="list" aria-label="Servers and chats">
            {direct.length > 0 && matches("Direct messages and groups", query) && (
              <li>
                <button type="button" class="li li-action state" onClick={() => go(DIRECT)}>
                  <span class="avatar" aria-hidden="true"><Icon name="chat" /></span>
                  <span class="li-text">
                    <span class="md-body-large">Direct messages and groups</span>
                    <span class="li-supporting md-body-medium">{direct.length} {direct.length === 1 ? "chat" : "chats"}, joined as a call</span>
                  </span>
                  {ch && !ch.guild_id && <span class="md-label-large here"><Icon name="check" /> Joined</span>}
                  <Icon name="chevron_right" class="li-trail" />
                </button>
              </li>
            )}
            {guilds.filter((g) => matches(g.name, query)).map((g) => (
              <li key={g.id}>
                <button type="button" class="li li-action state" onClick={() => go(g.id)}>
                  <Avatar src={g.icon}>{[...g.name][0]?.toUpperCase() ?? "?"}</Avatar>
                  <span class="li-text">
                    <span class="md-body-large">{g.name}</span>
                    <span class="li-supporting md-body-medium">{g.channels.length} voice {g.channels.length === 1 ? "channel" : "channels"}</span>
                  </span>
                  {ch?.guild_id === g.id && <span class="md-label-large here"><Icon name="check" /> Joined</span>}
                  <Icon name="chevron_right" class="li-trail" />
                </button>
              </li>
            ))}
            {places === 0 && <li class="md-body-medium library-empty">No servers or chats found.</li>}
          </ul>
        </>
      )}

      {!loading && guild && (
        <>
          {filter(guild.channels.length)}
          <ul class="list" aria-label={`Voice channels in ${guild.name}`}>
            {guild.channels.length === 0 && <li class="md-body-medium library-empty">No voice channels here.</li>}
            {guild.channels.filter((c) => matches(c.name, query)).map((c) => (
              <li key={c.id} class="li">
                <Icon name="graphic_eq" class="li-lead" />
                <span class="li-text">
                  <span class="md-body-large">{c.name}</span>
                  {c.stage && <span class="li-supporting md-body-medium">Stage channel</span>}
                </span>
                {ch?.channel_id === c.id
                  ? <span class="md-label-large here"><Icon name="check" /> Joined</span>
                  : <Button variant="tonal" aria-label={`Join ${c.name}`} onClick={() => join(c.id, guild.id)}>Join</Button>}
              </li>
            ))}
          </ul>
        </>
      )}

      {!loading && where === DIRECT && (
        <>
          {filter(direct.length)}
          <ul class="list" aria-label="Direct messages and groups">
            {direct.length === 0 && <li class="md-body-medium library-empty">No direct messages.</li>}
            {direct.filter((d) => matches(d.name, query)).map((d) => (
              <li key={d.id} class="li">
                <Avatar src={d.icon}><Icon name={d.group ? "group" : "chat"} /></Avatar>
                <span class="li-text">
                  <span class="md-body-large">{d.name}</span>
                  <span class="li-supporting md-body-medium">{d.group ? `Group chat, ${d.members + 1} people` : "Direct message"}</span>
                </span>
                {ch?.channel_id === d.id
                  ? <span class="md-label-large here"><Icon name="check" /> Joined</span>
                  : <Button variant="tonal" aria-label={`Join the call with ${d.name}`} onClick={() => join(d.id, null)}>Join</Button>}
              </li>
            ))}
          </ul>
          <p class="md-body-small sheet-note">Joining starts a call without ringing anyone; they see it on their side.</p>
        </>
      )}
    </Sheet>
  );
}
