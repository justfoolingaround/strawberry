import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api } from "../api";
import {
  DIRECT,
  FILTER_FROM,
  initialOf,
  matches,
  openingPlace,
  placeCount,
  plural,
  sheetTitle,
} from "../channels";
import { channelOpen } from "../nav";
import { act, reportError, state } from "../session";
import type { Channel, Directory } from "../types";
import { Avatar, Button, Icon, Loading, Sheet, TextField } from "./ui";

/** The directory of servers and chats, fetched each time the sheet opens. */
function useDirectory(open: boolean): { dir: Directory | null; loading: boolean } {
  const [dir, setDir] = useState<Directory | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!open) return;
    setLoading(true);
    api
      .directory()
      .then(setDir)
      .catch(reportError)
      .finally(() => setLoading(false));
  }, [open]);
  return { dir, loading };
}

const Joined = () => (
  <span class="md-label-large here">
    <Icon name="check" /> Joined
  </span>
);

const Filter = ({ count, query, onInput }: { count: number; query: string; onInput: (v: string) => void }) =>
  count >= FILTER_FROM ? (
    <TextField id="channel-filter" label="Filter" leading="search" value={query} onInput={onInput} />
  ) : null;

const Empty = ({ children }: { children: ComponentChildren }) => (
  <li class="md-body-medium library-empty">{children}</li>
);

/** A row that opens a place: a server, or the chats. */
function PlaceRow(props: {
  lead: ComponentChildren;
  title: string;
  detail: string;
  joined: boolean;
  onOpen: () => void;
}) {
  return (
    <li>
      <button type="button" class="li li-action state" onClick={props.onOpen}>
        {props.lead}
        <span class="li-text">
          <span class="md-body-large">{props.title}</span>
          <span class="li-supporting md-body-medium">{props.detail}</span>
        </span>
        {props.joined && <Joined />}
        <Icon name="chevron_right" class="li-trail" />
      </button>
    </li>
  );
}

/** A row that joins a call: the name, what it is, and Join (or that you are in it). */
function JoinRow(props: {
  lead: ComponentChildren;
  title: string;
  detail: string | null;
  joined: boolean;
  joinLabel: string;
  onJoin: () => void;
}) {
  return (
    <li class="li">
      {props.lead}
      <span class="li-text">
        <span class="md-body-large">{props.title}</span>
        {props.detail && <span class="li-supporting md-body-medium">{props.detail}</span>}
      </span>
      {props.joined ? (
        <Joined />
      ) : (
        <Button variant="tonal" aria-label={props.joinLabel} onClick={props.onJoin}>
          Join
        </Button>
      )}
    </li>
  );
}

interface ListProps {
  query: string;
  joined: Channel | null;
}

function Places({
  dir,
  query,
  joined,
  onOpen,
}: ListProps & { dir: Directory; onOpen: (where: string) => void }) {
  const { direct, guilds } = dir;
  const showChats = direct.length > 0 && matches("Direct messages and groups", query);
  return (
    <ul class="list" aria-label="Servers and chats">
      {showChats && (
        <PlaceRow
          lead={
            <span class="avatar" aria-hidden="true">
              <Icon name="chat" />
            </span>
          }
          title="Direct messages and groups"
          detail={`${plural(direct.length, "chat")}, joined as a call`}
          joined={joined !== null && !joined.guild_id}
          onOpen={() => onOpen(DIRECT)}
        />
      )}
      {guilds
        .filter((g) => matches(g.name, query))
        .map((g) => (
          <PlaceRow
            key={g.id}
            lead={<Avatar src={g.icon}>{initialOf(g.name)}</Avatar>}
            title={g.name}
            detail={plural(g.channels.length, "voice channel")}
            joined={joined?.guild_id === g.id}
            onOpen={() => onOpen(g.id)}
          />
        ))}
      {placeCount(dir) === 0 && <Empty>No servers or chats found.</Empty>}
    </ul>
  );
}

