//! The seam between the node (sessions, REST, WebSocket) and the media work.
//!
//! The node owns protocol plumbing; an [`Engine`] owns media. The real Straw Player implements
//! these traits over its voice/stream connections and pipelines; [`crate::fake::FakeEngine`]
//! simulates them from a clock for tests and client development.

use std::fmt;
use std::sync::Arc;

use bytes::Bytes;
use futures_util::future::BoxFuture;
use straw_protocol::{
    Codecs, Cpu, Device, Event, EventMessage, MediaInfo, Memory, Plan, ProbeRequest, ServerMessage, Session, SessionId,
    SessionState, SessionUpdate, SessionUpdateMessage, StillRequest, StreamStats, VideoCodec,
};

use crate::error::ApiError;

/// The media side of a node: makes one [`EnginePlayer`] per session and reports on the machine.
pub trait Engine: Send + Sync + 'static {
    /// Describe a source without a session.
    fn probe(&self, request: ProbeRequest) -> BoxFuture<'_, Result<MediaInfo, ApiError>>;
    /// Take a JPEG without a session.
    fn still(&self, request: StillRequest) -> BoxFuture<'_, Result<Bytes, ApiError>>;
    /// Makes the player of session `id`. It reports events through `events` until destroyed.
    ///
    /// `id` is unique among the client's sessions, not the node's. Must not block, nor emit
    /// anything before it returns.
    fn create(&self, id: SessionId, events: EventSink) -> Box<dyn EnginePlayer>;

    /// The address schemes it can read media from (`https`, ...), besides local files.
    fn schemes(&self) -> &[&str];

    /// The share of the machine a stream needs (1: all of it), as far as the device survey
    /// tells; without `plan`, the engine's own default.
    fn cost(&self, codec: VideoCodec, plan: Option<Plan>) -> Option<f64>;

    /// What the engine can do, for `GET /v2/node` (the node adds the rest).
    fn info(&self) -> EngineInfo;

    /// What the engine uses of the machine, since the last call. Called at a steady rate.
    fn stats(&self) -> EngineStats;
}

/// One session's player: its Discord connections and the track it plays.
///
/// The node serializes the commands ([`update`](Self::update), [`skip`](Self::skip),
/// [`refresh`](Self::refresh), [`destroy`](Self::destroy)) per player: at most one runs at a time,
/// and `destroy` runs once, last. [`snapshot`](Self::snapshot) and [`preview`](Self::preview) may
/// be called at any time, also while a command runs, so they must be cheap and never wait on one.
pub trait EnginePlayer: Send + Sync + 'static {
    /// Applies an update. The node has validated its values and resolved its local files.
    ///
    /// Suggested order: voice, stream, plan, track, position, paused, stall, preview. Reject the
    /// whole update (400) rather than apply part of it when a precondition fails (for example a
    /// `stream` without a voice connection).
    fn update(&self, update: SessionUpdate) -> BoxFuture<'_, Result<(), ApiError>>;

    /// Moves the position by `seconds` (negative goes back) and returns the new position.
    fn skip(&self, seconds: f64) -> BoxFuture<'_, Result<f64, ApiError>>;

    /// Re-opens the current track at the current position (e.g. after its URL expired); returns
    /// that position, or `None` if nothing is playing.
    fn refresh(&self) -> BoxFuture<'_, Result<Option<f64>, ApiError>>;

    /// The session as `GET /v2/sessions/{id}` returns it, taken now.
    fn snapshot(&self) -> Session;

    /// What it has sent, and the rates since the last call. Called at a steady rate.
    fn stats(&self) -> StreamStats;

    /// The last sent picture as JPEG, if previews are on and one exists.
    fn preview(&self) -> Option<Bytes>;

    /// Stops the track, then closes the stream connection, then the voice connection.
    fn destroy(&self) -> BoxFuture<'_, ()>;
}

/// The engine's part of `GET /v2/node`.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct EngineInfo {
    /// The FFmpeg version linked.
    pub ffmpeg: String,
    /// Codecs it can encode and decode.
    pub codecs: Codecs,
    /// The device it runs on.
    pub device: Device,
}

/// The engine's part of `stats`.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct EngineStats {
    /// CPU usage.
    pub cpu: Cpu,
    /// Memory usage.
    pub memory: Memory,
}

/// A cheap, clonable handle a player uses to emit protocol messages for its session.
///
/// The node holds them for the session's client, connected or not. Sending never blocks and
/// never fails; messages of a client that is gone are dropped.
#[derive(Clone)]
pub struct EventSink {
    session: SessionId,
    route: Arc<dyn Fn(ServerMessage) + Send + Sync>,
}

impl EventSink {
    /// A sink for `session` that hands every message to `route` (the node's, or a test's).
    pub fn new(session: SessionId, route: impl Fn(ServerMessage) + Send + Sync + 'static) -> Self {
        Self { session, route: Arc::new(route) }
    }

    /// The session this sink speaks for.
    #[must_use]
    pub fn session(&self) -> &SessionId {
        &self.session
    }

    /// Emits an event (`op: event`).
    pub fn emit(&self, event: Event) {
        (self.route)(ServerMessage::Event(EventMessage { session_id: self.session.clone(), event }));
    }

    /// Emits a `sessionUpdate` now, e.g. when a seek completes or media starts.
    pub fn update(&self, state: SessionState) {
        let session_id = self.session.clone();
        (self.route)(ServerMessage::SessionUpdate(SessionUpdateMessage { session_id, state }));
    }
}

impl fmt::Debug for EventSink {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EventSink").field("session", &self.session).finish_non_exhaustive()
    }
}
