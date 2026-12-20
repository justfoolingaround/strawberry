import * as v from "valibot";

/** The shapes the server sends (see webui/API.md). They are checked where they arrive, in
 * `api.ts` and `ws.ts`, and the types the rest of the app uses are read off them, so what is
 * checked and what is assumed cannot drift apart. */

const nullable = <S extends v.GenericSchema>(schema: S) => v.nullable(schema);

const Mode = v.picklist(["go_live", "camera", "audio"]);
const Status = v.picklist(["idle", "connecting", "playing", "paused", "error"]);
const Profile = v.picklist(["high", "balanced", "fast"]);
const Kind = v.picklist(["file", "url"]);
const Resolution = v.picklist(["auto", "1080p", "720p", "480p", "360p", "240p"]);
const FrameRate = v.union([v.literal("auto"), v.literal(60), v.literal(30), v.literal(15)]);
const Health = v.picklist(["smooth", "catching_up", "poor"]);

const Item = v.object({
  id: v.string(),
  title: v.string(),
  kind: Kind,
  detail: v.string(),
  /** seconds: files when queued, links once looked up */
  duration: nullable(v.number()),
});

/** One line of what was played: `source` is what to queue it again from ("" if it cannot be). */
const Played = v.object({
  title: v.string(),
  kind: Kind,
  detail: v.string(),
  source: v.string(),
  channel: nullable(v.string()),
  started_at: v.number(),
  seconds: nullable(v.number()),
  reason: nullable(v.string()),
});

const Channel = v.object({
  guild_id: nullable(v.string()),
  channel_id: v.string(),
  guild_name: nullable(v.string()),
  channel_name: nullable(v.string()),
});

const Settings = v.object({
  mode: Mode,
  codec: v.string(),
  profile: Profile,
  resolution: Resolution,
  fps: FrameRate,
  keep_open: v.boolean(),
});

/** A session that stopped without being left, and could carry on. */
const Resume = v.object({
  channel: v.string(),
  /** items that would be picked up, the one that was playing included */
  queued: v.number(),
  title: nullable(v.string()),
  position: v.number(),
});

const Buffering = v.object({
  have: v.number(),
  need: v.number(),
  eta: nullable(v.number()),
  /** `2.4MiB/10MiB (for approx. 2 seconds)`: shown as it is */
  text: v.string(),
  fraction: v.number(),
});

export const StateSchema = v.object({
  /** server run and change counter: never replace a newer state with an older one */
  boot: v.string(),
  rev: v.number(),
  status: Status,
  /** while connecting: what is happening, for the spinner caption */
  phase: nullable(v.string()),
  ready: v.boolean(),
  channel: nullable(Channel),
  settings: Settings,
  current: nullable(Item),
  position: v.number(),
  position_at: v.number(),
  duration: nullable(v.number()),
  seekable: v.boolean(),
  /** seconds into the media that is ready to send (null: not read ahead) */
  buffered: nullable(v.number()),
  queue: v.array(Item),
  error: nullable(v.string()),
  /** set while playback waits on what has not been made yet */
  buffering: nullable(Buffering),
  /** not in a channel, but the last session could be picked up */
  resume: nullable(Resume),
  /** a stream is open (status screen or an item) */
  live: v.boolean(),
  /** the stream can be watched at /api/preview.mjpg */
  preview: v.boolean(),
  /** the next item is already opened; null with nothing queued */
  up_next_ready: nullable(v.boolean()),
  /** how the stream is holding up; null when not streaming */
  health: nullable(Health),
});

const DirChannel = v.object({ id: v.string(), name: v.string(), stage: v.boolean() });
const DirectChat = v.object({
  id: v.string(),
  name: v.string(),
  group: v.boolean(),
  members: v.number(),
  icon: nullable(v.string()),
});
export const DirectorySchema = v.object({
  guilds: v.array(
    v.object({ id: v.string(), name: v.string(), icon: nullable(v.string()), channels: v.array(DirChannel) }),
  ),
  /** direct messages and group chats, most recently active first */
  direct: v.array(DirectChat),
});

export const ListingSchema = v.object({
  path: v.string(),
  parent: nullable(v.string()),
  entries: v.array(
    v.object({ name: v.string(), kind: v.picklist(["dir", "file"]), size: nullable(v.number()) }),
  ),
});

