import * as v from "valibot";

/** The shapes the server sends (see webui/API.md). They are checked where they arrive, in
 * `api.ts` and `ws.ts`, and the types the rest of the app uses are read off them, so what is
 * checked and what is assumed cannot drift apart. */

/** Queue titles are limited by Unicode code points. */
export const QUEUE_TITLE_LIMIT = 200;

const nullable = <S extends v.GenericSchema>(schema: S) => v.nullable(schema);

const Mode = v.picklist(["go_live", "camera", "audio"]);
const Status = v.picklist(["idle", "connecting", "playing", "paused", "error"]);
const Profile = v.picklist(["high", "balanced", "fast"]);
const Kind = v.picklist(["file", "url"]);
const Resolution = v.picklist(["auto", "1080p", "720p", "480p", "360p", "240p"]);
const FrameRate = v.union([v.literal("auto"), v.literal(60), v.literal(30), v.literal(15)]);
const Health = v.picklist(["smooth", "catching_up", "poor"]);

const Item = v.object({
  auto: v.boolean(),
  id: v.string(),
  title: v.string(),
  kind: Kind,
  detail: v.string(),
  /** seconds: files when queued, links once looked up */
  duration: nullable(v.number()),
  /** who made it, once looked up */
  channel: nullable(v.string()),
  /** the name of the place it is from, like "YouTube" */
  site: nullable(v.string()),
  /** from an adult source: its thumbnail may be blurred */
  adult: v.boolean(),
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
  autoplay: v.boolean(),
  keep_open: v.boolean(),
  /** adult sources: hidden when "off", thumbnails blurred when "blur" */
  adult: v.picklist(["off", "blur", "show"]),
  /** leave no trace: nothing in the history, no saved queue, titles out of the log */
  incognito: v.boolean(),
  /** "auto" shows the track in the first preferred language the item has */
  subtitles: v.picklist(["auto", "off"]),
  /** languages shown automatically, best first */
  subtitle_languages: v.array(v.string()),
  /** "auto" uses what the device survey found best; "off" keeps to the CPU */
  hardware: v.picklist(["auto", "off"]),
});

const SubtitleTrack = v.object({
  id: v.string(),
  label: v.string(),
  /** ISO code, e.g. `en` or `pt-br` */
  language: nullable(v.string()),
  forced: v.boolean(),
  default: v.boolean(),
});

