//! Straw Player's node: the HTTP + WebSocket server of protocol v2 (`straw-protocol`).
//!
//! It owns the clients (who may ask, for how much), their sessions and event streams, and
//! whether the machine carries one more stream. The media work lives behind [`Engine`] and
//! [`EnginePlayer`], which the real player implements; [`fake::FakeEngine`] simulates them from
//! a clock.
//!
//! ```no_run
//! # async fn run() -> Result<(), straw_node::NodeError> {
//! use std::sync::Arc;
//! use straw_node::{ClientSpec, Node, NodeConfig, Stop, fake::FakeEngine};
//! let client = ClientSpec::new("me", "a long random token").trusted();
//! Node::new(NodeConfig::new(vec![client], "0.1.0")).serve(Arc::new(FakeEngine::new()), Stop::new()).await
//! # }
//! ```

mod access;
mod admission;
mod auth;
mod client;
mod clients;
mod engine;
mod error;
pub mod fake;
mod mailbox;
mod routes;
mod socket;

use std::net::{Ipv4Addr, SocketAddr, TcpListener};
use std::path::PathBuf;
use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum_server::tls_rustls::RustlsConfig;
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use straw_protocol::{Draining, ServerMessage, Stats, StreamStats, VERSION};
use tokio::time::{MissedTickBehavior, interval_at, sleep_until, timeout};
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

pub use clients::{ClientSpec, ClientsError, add_client, new_token, read_clients};
pub use engine::{Engine, EngineInfo, EnginePlayer, EngineStats, EventSink};
pub use error::{ApiError, now_ms};

use admission::Ledger;
use auth::Clients;
use client::{Client, lock};

/// The default port, on 127.0.0.1.
pub const DEFAULT_PORT: u16 = 2339;
/// How long connections have to say goodbye once the node stops.
const FAREWELL: Duration = Duration::from_secs(2);
/// How often a draining node looks whether its sessions are over.
const DRAIN_POLL: Duration = Duration::from_millis(100);

/// A certificate and its key, in PEM files.
#[derive(Debug, Clone)]
pub struct Tls {
    /// The certificate, followed by those that vouch for it.
    pub certificate: PathBuf,
    /// Its private key.
    pub key: PathBuf,
}

/// How a node listens and behaves.
#[derive(Debug, Clone)]
pub struct NodeConfig {
    /// Where to listen; 127.0.0.1 by default.
    pub bind: SocketAddr,
    /// Who may use the node.
    pub clients: Vec<ClientSpec>,
    /// The build identifier reported in `GET /v2/node`.
    pub build: String,
    /// Serve over TLS with this certificate.
    pub tls: Option<Tls>,
    /// Something in front of the node (a proxy, a VPN) protects the connection, so it may
    /// listen beyond this machine without TLS: tokens and Discord credentials cross in plain.
    pub behind_proxy: bool,
    /// The folders whose files may be played.
    pub media_roots: Vec<PathBuf>,
    /// The share of the machine streams may need together, as far as the device survey tells
    /// (1: all of it); none: streams are never refused.
    pub capacity: Option<f64>,
    /// How long sessions may go on once the node is to stop.
    pub drain_time: Duration,
    /// How often each session's `sessionUpdate` is sent.
    pub update_interval: Duration,
    /// How often `stats` is sent: often enough to watch a stream by.
    pub stats_interval: Duration,
    /// How often a client is pinged; three unanswered and it is let go.
    pub ping_interval: Duration,
    /// Events held for a client that is away or slow. Beyond it, the client starts anew.
    pub event_capacity: usize,
}

impl NodeConfig {
    /// The defaults on 127.0.0.1:2339, for these clients and with this build id.
    pub fn new(clients: Vec<ClientSpec>, build: impl Into<String>) -> Self {
        Self {
            bind: SocketAddr::from((Ipv4Addr::LOCALHOST, DEFAULT_PORT)),
            clients,
            build: build.into(),
            tls: None,
            behind_proxy: false,
            media_roots: Vec::new(),
            capacity: Some(1.0),
            drain_time: Duration::from_secs(30),
            update_interval: Duration::from_secs(1),
            stats_interval: Duration::from_secs(2),
            ping_interval: Duration::from_secs(10),
            event_capacity: 1024,
        }
    }
}

/// How a node is told to stop.
#[derive(Debug, Clone, Default)]
pub struct Stop {
    /// Cancelled to take no new sessions, let those there are play on for a while, and stop.
    pub drain: CancellationToken,
    /// Cancelled to end everything now.
    pub now: CancellationToken,
}

impl Stop {
    /// Not stopping yet.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }
}

