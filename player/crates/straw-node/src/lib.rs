//! Straw Player's node: the HTTP + WebSocket server of protocol v1 (`straw-protocol`).
//!
//! It owns auth, sessions (resume, replay, expiry), the player registry, the REST routes and the
//! periodic `playerUpdate`/`stats`. The media work lives behind [`Engine`] and [`EnginePlayer`],
//! which the real player implements; [`fake::FakeEngine`] simulates them from a clock.
//!
//! ```no_run
//! # async fn run() -> Result<(), straw_node::NodeError> {
//! use std::sync::Arc;
//! let config = straw_node::NodeConfig::new("password from STRAW_PASSWORD", "0.1.0");
//! let cancel = tokio_util::sync::CancellationToken::new();
//! straw_node::Node::new(config).serve(Arc::new(straw_node::fake::FakeEngine::new()), cancel).await
//! # }
//! ```

mod auth;
mod engine;
mod error;
pub mod fake;
mod replay;
mod routes;
mod session;
mod socket;

use std::net::{Ipv4Addr, SocketAddr};
use std::sync::Arc;
use std::sync::atomic::AtomicU64;
use std::time::{Duration, Instant};

use secrecy::{ExposeSecret, SecretString};
use straw_protocol::{Stats, VERSION};
use tokio::net::TcpListener;
use tokio_util::sync::CancellationToken;

pub use engine::{Engine, EngineInfo, EnginePlayer, EngineStats, EventSink};
pub use error::{ApiError, now_ms};

use session::Registry;

/// The default port, on 127.0.0.1.
pub const DEFAULT_PORT: u16 = 2339;

/// How a node listens and behaves.
#[derive(Debug, Clone)]
pub struct NodeConfig {
    /// Where to listen; 127.0.0.1 by default (anything else needs `allow_remote`).
    pub bind: SocketAddr,
    /// The shared secret every request must carry in `Authorization`; never logged.
    pub password: SecretString,
    /// The build identifier reported in `GET /v1/info`.
    pub build: String,
    /// How often each player's `playerUpdate` is sent (1 s in the protocol).
    pub player_update_interval: Duration,
    /// How often `stats` is sent: often enough to watch a stream by.
    pub stats_interval: Duration,
    /// Messages a detached session holds for its resume (256 in the protocol).
    pub replay_capacity: usize,
    /// Serve beyond loopback too. Off by default: the protocol is plaintext HTTP carrying the
    /// password and Discord credentials, so a node only answers other hosts when told to.
    pub allow_remote: bool,
}

impl NodeConfig {
    /// The protocol's defaults on 127.0.0.1:2339, with this password and build id.
    pub fn new(password: impl Into<String>, build: impl Into<String>) -> Self {
        Self {
            bind: SocketAddr::from((Ipv4Addr::LOCALHOST, DEFAULT_PORT)),
            password: SecretString::from(password.into()),
            build: build.into(),
            player_update_interval: Duration::from_secs(1),
            stats_interval: Duration::from_secs(2),
            replay_capacity: 256,
            allow_remote: false,
        }
    }
}

/// Why a node could not start or stopped with an error.
#[derive(Debug, thiserror::Error)]
pub enum NodeError {
    /// The password is empty: every request would be accepted.
    #[error("the node password is empty")]
    EmptyPassword,
    /// The listening socket could not be bound.
    #[error("could not listen on {addr}: {source}")]
    Bind {
        /// The address asked for.
        addr: SocketAddr,
        /// The underlying error.
        source: std::io::Error,
    },
    /// A non-loopback address without `allow_remote`.
    #[error("{0} is not a loopback address: the node serves plaintext, so it needs --allow-remote for that")]
    NotLoopback(SocketAddr),
    /// The server failed while running.
    #[error("server failed: {0}")]
    Serve(#[source] std::io::Error),
}

/// A node, configured but not listening yet.
pub struct Node {
    config: NodeConfig,
}

impl Node {
    /// A node with this configuration.
    #[must_use]
    pub fn new(config: NodeConfig) -> Self {
        Self { config }
    }

    /// Binds the listening socket (port 0 picks a free one; see [`BoundNode::local_addr`]).
    pub async fn bind(self) -> Result<BoundNode, NodeError> {
        if self.config.password.expose_secret().is_empty() {
            return Err(NodeError::EmptyPassword);
        }
        let addr = self.config.bind;
        if !addr.ip().is_loopback() {
            if !self.config.allow_remote {
                return Err(NodeError::NotLoopback(addr));
            }
            tracing::warn!(%addr, "listening beyond loopback in plaintext: the password crosses the network");
        }
        let listener = TcpListener::bind(addr).await.map_err(|source| NodeError::Bind { addr, source })?;
        Ok(BoundNode { config: self.config, listener })
    }

    /// Binds, then serves `engine` until `cancel` fires.
    pub async fn serve(self, engine: Arc<dyn Engine>, cancel: CancellationToken) -> Result<(), NodeError> {
        self.bind().await?.serve(engine, cancel).await
    }
}

/// A node with its socket bound.
pub struct BoundNode {
    config: NodeConfig,
    listener: TcpListener,
}

impl BoundNode {
    /// The address actually bound.
    pub fn local_addr(&self) -> std::io::Result<SocketAddr> {
        self.listener.local_addr()
    }

    /// Serves until `cancel` fires, then closes every socket and destroys every player.
    pub async fn serve(self, engine: Arc<dyn Engine>, cancel: CancellationToken) -> Result<(), NodeError> {
        let password = Arc::new(self.config.password.clone());
        let app = Arc::new(AppState {
            engine,
            registry: Registry::default(),
            started: Instant::now(),
            config: self.config,
            next_conn: AtomicU64::new(1),
            cancel: cancel.clone(),
        });
        if let Ok(addr) = self.listener.local_addr() {
            tracing::info!(%addr, version = VERSION, "node listening");
        }
        let router = routes::router(app.clone(), password);
        let served = axum::serve(self.listener, router).with_graceful_shutdown(cancel.cancelled_owned()).await;
        for session in app.registry.take_all() {
            session.end().await;
        }
        tracing::info!("node stopped");
        served.map_err(NodeError::Serve)
    }
}

/// What every handler shares.
pub(crate) struct AppState {
    pub engine: Arc<dyn Engine>,
    pub registry: Registry,
    pub started: Instant,
    pub config: NodeConfig,
    pub next_conn: AtomicU64,
    pub cancel: CancellationToken,
}

impl AppState {
    /// Node statistics: player counts over every session plus the engine's counters.
    pub(crate) fn stats(&self) -> Stats {
        let players: Vec<_> = self.registry.all().iter().flat_map(|s| s.snapshots()).collect();
        let playing = players.iter().filter(|p| p.track.is_some() && !p.state.paused && !p.state.finished).count();
        let engine = self.engine.stats();
        Stats {
            players: players.len() as u32,
            playing_players: playing as u32,
            uptime_ms: self.started.elapsed().as_millis() as u64,
            cpu: engine.cpu,
            memory: engine.memory,
            streams: engine.streams,
        }
    }
}
