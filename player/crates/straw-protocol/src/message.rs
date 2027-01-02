//! Server → client WebSocket messages.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::ids::{GuildId, SessionId};
use crate::rest::Stats;
use crate::state::{Connection, PlayerState};
use crate::track::TrackInfo;

/// A message on the WebSocket, discriminated by `op`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "op", rename_all = "camelCase")]
pub enum ServerMessage {
    /// The first message on every connection.
    Ready(Ready),
    /// A player's state: every second, and at once after changes.
    PlayerUpdate(PlayerUpdateMessage),
    /// Node statistics, every 10 seconds.
    Stats(Stats),
    /// Something happened to a player.
    Event(EventMessage),
}

impl ServerMessage {
    /// Whether this message is a lifecycle event a replay buffer must never drop.
    #[must_use]
    pub fn is_lifecycle(&self) -> bool {
        matches!(self, Self::Ready(_) | Self::Event(_))
    }
}

/// `op: ready`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Ready {
    /// Whether this connection resumed a held session (its players survived).
    pub resumed: bool,
    /// The session's id, for REST paths and resuming.
    pub session_id: SessionId,
    /// Protocol version, `"1"`.
    pub version: String,
}

/// `op: playerUpdate`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct PlayerUpdateMessage {
    /// The player's guild.
    pub guild_id: GuildId,
    /// Its state.
    pub state: PlayerState,
}

/// `op: event`: the guild plus the event's own fields, discriminated by `type`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct EventMessage {
    /// The player's guild.
    pub guild_id: GuildId,
    /// The event.
    #[serde(flatten)]
    pub event: Event,
}

/// A player event, discriminated by `type`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "type")]
pub enum Event {
    /// A track started (first media sent).
    #[serde(rename = "TrackStartEvent")]
    TrackStart(TrackStart),
    /// A track ended.
    #[serde(rename = "TrackEndEvent")]
    TrackEnd(TrackEnd),
    /// A track failed.
    #[serde(rename = "TrackExceptionEvent")]
    TrackException(TrackException),
    /// No media for the threshold.
    #[serde(rename = "TrackStuckEvent")]
    TrackStuck(TrackStuck),
    /// A track plays without its subtitles.
    #[serde(rename = "SubtitlesFailedEvent")]
    SubtitlesFailed(SubtitlesFailed),
    /// A Discord connection's WebSocket closed.
    #[serde(rename = "WebSocketClosedEvent")]
    WebSocketClosed(WebSocketClosed),
    /// A Discord connection is gone for good (could not resume).
    #[serde(rename = "ConnectionLostEvent")]
    ConnectionLost(ConnectionLost),
    /// The player no longer reads a resource.
    #[serde(rename = "ResourceReleasedEvent")]
    ResourceReleased(ResourceReleased),
    /// A keyframe was requested (informational).
    #[serde(rename = "KeyframeRequestedEvent")]
    KeyframeRequested(KeyframeRequested),
}

/// `TrackStartEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct TrackStart {
    /// The track.
    pub track: TrackInfo,
}

/// Why a track ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum TrackEndReason {
    /// Played to its end.
    Finished,
    /// Could not be opened or read.
    LoadFailed,
    /// Stopped by the client (`track: null`).
    Stopped,
    /// Replaced by another track.
    Replaced,
    /// The player was destroyed.
    Cleanup,
}

/// `TrackEndEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct TrackEnd {
    /// The track.
    pub track: TrackInfo,
    /// Why it ended.
    pub reason: TrackEndReason,
}

/// How bad an exception is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    /// Expected failures (bad input, source gone).
    Common,
    /// Unexpected, maybe external.
    Suspicious,
    /// A bug or broken environment.
    Fault,
}

/// The error inside a `TrackExceptionEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Exception {
    /// What went wrong, for people.
    pub message: String,
    /// How bad it is.
    pub severity: Severity,
    /// The underlying cause.
    pub cause: String,
}

/// `TrackExceptionEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct TrackException {
    /// The track.
    pub track: TrackInfo,
    /// The error.
    pub exception: Exception,
}

/// `TrackStuckEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct TrackStuck {
    /// The track.
    pub track: TrackInfo,
    /// How long no media was produced, in milliseconds.
    pub threshold_ms: u64,
}

/// `SubtitlesFailedEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SubtitlesFailed {
    /// The track.
    pub track: TrackInfo,
    /// Why they cannot be shown, for people.
    pub reason: String,
}

/// `WebSocketClosedEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct WebSocketClosed {
    /// The WebSocket close code.
    pub code: u16,
    /// The close reason.
    pub reason: String,
    /// Whether Discord closed it.
    pub by_remote: bool,
    /// Which connection.
    pub connection: Connection,
}

/// `ConnectionLostEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ConnectionLost {
    /// Which connection.
    pub connection: Connection,
}

/// `ResourceReleasedEvent`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ResourceReleased {
    /// The track request's `resourceId`.
    pub resource_id: String,
}

/// `KeyframeRequestedEvent` (no fields).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct KeyframeRequested {}
