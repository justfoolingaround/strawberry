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
    Codecs, Cpu, Device, Event, EventMessage, GuildId, MediaInfo, Memory, Player, PlayerState, PlayerUpdate,
    PlayerUpdateMessage, ProbeRequest, ServerMessage, StillRequest, StreamStats,
};

use crate::error::ApiError;

/// The media side of a node: makes one [`EnginePlayer`] per guild and reports on the machine.
pub trait Engine: Send + Sync + 'static {
    /// Describe a source without a session.
    fn probe(&self, request: ProbeRequest) -> BoxFuture<'_, Result<MediaInfo, ApiError>>;
    /// Take a JPEG without a session.
    fn still(&self, request: StillRequest) -> BoxFuture<'_, Result<Bytes, ApiError>>;
    /// Makes the player for `guild`, owned by Discord user `user` (the session's `User-Id`,
    /// needed to identify on voice). It reports events through `events` until destroyed.
    ///
    /// Called when a session first updates a guild's player; must not block.
    fn create(&self, guild: GuildId, user: &str, events: EventSink) -> Box<dyn EnginePlayer>;

    /// What the engine can do, for `GET /v1/info` (the node adds version and build).
    fn info(&self) -> EngineInfo;

    /// Machine and stream counters, for `stats` (the node adds player counts and uptime).
    fn stats(&self) -> EngineStats;
}

/// One guild's player: its Discord connections and the track it plays.
///
/// The node serializes the commands ([`update`](Self::update), [`skip`](Self::skip),
/// [`refresh`](Self::refresh), [`destroy`](Self::destroy)) per player: at most one runs at a time,
/// and `destroy` runs once, last. [`snapshot`](Self::snapshot) and [`preview`](Self::preview) may
/// be called at any time, also while a command runs, so they must be cheap and never wait on one.
pub trait EnginePlayer: Send + Sync + 'static {
    /// Applies a player update. The node has already validated values and applied `noReplace`.
    ///
    /// Suggested order: voice, stream, plan, track, position, paused, stall, preview. Reject the
    /// whole update (400) rather than apply part of it when a precondition fails (for example a
    /// `stream` without a voice connection).
    fn update(&self, update: PlayerUpdate) -> BoxFuture<'_, Result<(), ApiError>>;

    /// Moves the position by `seconds` (negative goes back) and returns the new position.
    fn skip(&self, seconds: f64) -> BoxFuture<'_, Result<f64, ApiError>>;

    /// Re-opens the current track at the current position (e.g. after its URL expired); returns
    /// that position, or `None` if nothing is playing.
    fn refresh(&self) -> BoxFuture<'_, Result<Option<f64>, ApiError>>;

    /// The player as `GET .../players/{guildId}` returns it, taken now.
    fn snapshot(&self) -> Player;

    /// The last sent picture as JPEG, if previews are on and one exists.
    fn preview(&self) -> Option<Bytes>;

    /// Stops the track, then closes the stream connection, then the voice connection.
    fn destroy(&self) -> BoxFuture<'_, ()>;
}

/// The engine's part of `GET /v1/info`.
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
    /// One entry per active stream.
    pub streams: Vec<StreamStats>,
}

/// A cheap, clonable handle a player uses to emit protocol messages for its guild.
///
/// The node routes them to the session's socket, or to its replay buffer while the socket is
/// away. Sending never blocks and never fails; messages for a session that is gone are dropped.
#[derive(Clone)]
pub struct EventSink {
    guild: GuildId,
    route: Arc<dyn Fn(ServerMessage) + Send + Sync>,
}

impl EventSink {
    /// A sink for `guild` that hands every message to `route` (the node's, or a test's).
    pub fn new(guild: GuildId, route: impl Fn(ServerMessage) + Send + Sync + 'static) -> Self {
        Self { guild, route: Arc::new(route) }
    }

    /// The guild this sink speaks for.
    #[must_use]
    pub fn guild(&self) -> &GuildId {
        &self.guild
    }

    /// Emits an event (`op: event`).
    pub fn emit(&self, event: Event) {
        (self.route)(ServerMessage::Event(EventMessage { guild_id: self.guild.clone(), event }));
    }

    /// Emits a `playerUpdate` now, e.g. when a seek completes or media starts.
    pub fn player_update(&self, state: PlayerState) {
        (self.route)(ServerMessage::PlayerUpdate(PlayerUpdateMessage { guild_id: self.guild.clone(), state }));
    }
}

impl fmt::Debug for EventSink {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EventSink").field("guild", &self.guild).finish_non_exhaustive()
    }
}
