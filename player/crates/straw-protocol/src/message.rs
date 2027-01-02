//! Server → client WebSocket messages.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::ids::SessionId;
use crate::rest::Stats;
use crate::state::{Connection, Session, SessionState};
use crate::track::TrackInfo;

/// A message on the WebSocket, discriminated by `op`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "op", rename_all = "camelCase")]
pub enum ServerMessage {
    /// The first message on every connection.
    Ready(Ready),
    /// A session's state: every second, and at once after changes.
    SessionUpdate(SessionUpdateMessage),
    /// Node statistics, every other second.
    Stats(Stats),
    /// Something happened to a session.
    Event(EventMessage),
    /// The node is stopping.
    Draining(Draining),
}

/// `op: ready`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Ready {
    /// Protocol version, `"2"`.
    pub version: String,
    /// This run of the node (see `NodeInfo`).
    pub node: String,
    /// Whether nothing was missed since the client's last connection: what happened meanwhile
    /// follows. If not, `sessions` is all there is to go by.
    pub resumed: bool,
    /// The client's sessions, as they are now.
    pub sessions: Vec<Session>,
}

/// `op: sessionUpdate`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SessionUpdateMessage {
    /// The session.
    pub session_id: SessionId,
    /// Its state.
    pub state: SessionState,
}

/// `op: draining`: the node is stopping. It takes no new sessions, and ends those left when
/// the time is up.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Draining {
    /// How long the sessions may still play, in milliseconds.
    pub left_ms: u64,
}

/// `op: event`: the session plus the event's own fields, discriminated by `type`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct EventMessage {
    /// The session.
    pub session_id: SessionId,
    /// The event.
    #[serde(flatten)]
    pub event: Event,
}

/// A session event, discriminated by `type`.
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
    /// The session was ended.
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