function GuildChannels({
  guild,
  query,
  joined,
  onJoin,
}: ListProps & { guild: Directory["guilds"][number]; onJoin: (id: string, guildId: string | null) => void }) {
  return (
    <ul class="list" aria-label={`Voice channels in ${guild.name}`}>
      {guild.channels.length === 0 && <Empty>No voice channels here.</Empty>}
      {guild.channels
        .filter((c) => matches(c.name, query))
        .map((c) => (
          <JoinRow
            key={c.id}
            lead={<Icon name="graphic_eq" class="li-lead" />}
            title={c.name}
            detail={c.stage ? "Stage channel" : null}
            joined={joined?.channel_id === c.id}
            joinLabel={`Join ${c.name}`}
            onJoin={() => onJoin(c.id, guild.id)}
          />
        ))}
    </ul>
  );
}

function DirectChats({
  direct,
  query,
  joined,
  onJoin,
}: ListProps & { direct: Directory["direct"]; onJoin: (id: string, guildId: string | null) => void }) {
  return (
    <>
      <ul class="list" aria-label="Direct messages and groups">
        {direct.length === 0 && <Empty>No direct messages.</Empty>}
        {direct
          .filter((d) => matches(d.name, query))
          .map((d) => (
            <JoinRow
              key={d.id}
              lead={
                <Avatar src={d.icon}>
                  <Icon name={d.group ? "group" : "chat"} />
                </Avatar>
              }
              title={d.name}
              detail={d.group ? `Group chat, ${d.members + 1} people` : "Direct message"}
              joined={joined?.channel_id === d.id}
              joinLabel={`Join the call with ${d.name}`}
              onJoin={() => onJoin(d.id, null)}
            />
          ))}
      </ul>
      <p class="md-body-small sheet-note">
        Joining starts a call without ringing anyone; they see it on their side.
      </p>
    </>
  );
}

const close = () => {
  channelOpen.value = false;
};

/** Where the stream goes: a server's voice channel, a DM, or a group chat.
 * Two plain steps, both lists that scroll in the sheet: pick a server or chat
 * list, then pick the channel (or the chat) in it. */
export function ChannelSheet() {
  const open = channelOpen.value;
  const joined = state.value?.channel ?? null;
  const { dir, loading } = useDirectory(open);
  const [where, setWhere] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  // each time the directory arrives, start where you are
  useEffect(() => {
    if (dir) setWhere(openingPlace(dir, state.value?.channel ?? null));
    setQuery("");
  }, [dir]);

  const goTo = (next: string | null) => {
    setWhere(next);
    setQuery("");
  };
  const join = async (id: string, guildId: string | null) => {
    if (await act(() => api.join(id, guildId))) close();
  };

  const guild = dir?.guilds.find((g) => g.id === where);
  const places = dir ? placeCount(dir) : 0;
  const canGoBack = where !== null && places > 1;
  const list = { query, joined };

  return (
    <Sheet
      open={open}
      onClose={close}
      title={sheetTitle(where, guild?.name, joined !== null)}
      back={canGoBack ? { label: "Back to servers and chats", onClick: () => goTo(null) } : undefined}
    >
      {loading && (
        <div class="library-busy">
          <Loading label="Loading channels" />
        </div>
      )}
      {!loading && dir && where === null && (
        <>
          <Filter count={places} query={query} onInput={setQuery} />
          <Places dir={dir} {...list} onOpen={goTo} />
        </>
      )}
      {!loading && guild && (
        <>
          <Filter count={guild.channels.length} query={query} onInput={setQuery} />
          <GuildChannels guild={guild} {...list} onJoin={join} />
        </>
      )}
      {!loading && dir && where === DIRECT && (
        <>
          <Filter count={dir.direct.length} query={query} onInput={setQuery} />
          <DirectChats direct={dir.direct} {...list} onJoin={join} />
        </>
      )}
    </Sheet>
  );
}