/// Why a node could not start or stopped with an error.
#[derive(Debug, thiserror::Error)]
pub enum NodeError {
    /// Nobody could use it, or its clients could not be told apart.
    #[error(transparent)]
    Clients(#[from] ClientsError),
    /// The listening socket could not be bound.
    #[error("could not listen on {addr}: {source}")]
    Bind {
        /// The address asked for.
        addr: SocketAddr,
        /// The underlying error.
        source: std::io::Error,
    },
    /// Beyond this machine in plain text, and nobody said that is safe.
    #[error(
        "{0} is beyond this machine: give a certificate (--tls-cert and --tls-key), or --behind-proxy if a proxy or VPN protects the connection"
    )]
    Exposed(SocketAddr),
    /// A media folder is not there.
    #[error("a media folder cannot be used: {0}")]
    MediaRoot(#[source] std::io::Error),
    /// The certificate or its key cannot be used.
    #[error("the certificate cannot be used: {0}")]
    Tls(String),
    /// The server failed while running.
    #[error("server failed: {0}")]
    Serve(#[source] std::io::Error),
}

/// A node, configured but not listening yet.
pub struct Node {
    config: NodeConfig,
}

/// The server's side of TLS with the certificate in `files`.
#[expect(deprecated, reason = "ring, as in straw-voice: aws-lc-rs would need a C toolchain of its own on the Pi")]
fn tls_config(files: &Tls) -> Result<RustlsConfig, NodeError> {
    let wrong = |what: &str, e: &dyn std::fmt::Display| NodeError::Tls(format!("{what}: {e}"));
    let chain = CertificateDer::pem_file_iter(&files.certificate)
        .and_then(Iterator::collect::<Result<Vec<_>, _>>)
        .map_err(|e| wrong("the certificate file", &e))?;
    let key = PrivateKeyDer::from_pem_file(&files.key).map_err(|e| wrong("the key file", &e))?;
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let mut config = rustls::ServerConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .and_then(|builder| builder.with_no_client_auth().with_single_cert(chain, key))
        .map_err(|e| wrong("they do not work together", &e))?;
    // WebSockets need HTTP/1.1.
    config.alpn_protocols = vec![b"http/1.1".to_vec()];
    Ok(RustlsConfig::from_config(Arc::new(config)))
}

impl Node {
    /// A node with this configuration.
    #[must_use]
    pub fn new(config: NodeConfig) -> Self {
        Self { config }
    }

    /// Checks the configuration and binds the listening socket (port 0 picks a free one; see
    /// [`BoundNode::local_addr`]).
    ///
    /// # Errors
    /// If the node could not do its work as configured, or would do it unsafely.
    pub fn bind(mut self) -> Result<BoundNode, NodeError> {
        let config = &mut self.config;
        if config.clients.is_empty() {
            return Err(ClientsError::None.into());
        }
        clients::check(&config.clients)?;
        let tls = config.tls.as_ref().map(tls_config).transpose()?;
        let addr = config.bind;
        if !addr.ip().is_loopback() && tls.is_none() {
            if !config.behind_proxy {
                return Err(NodeError::Exposed(addr));
            }
            tracing::warn!(%addr, "listening beyond this machine in plain text, trusting what is in front");
        }
        config.media_roots = access::resolve_roots(&config.media_roots).map_err(NodeError::MediaRoot)?;
        let bind = || {
            let listener = TcpListener::bind(addr)?;
            listener.set_nonblocking(true)?;
            Ok(listener)
        };
        let listener = bind().map_err(|source| NodeError::Bind { addr, source })?;
        Ok(BoundNode { config: self.config, listener, tls })
    }

    /// Binds, then serves `engine` until told to stop.
    ///
    /// # Errors
    /// As [`Self::bind`] and [`BoundNode::serve`].
    pub async fn serve(self, engine: Arc<dyn Engine>, stop: Stop) -> Result<(), NodeError> {
        self.bind()?.serve(engine, stop).await
    }
}

/// A node with its socket bound.
pub struct BoundNode {
    config: NodeConfig,
    listener: TcpListener,
    tls: Option<RustlsConfig>,
}

impl BoundNode {
    /// The address actually bound.
    ///
    /// # Errors
    /// If the system does not say.
    pub fn local_addr(&self) -> std::io::Result<SocketAddr> {
        self.listener.local_addr()
    }

    /// Serves until `stop`, then ends every session and closes every connection.
    ///
    /// # Errors
    /// If the server fails.
    pub async fn serve(self, engine: Arc<dyn Engine>, stop: Stop) -> Result<(), NodeError> {
        let capacity = self.config.event_capacity;
        let clients = Clients::new(self.config.clients.iter().map(|spec| Client::new(spec.clone(), capacity)));
        let app = Arc::new(AppState {
            id: new_token()[..16].to_owned(),
            engine,
            clients: clients.clone(),
            ledger: Ledger::default(),
            sampled: Mutex::default(),
            started: Instant::now(),
            config: self.config,
            next_conn: AtomicU64::new(1),
            sockets: TaskTracker::new(),
            deadline: Mutex::new(None),
            stop,
        });
        if let Ok(addr) = self.listener.local_addr() {
            tracing::info!(%addr, tls = self.tls.is_some(), version = VERSION, "node listening");
        }
        let service = routes::router(app.clone(), clients).into_make_service();
        let handle = axum_server::Handle::new();
        let ticker = tokio::spawn(ticker(app.clone()));
        let served = async {
            match self.tls {
                Some(tls) => {
                    axum_server::from_tcp_rustls(self.listener, tls)?.handle(handle.clone()).serve(service).await
                }
                None => axum_server::from_tcp(self.listener)?.handle(handle.clone()).serve(service).await,
            }
        };
        let finished = async {
            app.drained().await;
            app.end_all().await;
            app.stop.now.cancel();
            app.sockets.close();
            drop(timeout(FAREWELL, app.sockets.wait()).await);
            handle.graceful_shutdown(Some(FAREWELL));
        };
        let (served, ()) = tokio::join!(
            async {
                let served = served.await;
                // If the server fell over by itself, there is nothing to wait for.
                app.stop.now.cancel();
                served
            },
            finished
        );
        ticker.abort();
        tracing::info!("node stopped");
        served.map_err(NodeError::Serve)
    }
}

/// What the engine last said of the machine and of each client's sessions.
#[derive(Default)]
struct Sampled {
    engine: EngineStats,
    streams: std::collections::HashMap<String, Vec<StreamStats>>,
}

/// What every handler shares.
pub(crate) struct AppState {
    /// This run of the node.
    pub id: String,
    pub engine: Arc<dyn Engine>,
    pub clients: Clients,
    pub ledger: Ledger,
    sampled: Mutex<Sampled>,
    pub started: Instant,
    pub config: NodeConfig,
    pub next_conn: AtomicU64,
    /// The clients' connections.
    pub sockets: TaskTracker,
    /// When a draining node ends what is left.
    deadline: Mutex<Option<Instant>>,
    pub stop: Stop,
}

impl AppState {
    pub(crate) fn draining(&self) -> bool {
        self.stop.drain.is_cancelled() || self.stop.now.is_cancelled()
    }

    /// How long sessions may go on, if the node is draining.
    pub(crate) fn time_left(&self) -> Option<Duration> {
        lock(&self.deadline).map(|at| at.saturating_duration_since(Instant::now()))
    }

    /// The node's statistics, and those of the client's own sessions.
    pub(crate) fn stats(&self, client: &Client) -> Stats {
        let sessions = client.snapshots();
        let playing = sessions.iter().filter(|s| s.track.is_some() && !s.state.paused && !s.state.finished).count();
        let sampled = lock(&self.sampled);
        Stats {
            sessions: sessions.len() as u32,
            playing: playing as u32,
            uptime_ms: self.started.elapsed().as_millis() as u64,
            cpu: sampled.engine.cpu.clone(),
            memory: sampled.engine.memory,
            streams: sampled.streams.get(&client.spec.name).cloned().unwrap_or_default(),
        }
    }

    /// Returns once the node is to stop now, or was told to drain and did.
    async fn drained(&self) {
        tokio::select! {
            () = self.stop.now.cancelled() => return,
            () = self.stop.drain.cancelled() => {}
        }
        let deadline = Instant::now() + self.config.drain_time;
        *lock(&self.deadline) = Some(deadline);
        let sessions = || self.clients.all().map(|c| c.count()).sum::<usize>();
        tracing::info!(sessions = sessions(), seconds = self.config.drain_time.as_secs_f64(), "draining");
        let left_ms = self.config.drain_time.as_millis() as u64;
        for client in self.clients.all() {
            client.mailbox.push(ServerMessage::Draining(Draining { left_ms }));
        }
        let over = async {
            while sessions() > 0 {
                tokio::time::sleep(DRAIN_POLL).await;
            }
        };
        tokio::select! {
            () = self.stop.now.cancelled() => {}
            () = sleep_until(deadline.into()) => tracing::warn!(sessions = sessions(), "time is up"),
            () = over => {}
        }
    }

    async fn end_all(&self) {
        let mut ending = tokio::task::JoinSet::new();
        for client in self.clients.all() {
            for (_, slot) in client.take_all() {
                ending.spawn(async move { slot.end().await });
            }
        }
        while ending.join_next().await.is_some() {}
    }
}

/// Tells every client its sessions' states and the statistics, at steady rates.
async fn ticker(app: Arc<AppState>) {
    let (update_every, stats_every) = (app.config.update_interval, app.config.stats_interval);
    let now = tokio::time::Instant::now();
    let mut updates = interval_at(now + update_every, update_every);
    let mut stats = interval_at(now + stats_every, stats_every);
    updates.set_missed_tick_behavior(MissedTickBehavior::Delay);
    stats.set_missed_tick_behavior(MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            _ = updates.tick() => {
                for client in app.clients.all() {
                    for session in client.snapshots() {
                        client.announce(&session);
                    }
                }
            }
            _ = stats.tick() => {
                let streams = app.clients.all().map(|c| (c.spec.name.clone(), c.sample())).collect();
                *lock(&app.sampled) = Sampled { engine: app.engine.stats(), streams };
                for client in app.clients.all() {
                    client.mailbox.push(ServerMessage::Stats(app.stats(client)));
                }
            }
        }
    }
}
