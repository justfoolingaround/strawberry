//! REST request and response bodies.

use std::fmt;

use schemars::JsonSchema;
use serde::{Deserialize, Deserializer, Serialize};

use crate::redact::{HeadersShown, Shown, UrlShown};
use crate::state::VideoCodec;
use crate::track::{Subtitles, TrackRequest};

/// `GET /v2/node`: what the node is and how busy it is, for the client that asks.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct NodeInfo {
    /// Protocol version, `"2"`.
    pub version: String,
    /// This run of the node: another id means it was restarted, and its sessions are gone.
    pub id: String,
    /// The node's build identifier.
    pub build: String,
    /// The FFmpeg version the node links.
    pub ffmpeg: String,
    /// Codecs the node can encode and decode.
    pub codecs: Codecs,
    /// The device the node runs on.
    pub device: Device,
    /// Sessions of every client.
    pub sessions: u32,
    /// The share of the machine its streams are reckoned to need: 1 is all of it. Only what
    /// the device survey measured counts.
    pub load: f64,
    /// The `load` up to which streams are let in beside others; null if the node never refuses.
    #[schemars(required)]
    pub capacity: Option<f64>,
    /// Whether it is stopping: no new sessions.
    pub draining: bool,
    /// Milliseconds since the node started.
    pub uptime_ms: u64,
    /// The client that asks, and what it may do.
    pub client: ClientInfo,
}

/// A named client and its limits, in [`NodeInfo`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ClientInfo {
    /// Its name in the node's list of clients.
    pub name: String,
    /// Sessions it may have at once; null for any number.
    #[schemars(required)]
    pub sessions: Option<u32>,
    /// Sessions with a picture it may have at once; null for any number.
    #[schemars(required)]
    pub streams: Option<u32>,
    /// Whether it may play files of the node's media folders.
    pub local_files: bool,
    /// Whether it may drain the node.
    pub operator: bool,
}

/// Codec names, as FFmpeg-independent strings (e.g. `"H264"`).
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Codecs {
    /// Codecs the node can encode.
    pub encode: Vec<String>,
    /// Codecs the node can decode.
    pub decode: Vec<String>,
}

/// The device the node runs on.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Device {
    /// Device model (e.g. the board name).
    pub model: String,
    /// The route the device survey recommends, if surveyed.
    #[schemars(required)]
    pub route: Option<String>,
}

/// `op: stats` and `GET /v2/stats`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Stats {
    /// The client's sessions.
    pub sessions: u32,
    /// Those with a track that is not paused.
    pub playing: u32,
    /// Milliseconds since the node started.
    pub uptime_ms: u64,
    /// CPU usage.
    pub cpu: Cpu,
    /// Memory usage.
    pub memory: Memory,
    /// One entry per session of the client.
    pub streams: Vec<StreamStats>,
}

/// CPU usage in [`Stats`].
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Cpu {
    /// Logical cores.
    pub cores: u32,
    /// This process's load, 0..=1 of the whole machine.
    pub process_load: f64,
    /// Each core's load, 0..=1.
    pub per_core: Vec<f64>,
}

/// Memory usage in [`Stats`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Memory {
    /// Resident set size of the node process.
    pub rss_bytes: u64,
}

/// One stream's counters in [`Stats`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct StreamStats {
    /// The session.
    pub session_id: crate::SessionId,
    /// Video frames sent.
    pub frames_sent: u64,
    /// Video frames dropped.
    pub frames_dropped: u64,
    /// Audio packets sent.
    pub audio_sent: u64,
    /// Current video bitrate, bits per second.
    pub bitrate: u64,
    /// Current frame rate.
    pub fps: f64,
    /// NACKs received.
    pub nacks: u64,
    /// Packets retransmitted.
    pub rtx: u64,
    /// Picture loss indications received.
    pub plis: u64,
    /// How far sending lags the media clock, milliseconds.
    pub lag_ms: f64,
    /// Times the pacer slipped its deadline.
    pub slips: u64,
    /// The planner's route id.
    #[schemars(required)]
    pub route: Option<String>,
}

/// An encode plan: retune the stream when it changes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Plan {
    /// Output width in pixels.
    pub width: u32,
    /// Output height in pixels.
    pub height: u32,
    /// Output frames per second.
    pub fps: u32,
    /// Target video bitrate, bits per second.
    pub bitrate: u32,
}

