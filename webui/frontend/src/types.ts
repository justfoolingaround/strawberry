export type Mode = "go_live" | "camera" | "audio";
export type Status = "idle" | "connecting" | "playing" | "paused" | "error";
export type Profile = "high" | "balanced" | "fast";

export interface Item { id: string; title: string; kind: "file" | "url"; detail: string }
export interface Channel {
  guild_id: string | null;
  channel_id: string;
  guild_name: string | null;
  channel_name: string | null;
}
export type Resolution = "auto" | "1080p" | "720p" | "480p" | "360p" | "240p";
export type FrameRate = "auto" | 60 | 30 | 15;
export interface Settings {
  mode: Mode; codec: string; profile: Profile;
  resolution: Resolution; fps: FrameRate; keep_open: boolean;
}
/** A change to the settings: only what is given is changed. */
export type SettingsUpdate = Partial<Settings>;
export interface State {
  /** server run and change counter: never replace a newer state with an older one */
  boot: string;
  rev: number;
  status: Status;
  /** while connecting: what is happening, for the spinner caption */
  phase: string | null;
  ready: boolean;
  channel: Channel | null;
  settings: Settings;
  current: Item | null;
  position: number;
  position_at: number;
  duration: number | null;
  seekable: boolean;
  /** seconds into the media that is ready to send (null: not read ahead) */
  buffered: number | null;
  queue: Item[];
  error: string | null;
  /** set while playback waits on what has not been made yet */
  buffering: Buffering | null;
  /** not in a channel, but the last session could be picked up */
  resume: Resume | null;
  /** a stream is open (status screen or an item) */
  live: boolean;
  /** the stream can be watched at /api/preview.mjpg */
  preview: boolean;
}
/** A session that stopped without being left, and could carry on. */
export interface Resume {
  channel: string;
  /** items that would be picked up, the one that was playing included */
  queued: number;
  title: string | null;
  position: number;
}
export interface Buffering {
  have: number;
  need: number;
  eta: number | null;
  /** `2.4MiB/10MiB (for approx. 2 seconds)`: shown as it is */
  text: string;
  fraction: number;
}
export interface DirChannel { id: string; name: string; stage: boolean }
export interface DirectChat { id: string; name: string; group: boolean; members: number; icon: string | null }
export interface Directory {
  guilds: { id: string; name: string; icon: string | null; channels: DirChannel[] }[];
  /** direct messages and group chats, most recently active first */
  direct: DirectChat[];
}
export interface FileEntry { name: string; kind: "dir" | "file"; size: number | null }
export interface Listing { path: string; parent: string | null; entries: FileEntry[] }
export interface Info {
  codecs: string[];
  modes: Mode[];
  profiles: string[];
  resolutions: Resolution[];
  frame_rates: FrameRate[];
  media_browsing: boolean;
  version: string;
  developer_tools: boolean;
}

export interface Latency {
  gateway_ms: number | null;
  media_ms: number | null;
  media_average_ms: number | null;
  media_worst_ms: number | null;
  media_kind: "stream" | "voice" | null;
  heartbeats_sent: number;
  heartbeats_acked: number;
}
export interface MediaRates {
  frames: number; packets: number; bytes: number;
  fps: number; packets_per_second: number; kbps: number;
}
export interface Feedback {
  nack_messages: number; nack_requested: number; nack_answered: number;
  pli: number; fir: number; other: number; rtx_resent: number; rtx_cached: number;
}
export interface Drops { source_video: number; source_audio: number; slips: number; stalls: number }
export interface BufferReading { seconds_ahead: number | null; bytes_ahead: number | null; fill_kbps: number | null }
export interface StreamReading { width: number; height: number; fps: number; bitrate_kbps: number; codec: string | null }
export interface ProcessReading { cpu_percent: number; memory_mb: number | null; threads: number; loop_lag_ms: number }
export interface Stats {
  at: number;
  uptime_seconds: number;
  connected: boolean;
  streaming: boolean;
  stream: StreamReading | null;
  latency: Latency;
  video: MediaRates;
  audio: MediaRates;
  feedback: Feedback;
  drops: Drops;
  buffer: BufferReading;
  process: ProcessReading;
}
export type WsMessage =
  | { type: "state"; state: State }
  | ({ type: "notice" } & Notice);
export type NoticeLevel = "info" | "success" | "warning" | "error";
/** What the server says happened. `kind` picks the treatment. */
export interface Notice {
  id: string;
  level: NoticeLevel;
  kind: "queued" | "playlist" | "upnext" | "success" | "info" | "warning" | "error";
  title: string | null;
  message: string;
  ttl_ms: number;
  /** playlist: how many were added */
  count?: number;
  /** upnext: seconds until it starts */
  seconds?: number;
  /** queued: where in the queue it went */
  position?: number;
}