/** What can be shown for the item playing, and what is. */
const Subtitles = v.object({
  tracks: v.array(SubtitleTrack),
  /** the id of the track on screen */
  selected: nullable(v.string()),
  /** `auto`, `off` or the id of the track asked for */
  mode: v.string(),
  /** the chosen track is still being read */
  loading: v.boolean(),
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
  /** seconds behind the broadcaster of a live item; null unless it says */
  behind_live: nullable(v.number()),
  /** the item's subtitle tracks; null when nothing is playing */
  subtitles: nullable(Subtitles),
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

/** A place a search can look; the server says which there are. */
/** A glyph an extension brings: SVG path data and the box it is drawn in. */
const Glyph = v.object({ path: v.string(), viewbox: v.string() });
const SearchSource = v.object({
  id: v.string(),
  label: v.string(),
  hint: v.string(),
  adult: v.boolean(),
  icon: nullable(Glyph),
});

/** One thing a search found. `playable` is false for what cannot be played now (an offline channel). */
const SearchHit = v.object({
  source: v.string(),
  url: v.string(),
  title: v.string(),
  channel: nullable(v.string()),
  duration: nullable(v.number()),
  live: v.boolean(),
  playable: v.boolean(),
  thumbnail: nullable(v.string()),
  /** a line under the title: a game and viewers, or "Offline" */
  detail: nullable(v.string()),
  /** from an adult source: its thumbnail may be blurred */
  adult: v.boolean(),
});
export const SearchSchema = v.array(SearchHit);

/** One extension as the server found it, and whether it has settings to show. */
const Extension = v.object({
  id: v.string(),
  name: v.string(),
  kind: v.picklist(["source", "dependency"]),
  version: v.string(),
  description: v.string(),
  icon: nullable(Glyph),
  state: v.picklist(["dormant", "ready", "failed"]),
  problem: nullable(v.string()),
  settings: v.boolean(),
});
export const ExtensionsSchema = v.array(Extension);

/** Any JSON value, as the server sends it. */
const Json: v.GenericSchema<Json> = v.lazy(() =>
  v.union([v.string(), v.number(), v.boolean(), v.null(), v.array(Json), v.record(v.string(), Json)]),
);
export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

/** An extension's settings: its JSON Schema, the values, and which secrets are set
 * (a secret's value is never sent). */
export const SettingsFormSchema = v.object({
  schema: v.record(v.string(), Json),
  values: v.record(v.string(), Json),
  secrets: v.record(v.string(), v.boolean()),
});

export const InfoSchema = v.object({
  codecs: v.array(v.string()),
  modes: v.array(Mode),
  profiles: v.array(Profile),
  resolutions: v.array(Resolution),
  frame_rates: v.array(FrameRate),
  media_browsing: v.boolean(),
  search: v.array(SearchSource),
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
    cores: v.array(v.number()),
    busiest_threads: v.array(v.object({ name: v.string(), cpu_percent: v.number() })),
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
export type SearchHit = v.InferOutput<typeof SearchHit>;
export type SearchSource = v.InferOutput<typeof SearchSource>;
export type Extension = v.InferOutput<typeof Extension>;
export type SettingsForm = v.InferOutput<typeof SettingsFormSchema>;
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

const ListingEntry = v.object({
  url: v.string(),
  title: nullable(v.string()),
  duration: nullable(v.number()),
});

const ProbeJob = v.object({
  kind: v.picklist(["fixture", "encode", "decode", "pipeline"]),
  width: v.number(),
  height: v.number(),
  fps: v.number(),
  encoder: v.string(),
  decoder: v.string(),
  scale: v.string(),
  clip: v.string(),
  /** the bitrate it was encoded at, in bits a second; 0 for the default */
  bitrate: v.number(),
});

const ProbeResult = v.object({
  job: ProbeJob,
  status: v.picklist(["ok", "unavailable", "failed", "timeout", "invalid"]),
  reason: v.string(),
  /** what went wrong, safe to show */
  explanation: v.string(),
  /** what would fix it, when something would */
  remedy: v.string(),
  fps: v.number(),
  cores: v.number(),
  /** pipelines: how many times faster than real time */
  realtime: v.number(),
  frames: v.number(),
  keyframes: v.number(),
});

const PlanPoint = v.object({ width: v.number(), height: v.number(), fps: v.number() });

const Qualified = v.object({
  point: PlanPoint,
  encoder: v.string(),
  decoder: v.string(),
  realtime: v.number(),
  cores: v.number(),
  /** what was decoded to make `point`, when it was not `point` itself (scaled or rate-cut) */
  source: nullable(PlanPoint),
});

const Recommendation = v.object({
  encoder: v.string(),
  decoders: v.array(v.tuple([v.string(), v.string()])),
  scale: v.string(),
  qualified: v.array(Qualified),
  prefer_codecs: v.array(v.string()),
  rationale: v.array(v.string()),
  /** what the largest clip can be turned into, when it cannot be sent as it is */
  transitions: v.array(Qualified),
});

const Survey = v.object({
  version: v.number(),
  machine: v.string(),
  cpus: v.number(),
  pyav: v.string(),
  libavcodec: v.string(),
  results: v.array(ProbeResult),
  recommendation: Recommendation,
  /** when it was made, in seconds since 1970; 0 when saved before surveys had dates */
  made_at: v.number(),
});

export const DiagnosticsSchema = v.object({
  state: v.picklist(["idle", "running", "done", "failed", "cancelled"]),
  results: v.array(ProbeResult),
  survey: nullable(Survey),
  error: nullable(v.string()),
  /** counts surveys started since the server started */
  run: v.number(),
  /** a stop was asked for; the test in hand is finishing */
  stopping: v.boolean(),
  /** whether a survey may start now, and why not */
  can_start: v.boolean(),
  blocked: v.string(),
});
export type Diagnostics = v.InferOutput<typeof DiagnosticsSchema>;
export type ProbeResultOut = v.InferOutput<typeof ProbeResult>;

export const LinkListingSchema = v.object({
  multiple: v.boolean(),
  title: nullable(v.string()),
  entries: v.array(ListingEntry),
  truncated: v.boolean(),
});

export type LinkListing = v.InferOutput<typeof LinkListingSchema>;

const QueueTitle = v.optional(
  nullable(
    v.pipe(
      v.string(),
      v.check((s) => Array.from(s).length <= QUEUE_TITLE_LIMIT),
    ),
  ),
);
/** The longest link the server queues (a magnet with many trackers runs past 2 KB). */
const URL_LIMIT = 8192;
const ChosenItem = v.object({
  url: v.pipe(
    v.string(),
    v.check((s) => Array.from(s).length <= URL_LIMIT),
  ),
  title: QueueTitle,
  duration: v.optional(nullable(v.pipe(v.number(), v.minValue(0)))),
});
export const EnqueueManySchema = v.object({
  items: v.pipe(v.array(ChosenItem), v.minLength(1), v.maxLength(500)),
  play_next: v.optional(v.boolean()),
  title: QueueTitle,
});
export type EnqueueManyRequest = v.InferOutput<typeof EnqueueManySchema>;