/// Discord voice server details (`voice` in a session update).
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct VoiceServer {
    /// The Discord user who joined.
    pub user_id: String,
    /// The guild, or the channel of a private call.
    pub server_id: String,
    /// Voice token; never logged.
    pub token: String,
    /// Voice server endpoint (host).
    pub endpoint: String,
    /// The user's voice session id, from Discord's gateway.
    pub session_id: String,
    /// The voice channel.
    pub channel_id: String,
}

impl fmt::Debug for VoiceServer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("VoiceServer")
            .field("user_id", &self.user_id)
            .field("server_id", &self.server_id)
            .field("token", &Shown("<redacted>"))
            .field("endpoint", &self.endpoint)
            .field("session_id", &Shown("<redacted>"))
            .field("channel_id", &self.channel_id)
            .finish()
    }
}

/// Go Live or camera.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum StreamMode {
    /// A Go Live screen share.
    GoLive,
    /// A camera (video call).
    Camera,
}

/// Discord stream server details (`stream` in a session update).
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct StreamServer {
    /// The Go Live stream key.
    pub stream_key: String,
    /// The RTC server id.
    pub rtc_server_id: String,
    /// Stream token; never logged.
    pub token: String,
    /// Stream server endpoint (host).
    pub endpoint: String,
    /// Video codec to send.
    pub codec: VideoCodec,
    /// Whether to send the video RTP header extension.
    pub video_extension: bool,
    /// Whether retransmission (RTX) is negotiated.
    pub rtx: bool,
    /// Go Live or camera.
    pub mode: StreamMode,
}

impl fmt::Debug for StreamServer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("StreamServer")
            .field("stream_key", &self.stream_key)
            .field("rtc_server_id", &self.rtc_server_id)
            .field("token", &Shown("<redacted>"))
            .field("endpoint", &self.endpoint)
            .field("codec", &self.codec)
            .field("video_extension", &self.video_extension)
            .field("rtx", &self.rtx)
            .field("mode", &self.mode)
            .finish()
    }
}

/// Distinguishes an absent field (`None`) from an explicit `null` (`Some(None)`).
#[allow(clippy::option_option, reason = "absent and null mean different things on the wire")]
fn nullable<'de, D: Deserializer<'de>, T: Deserialize<'de>>(d: D) -> Result<Option<Option<T>>, D::Error> {
    Option::<T>::deserialize(d).map(Some)
}

/// `PUT /v2/sessions/{id}` (a new one) and `PATCH /v2/sessions/{id}`: every field optional.
///
/// `track` and `stall` tell an absent field (`None`, leave as is) from `null` (`Some(None)`).
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[allow(clippy::option_option, reason = "absent and null mean different things on the wire")]
pub struct SessionUpdate {
    /// Open, or move, the voice connection.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub voice: Option<VoiceServer>,
    /// Open, or move, the stream connection (needs the voice connection).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stream: Option<StreamServer>,
    /// Retune the encode if changed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub plan: Option<Plan>,
    /// Replace the current track; `null` stops it.
    #[serde(default, deserialize_with = "nullable", skip_serializing_if = "Option::is_none")]
    #[schemars(with = "Option<TrackRequest>")]
    pub track: Option<Option<TrackRequest>>,
    /// Seek to this position, in seconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub position: Option<f64>,
    /// Pause or resume.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub paused: Option<bool>,
    /// Show this image, keeping the track's position, until `null` resumes the track.
    #[serde(default, deserialize_with = "nullable", skip_serializing_if = "Option::is_none")]
    #[schemars(with = "Option<TrackRequest>")]
    pub stall: Option<Option<TrackRequest>>,
    /// Whether to produce previews.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preview: Option<bool>,
    /// Draw these subtitles on the current track from now on; `null` draws none.
    #[serde(default, deserialize_with = "nullable", skip_serializing_if = "Option::is_none")]
    #[schemars(with = "Option<Subtitles>")]
    pub subtitles: Option<Option<Subtitles>>,
}

/// `POST .../skip` body.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SkipRequest {
    /// Seconds to move, negative to go back.
    pub seconds: f64,
}

/// `POST .../skip` response.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SkipResponse {
    /// The new position in seconds.
    pub position: f64,
}