export const InfoSchema = v.object({
  codecs: v.array(v.string()),
  modes: v.array(Mode),
  profiles: v.array(Profile),
  resolutions: v.array(Resolution),
  frame_rates: v.array(FrameRate),
  media_browsing: v.boolean(),
  version: v.string(),
  developer_tools: v.boolean(),
});

const MediaRates = v.object({
  frames: v.number(),
  packets: v.number(),
  bytes: v.number(),
  fps: v.number(),
  packets_per_second: v.number(),
  kbps: v.number(),
});

export const StatsSchema = v.object({
  at: v.number(),
  uptime_seconds: v.number(),
  connected: v.boolean(),
  streaming: v.boolean(),
  stream: nullable(
    v.object({
      width: v.number(),
      height: v.number(),
      fps: v.number(),
      bitrate_kbps: v.number(),
      codec: nullable(v.string()),
    }),
  ),
  latency: v.object({
    gateway_ms: nullable(v.number()),
    media_ms: nullable(v.number()),
    media_average_ms: nullable(v.number()),
    media_worst_ms: nullable(v.number()),
    media_kind: nullable(v.picklist(["stream", "voice"])),
    heartbeats_sent: v.number(),
    heartbeats_acked: v.number(),
  }),
  video: MediaRates,
  audio: MediaRates,
  feedback: v.object({
    nack_messages: v.number(),
    nack_requested: v.number(),
    nack_answered: v.number(),
    pli: v.number(),
    fir: v.number(),
    other: v.number(),
    rtx_resent: v.number(),
    rtx_cached: v.number(),
  }),
  drops: v.object({
    source_video: v.number(),
    source_audio: v.number(),
    slips: v.number(),
    stalls: v.number(),
  }),
  buffer: v.object({
    seconds_ahead: nullable(v.number()),
    bytes_ahead: nullable(v.number()),
    fill_kbps: nullable(v.number()),
  }),
  process: v.object({
    cpu_percent: v.number(),
    memory_mb: nullable(v.number()),
    threads: v.number(),
    loop_lag_ms: v.number(),
  }),
});

const NoticeLevel = v.picklist(["info", "success", "warning", "error"]);

/** What the server says happened. `kind` picks the treatment. */
const NoticeFields = {
  id: v.string(),
  level: NoticeLevel,
  kind: v.picklist(["queued", "playlist", "upnext", "success", "info", "warning", "error"]),
  title: nullable(v.string()),
  message: v.string(),
  ttl_ms: v.number(),
  /** playlist: how many were added */
  count: v.optional(v.number()),
  /** upnext: seconds until it starts */
  seconds: v.optional(v.number()),
  /** queued: where in the queue it went */
  position: v.optional(v.number()),
};

export const WsMessageSchema = v.variant("type", [
  v.object({ type: v.literal("state"), state: StateSchema }),
  v.object({ type: v.literal("notice"), ...NoticeFields }),
]);

export const PlayedSchema = v.array(Played);

export type Mode = v.InferOutput<typeof Mode>;
export type Item = v.InferOutput<typeof Item>;
export type Played = v.InferOutput<typeof Played>;
export type Channel = v.InferOutput<typeof Channel>;
export type Resolution = v.InferOutput<typeof Resolution>;
export type FrameRate = v.InferOutput<typeof FrameRate>;
export type Health = v.InferOutput<typeof Health>;
export type Resume = v.InferOutput<typeof Resume>;
export type State = v.InferOutput<typeof StateSchema>;
export type Directory = v.InferOutput<typeof DirectorySchema>;
export type Listing = v.InferOutput<typeof ListingSchema>;
export type Info = v.InferOutput<typeof InfoSchema>;
export type MediaRates = v.InferOutput<typeof MediaRates>;
export type Stats = v.InferOutput<typeof StatsSchema>;
export type NoticeLevel = v.InferOutput<typeof NoticeLevel>;
export type Notice = v.InferOutput<ReturnType<typeof v.object<typeof NoticeFields>>>;
export type WsMessage = v.InferOutput<typeof WsMessageSchema>;
/** A change to the settings: only what is given is changed. */
export type SettingsUpdate = Partial<v.InferOutput<typeof Settings>>;

/** Whether this browser is signed in; "unknown" until the first answer. */
export type Auth = "unknown" | "in" | "out";
/** The live connection to the server. */
export type WsStatus = "connecting" | "open" | "closed";
