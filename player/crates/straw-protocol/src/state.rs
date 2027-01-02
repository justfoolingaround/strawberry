//! A player's observable state.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::ids::GuildId;
use crate::rest::Plan;
use crate::track::TrackInfo;

/// Video codecs of a Go Live / camera stream.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
pub enum VideoCodec {
    /// H.264 / AVC.
    H264,
    /// H.265 / HEVC.
    H265,
    /// VP8.
    VP8,
    /// VP9.
    VP9,
    /// AV1.
    AV1,
}

/// Which of a player's two Discord connections an event is about.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum Connection {
    /// The voice connection (audio, and the session a stream needs).
    Voice,
    /// The Go Live / camera stream connection (video).
    Stream,
}

/// A player's state: sent in `playerUpdate` and inside [`Player`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
#[allow(clippy::struct_excessive_bools, reason = "the protocol's flags, one field each on the wire")]
pub struct PlayerState {
    /// When this state was taken, Unix epoch milliseconds.
    pub time: u64,
    /// Playback position in seconds.
    pub position: f64,
    /// Track length in seconds, `None` if unknown, live or no track.
    #[schemars(required)]
    pub duration: Option<f64>,
    /// Whether playback is paused.
    pub paused: bool,
    /// Whether the first media of the current track has been sent.
    pub started: bool,
    /// True from a seek until media resumes.
    pub seeking: bool,
    /// Whether the current track can seek.
    pub seekable: bool,
    /// Whether the stall slate is showing.
    pub stalled: bool,
    /// Seconds of media buffered ahead, as a position, if known.
    #[schemars(required)]
    pub buffered_until: Option<f64>,
    /// `[bytes, seconds]` held in the read-ahead buffer, if known.
    #[schemars(required)]
    pub buffer_bytes: Option<(u64, f64)>,
    /// Whether the whole source has been read.
    pub buffer_complete: bool,
    /// Whether the current track played to its end.
    pub finished: bool,
    /// Whether the voice connection is up.
    pub connected: bool,
    /// Voice gateway ping in milliseconds, -1 if unknown.
    pub ping: i64,
    /// The stream's video codec, if streaming.
    #[schemars(required)]
    pub codec: Option<VideoCodec>,
    /// The planner's chosen route id, for stats.
    #[schemars(required)]
    pub route: Option<String>,
}

impl PlayerState {
    /// The state of a fresh player with nothing playing and no connection, taken at `time`.
    #[must_use]
    pub fn idle(time: u64) -> Self {
        Self {
            time,
            position: 0.0,
            duration: None,
            paused: false,
            started: false,
            seeking: false,
            seekable: false,
            stalled: false,
            buffered_until: None,
            buffer_bytes: None,
            buffer_complete: false,
            finished: false,
            connected: false,
            ping: -1,
            codec: None,
            route: None,
        }
    }
}

/// The voice connection's summary in [`Player`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct PlayerVoice {
    /// Whether the voice connection is up.
    pub connected: bool,
    /// Voice gateway ping in milliseconds, -1 if unknown.
    pub ping: i64,
}

/// The stream connection's summary in [`Player`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct PlayerStream {
    /// Whether the stream connection is up.
    pub connected: bool,
}

/// A player, as the REST API returns it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Player {
    /// The guild this player serves.
    pub guild_id: GuildId,
    /// The current track, if any.
    #[schemars(required)]
    pub track: Option<TrackInfo>,
    /// The player's state.
    pub state: PlayerState,
    /// The voice connection.
    pub voice: PlayerVoice,
    /// The stream connection, `None` if no stream was requested.
    #[schemars(required)]
    pub stream: Option<PlayerStream>,
    /// The current encode plan, if one was given.
    #[schemars(required)]
    pub plan: Option<Plan>,
}