/// `POST .../refresh` response.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct RefreshResponse {
    /// The position the track re-opened at, `None` if nothing was playing.
    #[schemars(required)]
    pub position: Option<f64>,
}

/// The body of every error response.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ErrorBody {
    /// When it happened, Unix epoch milliseconds.
    pub timestamp: u64,
    /// HTTP status code.
    pub status: u16,
    /// What went wrong, for programs.
    pub code: ErrorCode,
    /// What went wrong, for people.
    pub message: String,
    /// The request path.
    pub path: String,
}

/// What went wrong, as [`ErrorBody`] says it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    /// The request makes no sense, or not now.
    BadRequest,
    /// No known client's token.
    Unauthorized,
    /// This client may not do that.
    Forbidden,
    /// No such address, session or picture (or it is another client's).
    NotFound,
    /// It exists already, or needs something that is not there yet.
    Conflict,
    /// The client has as many sessions or streams as it may have.
    LimitReached,
    /// The machine cannot carry another stream like this one beside the others.
    NoCapacity,
    /// The node is stopping.
    Draining,
    /// The source could not be read.
    Unprocessable,
    /// The node failed.
    Internal,
}

fn default_width() -> i32 {
    640
}

/// Source to inspect.
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ProbeRequest {
    /// Source URL or local path.
    pub url: String,
    /// HTTP request headers.
    #[serde(default)]
    pub headers: Vec<(String, String)>,
}
impl fmt::Debug for ProbeRequest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ProbeRequest")
            .field("url", &UrlShown(&self.url))
            .field("headers", &HeadersShown(self.headers.len()))
            .finish()
    }
}

/// Source and time for a JPEG.
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct StillRequest {
    /// Source URL or local path.
    pub url: String,
    /// HTTP request headers.
    #[serde(default)]
    pub headers: Vec<(String, String)>,
    /// Seconds from the beginning.
    pub at: f64,
    /// Maximum width in pixels.
    #[serde(default = "default_width")]
    pub max_width: i32,
}
impl fmt::Debug for StillRequest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("StillRequest")
            .field("url", &UrlShown(&self.url))
            .field("headers", &HeadersShown(self.headers.len()))
            .field("at", &self.at)
            .field("max_width", &self.max_width)
            .finish()
    }
}

/// Tracks and duration of a source.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct MediaInfo {
    /// Length in seconds when known.
    #[schemars(schema_with = "Option::<f64>::json_schema")]
    pub duration: Option<f64>,
    /// Best video excluding cover art.
    #[schemars(schema_with = "Option::<VideoInfo>::json_schema")]
    pub video: Option<VideoInfo>,
    /// Best audio.
    #[schemars(schema_with = "Option::<AudioInfo>::json_schema")]
    pub audio: Option<AudioInfo>,
    /// Subtitle tracks in container order.
    pub subtitles: Vec<SubtitleInfo>,
}

/// Video track details.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct VideoInfo {
    /// FFmpeg codec name.
    pub codec: String,
    /// Coded width.
    pub width: i32,
    /// Coded height.
    pub height: i32,
    /// Average pictures per second.
    #[schemars(schema_with = "Option::<f64>::json_schema")]
    pub fps: Option<f64>,
    /// Track or container bits per second.
    #[schemars(schema_with = "Option::<i64>::json_schema")]
    pub bitrate: Option<i64>,
    /// FFmpeg pixel format name.
    pub pixel_format: String,
    /// Whether the decoder reports frame reordering.
    pub b_frames: bool,
}

/// Audio track details.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct AudioInfo {
    /// FFmpeg codec name.
    pub codec: String,
    /// Samples per second.
    pub sample_rate: i32,
    /// Channel count.
    pub channels: i32,
    /// Track bits per second.
    #[schemars(schema_with = "Option::<i64>::json_schema")]
    pub bitrate: Option<i64>,
}

/// One subtitle stream.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleInfo {
    /// Stream index in the container.
    pub index: usize,
    /// FFmpeg codec name.
    pub codec: String,
    /// Language tag.
    #[schemars(schema_with = "Option::<String>::json_schema")]
    pub language: Option<String>,
    /// Title tag.
    #[schemars(schema_with = "Option::<String>::json_schema")]
    pub title: Option<String>,
    /// Selected by default.
    pub default: bool,
    /// Forced display.
    pub forced: bool,
    /// Text rather than bitmap subtitles.
    pub text: bool,
}
